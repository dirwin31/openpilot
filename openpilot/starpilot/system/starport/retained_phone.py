"""Refresh the phone plane during a car UI draw, using the last completed hardware layers."""
from __future__ import annotations

import threading
import time

from openpilot.starpilot.system.starport.frame_source import FORMAT_NV12

MAX_HOLD_NS = 100_000_000
MAX_SCENE_AGE_NS = 180_000_000


def phone_client(stream):
  from msgq.visionipc import VisionIpcClient
  from openpilot.starpilot.system.phone_projection.ipc import VIPC_NAME
  return VisionIpcClient(VIPC_NAME, stream, conflate=True)


def geometry(frame):
  return frame.width, frame.height, frame.stride, frame.uv_offset


class RetainedPhone:
  def __init__(self, readback, producer, request):
    self.readback, self.producer, self.request = readback, producer, request
    self.compositor = readback.compositor
    self.condition = threading.Condition(self.compositor.lock)
    self.interval = request.interval_us * 1000
    self.due = self.expires = self.last_phone = self.last_full = 0
    self.last_extra = 0
    self.period = 50_000_000
    self.hold_until = 0
    self.snapshot = self.stream = self.layout = None
    self.stop = threading.Event()
    self.extra = self.unique = self.missed = 0
    self.thread = threading.Thread(target=self._run, name="phone-plane", daemon=True)

  def start(self):
    self.thread.start()

  def presentation_time(self, captured, submitted):
    return submitted if self.last_extra >= captured or (self.last_phone and submitted - captured <= MAX_HOLD_NS) else captured

  def fresh(self, captured):
    return captured > self.last_extra or time.monotonic_ns() - captured <= MAX_HOLD_NS

  def close(self):
    with self.condition:
      self.stop.set()
      self.condition.notify()
    if self.thread.is_alive():
      self.thread.join(timeout=1.0)

  def pause(self):
    self.snapshot = None

  def phone_layer(self, camera):
    with self.condition:
      if self.stop.is_set() or not camera or not camera.picture or camera.frame is None or self.compositor.video_count != 1:
        self.pause()
        return None
      shape = geometry(camera.frame)
      if self.stream != camera.stream_type or shape != self.layout:
        self.pause()
      self.layout = shape
      return camera

  def latch(self, camera):
    self.pause()
    if camera is None or self.readback.broken or not camera.client.is_connected():
      return None
    frame = camera.client.recv(timeout_ms=0)
    if frame is not None:
      camera.frame = frame
      camera._texture_needs_update = True
      if geometry(frame) != self.layout or frame.fd < 0:
        return None
      try:
        self.compositor.replace_phone(frame)
      except (OSError, RuntimeError, ValueError):
        self.missed += 1
        return None
    return camera.client.timestamp_eof

  def retain(self, camera, timestamp, captured, submitted, *, rendered=False):
    elapsed = submitted - self.last_full
    if 0 < elapsed < MAX_SCENE_AGE_NS:
      self.period = (self.period * 3 + elapsed) // 4
    self.last_full = submitted
    self.due = max(self.due, submitted) + self.interval
    if not timestamp or self.readback.broken or self.readback.misses or self.stop.is_set():
      return
    self.unique += timestamp != self.last_phone
    self.last_phone = timestamp
    self.stream = camera.stream_type
    self.snapshot = self.compositor.retain()
    # A slow bird's-eye draw can consume the entire camera hold budget before submission.
    self.hold_until = min(captured + MAX_SCENE_AGE_NS, submitted + MAX_HOLD_NS) if rendered else captured + MAX_HOLD_NS
    self.expires = min(self.hold_until, submitted + self.period - self.interval // 2)
    self.condition.notify()

  def stats(self):
    counts = {"phone_only_frames": self.extra, "unique_phone_frames": self.unique, "phone_refresh_misses": self.missed}
    self.extra = self.unique = self.missed = 0
    return counts

  def _refresh(self, client, now):
    frame = client.recv(timeout_ms=0)
    if frame is None or client.timestamp_eof <= self.last_phone:
      return
    if frame.fd < 0 or geometry(frame) != self.layout or self.producer.pending_request() != self.request:
      self.pause()
      return
    pixels = self.compositor.refresh_phone(self.snapshot, frame)
    if pixels is None:
      self.stop.set()
      self.missed += 1
      return
    self.readback._last = pixels
    if time.monotonic_ns() >= self.hold_until or self.producer.pending_request() != self.request:
      self.pause()
      self.missed += 1
      return
    if self.producer.publish(self.request, pixels, now, FORMAT_NV12, advance=False):
      self.last_extra = now
      self.extra += 1
      self.unique += 1
      self.last_phone = client.timestamp_eof
      self.due = max(self.due, now) + self.interval
    else:
      self.missed += 1

  def target(self):
    return max(self.last_full + self.interval * 3 // 4, self.due - self.interval // 4)

  def _run(self):
    client = stream = None
    try:
      with self.condition:
        while not self.stop.is_set():
          now = time.monotonic_ns()
          target = self.target()
          if self.snapshot is None or now >= self.expires or target >= self.expires:
            self.condition.wait()
          elif now < target:
            self.condition.wait((target - now) / 1e9)
          elif client is None or stream != self.stream or not client.is_connected():
            stream = self.stream
            client = phone_client(stream)
            if not client.connect(False):
              self.pause()
          else:
            self._refresh(client, now)
            if self.due - self.interval // 4 <= now:
              self.condition.wait(0.004)
    except (OSError, RuntimeError, ValueError) as error:
      print(f"Phone plane refresh disabled: {error}", flush=True)
      self.stop.set()
