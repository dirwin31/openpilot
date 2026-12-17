from openpilot.selfdrive.ui.onroad.birds_eye_objects import ObjectLayer
from openpilot.starpilot.render_objects.channel import Reader, Seen, publish
from openpilot.starpilot.render_objects.classes import VEHICLE, TRAFFIC_LIGHT


def test_fresh_objects_confirm_coast_and_expire(tmp_path):
  path = str(tmp_path / 'objects')
  now = 10.
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  objects = [Seen(VEHICLE, .95, 10., 0.), Seen(VEHICLE, .96, 10., -3.6), Seen(TRAFFIC_LIGHT, .9, 24., 3., lamp=1)]
  leads = [(None, (12., 0., 0.))]

  def update():
    return layer.update(0., True, leads, 150., 4., lambda x: 0.)

  for i in range(8):
    now = 10. + i*.2
    publish(objects, frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    cars = update()
    if i == 0:
      assert not cars and not update()
  assert layer.live and not layer.failed
  assert len(cars) == 1 and cars[0][1][1] == -3.6
  assert any(o.cls == TRAFFIC_LIGHT and o.lamp == 1 for o in layer.shown)
  now += .08
  assert len(update()) == 1
  now += 1.
  assert not update() and not layer.live and not layer.shown


def test_camera_controls_use_observed_lamps_without_map_inference(monkeypatch):
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import RECT, _renderer_with_scene
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.starpilot.render_objects.memory import Shown
  from openpilot.starpilot.ui import render_target
  renderer, _ = _renderer_with_scene()
  renderer.objects.live = True
  renderer._markers = SimpleNamespace(id=1)
  monkeypatch.setattr(render_target, "software_renderer", lambda: False)
  sources = []
  monkeypatch.setattr(ber.rl, 'draw_texture_pro', lambda tex, src, *args: sources.append(src.x))
  view = ber.bem.view_params(RECT)
  for color, age in ((0, 0.), (1, .2), (2, .2), (2, .6)):
    renderer.objects.shown = [Shown(TRAFFIC_LIGHT, 20., 0., 1., False, lamp=color, unseen=age)]
    renderer._traffic_controls(renderer.scene, RECT, view)
  renderer.objects.shown = [Shown(TRAFFIC_LIGHT, -1., 2., 1., False, lamp=2)]
  renderer._traffic_controls(renderer.scene, RECT, view)
  assert sources == [2*96, 5*96, 6*96, 2*96, 2*96]
  renderer._markers = None


def test_confirmed_roadside_object_passes_ego_between_detector_updates(tmp_path):
  from openpilot.starpilot.render_objects.classes import HYDRANT
  path = str(tmp_path / 'passing')
  now = 0.
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  xs = []
  for frame in range(21):
    now = 1. + frame / 11
    if frame % 3 == 0:
      seen = [Seen(HYDRANT, .95, 12. - 8.*(now-1.), 4.)] if frame <= 6 else []
      publish(seen, frame_id=frame, stamp_ns=round(now*1e9), path=path, yaw=0.)
    layer.update(8., True, [], 150., 4., lambda x: 0.)
    if frame >= 3:
      obj, = layer.shown
      assert abs(obj.y - 4.) < .01
      xs.append(obj.x)
  assert xs[0] > 0 > xs[-1]
  assert all(abs(a-b-8./11) < .02 for a, b in zip(xs[:-1], xs[1:], strict=True))
