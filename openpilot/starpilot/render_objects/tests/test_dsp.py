from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.render_objects import daemon, student
from openpilot.starpilot.render_objects.classes import TRAFFIC_LIGHT, VEHICLE


def test_native_layout_and_frame_lifetime(monkeypatch):
  raw = np.zeros(800 * 1408 + 380 * 1408, np.uint8)
  buf = SimpleNamespace(frame_id=7, data=raw)
  client = SimpleNamespace(width=1344, height=760, stride=1408, uv_offset=800*1408, frame_id=7,
                           timestamp_eof=1_000_000_000, num_buffers=18, recv=lambda timeout: buf)
  monkeypatch.setattr(daemon.time, 'clock_gettime_ns', lambda _: 1_020_000_000)
  calls = []

  def encode(y, uv, packed):
    assert y.shape == (760, 1344) and uv.shape == (380, 672, 2)
    assert np.shares_memory(y, raw) and np.shares_memory(uv, raw)
    calls.append(1)
    if len(calls) == 2:
      buf.frame_id += 1

  encoder = SimpleNamespace(encode=encode)
  packed = np.empty(student.INPUT, np.uint8)
  frame, _, w, h, lb = daemon.capture(client, encoder, packed)
  assert (frame, w, h, lb.width, lb.height) == (7, 1344, 760, 640, 362)
  assert daemon.capture(client, encoder, packed) is None
  buf.frame_id, client.timestamp_eof = 7, 1
  assert daemon.capture(client, encoder, packed) is None
  assert len(calls) == 2


@pytest.mark.parametrize('stride', [8, 16, 32])
def test_native_head_order_stride_units_and_lamp(stride):
  lb = daemon.detect.Letterbox(640, 362, 1., 1.)
  heads = {name: np.full(shape, -20., np.float32) for name, shape in student.OUTPUTS.items()}
  i = (192//stride)*(640//stride) + 320//stride
  heads[f'cls_s{stride}'][i, [VEHICLE, student.RED]] = [2., 4.]
  heads[f'reg_s{stride}'][i] = [1., 2., 3., 4.]
  box, = student.decode(list(heads.values()), lb, 384)
  assert (box.cls, box.lamp) == (TRAFFIC_LIGHT, 1)
  assert box[2:6] == (320-stride, 192-2*stride, 320+3*stride, 192+4*stride)


def test_health_gates():
  class Messages(dict):
    valid = dict.fromkeys(['deviceState', 'drivingModelData', 'carState'], True)
    logMonoTime = dict.fromkeys(valid, 1_000_000_000)

  device = SimpleNamespace(memoryUsagePercent=55, thermalStatus='ok')
  model = SimpleNamespace(frameDropPerc=0.)
  sm = Messages(deviceState=device, drivingModelData=model, carState=SimpleNamespace(vEgo=0.))
  assert daemon.healthy(sm, 1.1)
  assert not daemon.healthy(sm, 2.)
  device.thermalStatus = 'overheated'
  assert not daemon.healthy(sm, 1.1)
  device.thermalStatus = 'ok'
  model.frameDropPerc = 2.
  assert not daemon.healthy(sm, 1.1)


def test_wait_for_fresh_monitor_completion():
  old = SimpleNamespace(valid=True, logMonoTime=900_000_000)
  fresh = SimpleNamespace(valid=True, logMonoTime=999_000_000)
  invalid = SimpleNamespace(valid=False, logMonoTime=fresh.logMonoTime)

  def slot(*events, exposure=.95):
    return daemon.wait_for_slot(iter(events).__next__, exposure, lambda: 1_000_000_000)

  assert slot(old, fresh)
  assert not slot(old, old)
  assert not slot(invalid)
  assert not slot(None)
  assert not slot(fresh, exposure=.7)


def test_manifest_integrity(monkeypatch, tmp_path):
  monkeypatch.setattr(daemon, 'ASSETS', tmp_path)
  (tmp_path / 'runtime.json').write_text('{}')
  with pytest.raises(ValueError, match='manifest'):
    daemon.verify()


def test_exposure_compensation_uses_vehicle_motion_once():
  camera = SimpleNamespace(locate=lambda *args, **kwargs: ((30., -2.), False, None))
  box = daemon.detect.Box(VEHICLE, .38, 50, 50, 100, 100)
  seen, = daemon.locate(camera, [box], None, None, 20., 0., .1)
  assert (seen.x, seen.y) == (28., -2.)


def test_uint8_input_is_checked_as_bytes():
  from openpilot.starpilot.vision_dsp import ReplayNet
  net = ReplayNet.__new__(ReplayNet)
  net.image_shape, net.bgr_input, net.u8_input, net.input = (1, 1, 6, 4), False, True, None
  with pytest.raises(ValueError):
    net.setInput(np.zeros((1, 1, 6, 4), np.float32))
  with pytest.raises(ValueError):
    net.setInput(np.zeros((1, 6, 4, 1), np.uint8))
  image = np.zeros((1, 1, 6, 4), np.uint8)
  net.setInput(image)
  assert net.input is image
