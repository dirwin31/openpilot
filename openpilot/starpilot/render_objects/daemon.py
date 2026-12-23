"""Optional bird's-eye view detector. No camera or DSP work without a visible view."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
import subprocess
import time

import numpy as np

from openpilot.starpilot.render_objects import channel, detect, student
from openpilot.starpilot.render_objects.crossing import silhouettes
from openpilot.starpilot.render_objects.encoder import Encoder
from openpilot.starpilot.render_objects.geometry import Camera
from openpilot.starpilot.vision_cpu import RENDER_OBJECTS
from openpilot.starpilot.vision_dsp import BUNDLED_DIRECTORY, ReplayNet

ASSETS = BUNDLED_DIRECTORY.parent / 'render_objects'
MANIFEST = 'c60e6bfdf168293275d3d470c308bd5b2e1c66dc1d4d915809e4c4f4a3ff722e'
PERIOD = .20
SLOT_NS = 12_000_000  # submit just after a valid spot-monitor result, or skip this slot
MAX_AGE = .25


def verify():
  raw = (ASSETS / 'runtime.json').read_bytes()
  if hashlib.sha256(raw).hexdigest() != MANIFEST:
    raise ValueError('unexpected render detector manifest')
  files = json.loads(raw)['runtime']
  for name, digest in files.items():
    path = ASSETS.parent / name
    with path.open('rb') as f:
      if path.is_symlink() or hashlib.file_digest(f, 'sha256').hexdigest() != digest:
        raise ValueError(f'unexpected detector dependency {name}')
  return files['render_objects/lq_qq_t.dlc']


@contextmanager
def detector():
  digest = verify()
  runner = BUNDLED_DIRECTORY / 'vision_runner_u8'  # vision_runner with --u8 input; the sign reader keeps its own copy
  env = dict(os.environ, LD_LIBRARY_PATH=str(BUNDLED_DIRECTORY), ADSP_LIBRARY_PATH=f'{BUNDLED_DIRECTORY};/;/dsp/cdsp')
  listener = subprocess.Popen([runner, '--listener'], cwd=BUNDLED_DIRECTORY, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
  try:
    # ReplayNet transposes NCHW to NHWC. One channel preserves the flat packed bytes for the DLC's internal reshape.
    # The packed bytes go to the DSP as they are: the DLC's input range is 0-255 with step 1.
    net = ReplayNet(runner, ASSETS / 'lq_qq_t.dlc', digest, (1, 1, 6, 61440), student.OUTPUTS, driving=True, u8=True)
    try:
      yield net, Encoder(ASSETS / 'nv12_area.so')
    finally:
      net.close()
  finally:
    listener.terminate()
    try:
      listener.wait(timeout=1)
    except subprocess.TimeoutExpired:
      listener.kill()
      listener.wait()


def capture(client, encoder, packed):
  buf = client.recv(0)
  if buf is None:
    return None
  frame, eof = int(client.frame_id), int(client.timestamp_eof)
  age = (time.clock_gettime_ns(getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)) - eof) * 1e-9
  if not 0 <= age < .12 or int(buf.frame_id) != frame:
    return None
  exposure = time.monotonic() - age
  w, h, stride, offset = int(client.width), int(client.height), int(client.stride), int(client.uv_offset)
  raw = np.frombuffer(buf.data, dtype=np.uint8)
  if (w, h) not in ((1344, 760), (1928, 1208)) or stride < w or offset < stride*h or raw.size < offset + stride*h//2:
    return None
  y = raw[:stride*h].reshape(h, stride)[:, :w]
  uv = raw[offset:offset+stride*h//2].reshape(h//2, stride)[:, :w].reshape(h//2, w//2, 2)
  # Only read straight from the camera while the 18-buffer ring owns this frame.
  if getattr(client, 'num_buffers', 0) < 18:
    y, uv = y.copy(), uv.copy()
  if w == 1344:
    encoder.encode(y, uv, packed)
    lb = detect.Letterbox(640, 362, 640/w, 362/h)
  else:
    width = round(w * 384 / h) // 2 * 2
    lb = detect.Letterbox(width, 384, width/w, 384/h)
    student.prepare(y, uv, packed, lb, detect.cv2)
  if int(buf.frame_id) != frame or client.frame_id != frame or client.timestamp_eof != eof:
    return None
  return frame, exposure, w, h, lb


def locate(camera, boxes, pixels, lb, speed, yaw, age):
  """Advance camera positions once from exposure to publication, then let the view track them."""
  c, s = math.cos(yaw * age), math.sin(yaw * age)

  def advance(x, y):
    x -= speed * age
    return c*x + s*y, c*y - s*x

  seen = []
  for box in boxes:
    place, side, hint = camera.locate(box, speed, yaw_rate=yaw)
    if hint is not None:
      seen.append(channel.Seen(box.cls, box.score, *advance(*hint), hint=True))
    if place is not None:
      lamp = detect.observed_lamp(pixels, lb, box)
      seen.append(channel.Seen(box.cls, box.score, *advance(*place), side=side, lamp=lamp))
  return seen


def healthy(sm, now):
  for name, ttl in (('deviceState', 3.), ('drivingModelData', .5), ('carState', .5)):
    if not sm.valid[name] or not 0 <= now - sm.logMonoTime[name] * 1e-9 <= ttl:
      return False
  state = sm['deviceState']
  return (str(state.thermalStatus) == 'ok' and state.memoryUsagePercent <= 85 and
          sm['drivingModelData'].frameDropPerc <= 1. and math.isfinite(sm['carState'].vEgo))


def wait_for_slot(receive, exposure, clock=time.monotonic_ns):
  """The conflated socket may still hold the previous completion. Never queue work on a missed slot."""
  for _ in range(2):
    event = receive()
    now = clock()
    if event is None or not event.valid or now * 1e-9 - exposure > .18:
      return False
    if 0 <= now - event.logMonoTime <= SLOT_NS:
      return True
  return False


def run(demand, net, encoder):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  from openpilot.starpilot.spot_monitor.preferences import read_preferences

  params = Params()
  sm = messaging.SubMaster(['deviceState', 'drivingModelData', 'extrinsicsCalibration', 'carState', 'deviceMotion'])
  monitor = messaging.sub_sock('spotMonitorState', conflate=True, timeout=250)
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  packed = np.empty(student.INPUT, np.uint8)
  image = packed.reshape(net.image_shape)
  check = due = 0.
  paired = False
  start = time.monotonic()
  count = missed = 0
  cpu = latency = 0.
  while demand():
    now = time.monotonic()
    if now < due:
      time.sleep(due - now)
      continue
    if now >= check:
      saved = read_preferences(params)
      paired = saved.readable and saved.valid and saved.preferences.enabled and saved.preferences.annotation is not None
      check = now + 1.
    if not client.is_connected() and not client.connect(False):
      time.sleep(.5)
      continue
    sm.update(0)
    now = time.monotonic()
    if not healthy(sm, now):
      channel.clear()
      due = now + 1.
      continue
    began = time.thread_time()
    sample = capture(client, encoder, packed)
    if sample is None:
      due = now + .05
      continue
    frame, exposure, w, h, lb = sample
    net.setInput(image)
    # Prepare first. Encoding under load can consume the whole post-V-ASM slot.
    if paired and not wait_for_slot(lambda: messaging.recv_one(monitor), exposure):
      missed += 1
      due = time.monotonic() + PERIOD
      continue
    submitted = time.monotonic()
    if submitted - exposure > .18:
      due = submitted + PERIOD
      continue
    heads = net.forward(student.OUTPUTS)
    elapsed = time.monotonic() - submitted
    # At most five submissions per second. Slow DSP calls and CPU pressure reduce the rate.
    load = sm['deviceState'].cpuUsagePercent
    busy = len(load) >= 2 and min(load[0], load[1]) >= 95
    due = submitted + (1. if elapsed > .035 else .40 if busy else PERIOD)
    boxes = student.decode(heads, lb, h)
    stamp = time.monotonic()
    age = stamp - exposure
    if age > MAX_AGE:
      continue
    rpy = sm['extrinsicsCalibration'].rpyCalib
    camera = Camera(w, h, rpy if sm.valid['extrinsicsCalibration'] and len(rpy) == 3 else (0., 0., 0.))
    speed = float(sm['carState'].vEgo)
    rate = sm['deviceMotion'].angularVelocityDevice
    yaw = float(rate.z) if sm.valid['deviceMotion'] and stamp - sm.logMonoTime['deviceMotion'] * 1e-9 < .25 and rate.valid and math.isfinite(rate.z) else 0.
    seen = locate(camera, boxes, student.Regions(packed, lb), lb, speed, yaw, age)
    if time.monotonic() - exposure > MAX_AGE:
      continue
    channel.publish(seen, stamp_ns=round(stamp * 1e9), age_s=age, frame_id=frame, profiles=silhouettes(camera, boxes, speed), yaw=yaw)
    count += 1
    cpu += time.thread_time() - began
    latency += elapsed
    if stamp - start >= 30:
      cloudlog.event('render_objects', hz=count/(stamp-start), worker_cpu_ms=cpu*1000/count, dsp_ms=latency*1000/count, missed=missed)
      start, count, missed, cpu, latency = stamp, 0, 0, 0., 0.


def main():
  from openpilot.common.swaglog import cloudlog
  os.sched_setaffinity(0, RENDER_OBJECTS)
  os.nice(10)
  if detect.cv2 is not None:
    detect.cv2.setNumThreads(1)
  demand = channel.view_demand()
  channel.clear()
  while True:
    if not demand():
      time.sleep(.5)
      continue
    try:
      with detector() as (net, encoder):
        try:
          run(demand, net, encoder)
        finally:
          channel.clear()
    except Exception:
      cloudlog.exception('Display detector unavailable')
      time.sleep(30)


if __name__ == '__main__':
  main()
