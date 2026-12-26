import math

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


def test_a_failed_frame_blanks_the_layer_and_the_next_good_frame_recovers(tmp_path, monkeypatch):
  from openpilot.common import swaglog
  path = str(tmp_path / 'objects')
  now = 10.
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  logged = []
  monkeypatch.setattr(swaglog.cloudlog, 'exception', logged.append)
  publish([Seen(VEHICLE, .95, 10., -3.6)], frame_id=0, stamp_ns=round(now*1e9), path=path, yaw=0.)
  layer.update(0., True, [], 150., 4., lambda x: 0.)
  assert layer.live

  def broken(*args, **kwargs):
    raise ValueError('bad sample')
  monkeypatch.setattr(layer.memory, 'observe', broken)
  for i in range(1, 4):
    now = 10. + i*.2
    publish([Seen(VEHICLE, .95, 10., -3.6)], frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    assert layer.update(0., True, [], 150., 4., lambda x: 0.) == []
  assert layer.failed and not layer.live and not layer.shown
  assert len(logged) == 1, 'one log per failure run, not per frame'

  monkeypatch.undo()
  for i in range(4, 12):
    now = 10. + i*.2
    publish([Seen(VEHICLE, .95, 10., -3.6)], frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    cars = layer.update(0., True, [], 150., 4., lambda x: 0.)
  assert layer.live and not layer.failed and len(cars) == 1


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


def test_lane_alignment_only_between_confident_lines():
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import lane_offset
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  renderer, _ = _renderer_with_scene()
  scene = renderer.scene
  assert abs(lane_offset(scene, 12., -3.2) + .4) < .01
  assert lane_offset(scene, 12., -1.7) == 0.
  assert lane_offset(scene, 200., -3.2) == 0.
  scene.lane_probs[0] = .1
  assert lane_offset(scene, 12., -3.2) == 0.


def test_cross_traffic_uses_drawn_street_but_not_an_ambiguous_or_truncated_one():
  import math
  import numpy as np
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import cross_streets, crossing_pose
  roads = np.array([[[24., -20.], [24., 20.]], [[0., 0.], [70., 0.]]])
  streets = cross_streets(roads, (2., .1))
  assert len(streets) == 1
  x, y, angle = crossing_pose(28., 7., 1, streets)
  assert 24. < x < 26. and y == .25 * x and abs(angle - math.pi / 2 - .1) < 1e-6
  assert crossing_pose(28., 7., 1, streets + [(29., 0., -20., 20.)]) == (28., 7., math.pi / 2)
  assert crossing_pose(28., 7., 1, [(24., 0., -20., 0.)]) == (28., 7., math.pi / 2)


def test_display_keeps_adjacent_and_queued_cars_but_drops_a_double_and_a_lead_copy():
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import distinct_cars
  cars = [(1., (x, y, 0.), i) for i, (x, y) in enumerate([(6., -3.5), (11., -3.5), (6., 0.), (6., 3.5)])]
  cars.append((.4, (8.5, -3.3, .1), 5))
  assert distinct_cars(cars, [(6., 0., 0.)]) == [(1., (11., -3.5, 0.)), (1., (6., -3.5, 0.)), (1., (6., 3.5, 0.))]


def test_crossing_duplicates_are_checked_along_the_street():
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import crossing_pose, distinct_cars
  streets = [(24., 0., -20., 20.)]
  left = crossing_pose(28., 0., -1, streets)
  right = crossing_pose(21., 0., 1, streets)
  duplicate = crossing_pose(21., 2., 1, streets)
  cars = [(1., left, 1), (1., right, 2), (.6, duplicate, 3)]
  assert distinct_cars(cars, []) == [(1., left), (1., right)]


def test_cross_traffic_ignores_unmatched_maps_routes_and_overpasses():
  import numpy as np
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  renderer, _ = _renderer_with_scene()
  renderer.map_underlay = object()
  renderer._map_road = (2, 0)
  renderer._map_segments = np.array([[[x, -20.], [x, 20.]] for x in (20., 22., 24.)])
  renderer._map_kinds = np.array([[-1, 0], [2, 1], [2, 0]])
  renderer._map_locked = True
  assert not renderer._cross_streets()
  renderer._map_matched = True
  assert renderer._cross_streets() == [(24., 0., -20., 20.)]


def test_crossing_car_stays_on_its_street_when_the_gate_flickers(tmp_path, monkeypatch):
  from openpilot.starpilot.render_objects.memory import Shown
  path = str(tmp_path / 'latch')
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  monkeypatch.setattr(layer.cross_traffic, 'update', lambda *args: shown)
  streets = [(24., 0., -20., 20.)]
  xs = []
  for i in range(30):
    now = 10. + i * .05
    publish([], frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    # Score dithering around the entry limit, and a slow patch below the entry speed.
    score, vy = (.56 if (i // 2) % 2 == 0 else .5), (10. if i < 20 else 3.5)
    shown = [Shown(VEHICLE, 28.5, -4. + i * .25, 1., True, crossing=1., track_id=-1, score=score, vy=vy)]
    cars = layer.update(0., True, [], 150., 4., lambda x: 0., get_streets=lambda: streets)
    if cars:
      xs.append(cars[0][1][0])
  assert len(xs) > 20 and max(xs[-20:]) - min(xs[-20:]) < .3


def test_crossing_car_lets_go_of_its_street_once_after_the_hold(tmp_path, monkeypatch):
  from openpilot.starpilot.render_objects.memory import Shown
  path = str(tmp_path / 'release')
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  monkeypatch.setattr(layer.cross_traffic, 'update', lambda *args: shown)
  streets = [(24., 0., -20., 20.)]
  xs = []
  for i in range(30):
    now = 10. + i * .05
    publish([], frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    vy = 10. if i < 10 else 1.  # stops: fails even the looser gate from frame 10
    shown = [Shown(VEHICLE, 28.5, 0., 1., True, crossing=1., track_id=-1, score=.9, vy=vy)]
    layer.update(0., True, [], 150., 4., lambda x: 0., get_streets=lambda: streets)
    xs.append(layer._streets.get(-1, (None, 1.))[1] * 28.5)
  assert xs[9] == 25.5 and all(x == 25.5 for x in xs[10:19]) and all(x == 28.5 for x in xs[20:])


def test_latched_street_wins_over_a_street_entering_the_window():
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import match_street
  streets = [(24., 0., -20., 20.), (29., 0., -20., 20.)]
  assert match_street(27., 0., streets) is None
  assert match_street(27., 0., streets, prefer=24.4) == (24., 0.)
  assert match_street(27., 0., streets[:1], prefer=31.) == (24., 0.)


def test_crossing_profile_fades_on_missed_frames_without_a_second_hold(tmp_path, monkeypatch):
  from openpilot.starpilot.render_objects.memory import Shown
  path = str(tmp_path / 'crossing')
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  monkeypatch.setattr(layer.cross_traffic, 'update', lambda *args: shown)
  streets = [(24., 0., -20., 20.)]
  for i in range(16):
    now = 10. + i * .1
    publish([], frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    shown = [Shown(VEHICLE, 28., i - 6., 1., True, crossing=1., track_id=-1, score=.9, vy=10., unseen=max(0., now-11.))]
    cars = layer.update(0., True, [], 150., 4., lambda x: 0., get_streets=lambda: streets)
    if i == 10:
      assert len(cars) == 1 and cars[0][1][0] == 25.5
    if i == 14:
      assert len(cars) == 1 and 0. < cars[0][0] < .3
  assert not cars and not layer.failed


def test_signal_heads_share_one_row_per_intersection_and_keep_their_own_lamps():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.render_objects.memory import Shown
  renderer, _ = _renderer_with_scene()
  markers = [Shown(TRAFFIC_LIGHT, x, y, 1., False, lamp=lamp) for x, y, lamp in
             [(26., 8., 2), (30., -10., 1), (33., .5, 0), (63., 1., 1)]]
  places = renderer._marker_places(markers)
  assert places[0][1] == 63.
  assert [(o.lamp, x, round(y, 2)) for o, x, y, _ in places[1:]] == [(1, 30., -6.65), (0, 30., 0.), (2, 30., 6.65)]
  assert markers[0].x == 26. and markers[0].y == 8.


def test_signal_row_follows_rotated_shifted_map_and_stays_on_its_deck():
  import math
  import numpy as np
  import pytest
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.render_objects.memory import Shown
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import CONTROL_SIDE_M
  from openpilot.starpilot.ui.birds_eye_map import STREET
  renderer, _ = _renderer_with_scene()
  renderer._map_locked = renderer._map_matched = True
  renderer._map_road = (STREET, 0)
  renderer._map_segments = np.array([[[0., 0.], [60., 0.]]])
  renderer._map_kinds = np.array([[STREET, 0]])
  renderer._map_shift = (-1., .1)
  renderer.scene.edges = []  # the model's own edges come first
  lights = [Shown(TRAFFIC_LIGHT, 20., y, 1., False) for y in (-9., 7.)]
  places = renderer._marker_places(lights)
  for _, x, y, _ in places:
    assert abs((y + 1.) * math.cos(.1) - x * math.sin(.1)) == pytest.approx(CONTROL_SIDE_M)
  assert places[0][1] > places[1][1]
  renderer._map_kinds[0, 1] = 1
  assert renderer._marker_places(lights)[0][1] == 20.


def test_posts_stay_on_their_spot_of_ground_while_the_car_turns():
  import numpy as np
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.render_objects.memory import Shown
  renderer, _ = _renderer_with_scene()
  now, dt, speed, yaw = [0.], .05, 5., .4
  renderer.clock = lambda: now[0]
  scene = renderer.scene
  scene.v_ego, scene.yaw_rate = 0., 0.
  posts = np.array([(30., -9.), (31., 1.), (33., 8.)])
  lights = lambda: [Shown(TRAFFIC_LIGHT, x, y, 1., False, track_id=i + 1) for i, (x, y) in enumerate(posts)]  # noqa: E731
  feet = lambda: {o.track_id: np.array((x, y)) for o, x, y, _ in renderer._ease_markers(renderer._marker_places(lights()))}  # noqa: E731
  for _ in range(40):
    now[0] += dt
    before = feet()
  assert np.ptp([p[0] for p in before.values()]) < .1, 'waiting, they are lined up across the road'
  scene.v_ego, scene.yaw_rate = speed, yaw
  c, s = math.cos(yaw * dt), math.sin(yaw * dt)
  carry = lambda p: np.array([(p[..., 0] - speed * dt) * c + p[..., 1] * s, p[..., 1] * c - (p[..., 0] - speed * dt) * s]).T  # noqa: E731
  for _ in range(50):
    now[0] += dt
    posts, held = carry(posts), {key: carry(p) for key, p in before.items()}
    before = feet()
    assert all(np.hypot(*(before[key] - held[key])) < .01 for key in held)


def test_stop_signs_keep_both_edges_without_duplicate_posts_or_moving_people():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.render_objects.classes import PERSON, STOP_SIGN
  from openpilot.starpilot.render_objects.memory import Shown
  renderer, _ = _renderer_with_scene()
  person = Shown(PERSON, 12., -8., 1., False)
  left = Shown(STOP_SIGN, 14., -10., 1., False)
  stale = Shown(STOP_SIGN, 15., 3., .6, False, unseen=.8)
  right = Shown(STOP_SIGN, 16., 10., 1., False)
  places = renderer._marker_places([person, left, stale, right])
  assert [(o, x, round(y, 2)) for o, x, y, _ in places] == [(left, 15., -6.65), (right, 15., 6.65), (person, 12., -8.)]


def test_signal_row_eases_when_a_head_joins_and_keeps_heads_being_passed():
  import numpy as np
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.render_objects.memory import Shown
  renderer, _ = _renderer_with_scene()
  now = [0.]
  renderer.clock = lambda: now[0]
  a = Shown(TRAFFIC_LIGHT, 30., -6., 1., False, track_id=1, lamp=1)
  b = Shown(TRAFFIC_LIGHT, 31., 6., 1., False, track_id=2, lamp=1)
  first = {o.track_id: (x, y) for o, x, y, _ in renderer._ease_markers(renderer._marker_places([a, b]))}
  now[0] = .05
  c = Shown(TRAFFIC_LIGHT, 33., 0., 1., False, track_id=3, lamp=1)  # moves the row's middle range
  eased = {o.track_id: (x, y) for o, x, y, _ in renderer._ease_markers(renderer._marker_places([a, b, c]))}
  raw = {o.track_id: (x, y) for o, x, y, _ in renderer._marker_places([a, b, c])}
  for tid in (1, 2):
    assert abs(raw[tid][0] - first[tid][0]) > .4
    assert abs(eased[tid][0] - first[tid][0]) < .5 * abs(raw[tid][0] - first[tid][0])
  # A row being passed keeps its road-edge width instead of dropping to the fallback.
  renderer.scene.edges = [np.full_like(renderer.scene.grid, y) for y in (-5., 5.)]
  renderer.scene.grid = renderer.scene.grid.copy()
  passing = [Shown(TRAFFIC_LIGHT, x, y, 1., False, track_id=10 + i) for i, (x, y) in enumerate([(-.5, -9.), (1., 9.)])]
  assert sorted(round(y, 2) for _, _, y, _ in renderer._marker_places(passing)) == [-4.65, 4.65]
  for edge in renderer.scene.edges:
    edge[renderer.scene.grid < 0.] = np.nan
  assert sorted(round(y, 2) for _, _, y, _ in renderer._marker_places(passing)) == [-4.65, 4.65]
  # A head's own range noise does not move its post once the row is settled.
  renderer.scene.v_ego = 0.
  rng = np.random.default_rng(0)
  feet = []
  for k in range(1, 12):
    now[0] = 1. + k * .05
    noisy = [Shown(TRAFFIC_LIGHT, o.x + rng.uniform(-.5, .5), o.y + rng.uniform(-.5, .5), 1., False, track_id=o.track_id)
             for o in (a, b)]
    feet.append(renderer._ease_markers(renderer._marker_places(noisy)))
  for frame in feet:
    assert np.ptp([x for _, x, _, _ in frame]) < .01
    assert sorted(round(y, 2) for _, _, y, _ in frame) == [-4.65, 4.65]


def test_split_screen_signal_heads_fit_side_by_side_and_stale_head_is_unlit(monkeypatch):
  from types import SimpleNamespace
  import numpy as np
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.starpilot.render_objects.memory import Shown
  from openpilot.starpilot.ui import render_target

  renderer, _ = _renderer_with_scene()
  renderer.objects.live = True
  renderer._markers = SimpleNamespace(id=1)
  monkeypatch.setattr(render_target, 'software_renderer', lambda: False)
  drawn = []
  monkeypatch.setattr(ber.rl, 'draw_texture_pro', lambda tex, src, dest, *args:
                      drawn.append((dest.x + dest.width / 2, dest.y + dest.height, dest.width / 4, src.x / 96)))
  renderer.scene.edges = [np.full_like(renderer.scene.grid, y) for y in (-2., 2.)]
  renderer.objects.shown = [Shown(TRAFFIC_LIGHT, 55. + i, y, 1., False, lamp=lamp, unseen=age)
                            for i, (y, lamp, age) in enumerate([(4., 2, 0.), (-4., 1, .1), (0., 2, .6)])]
  rect = ber.rl.Rectangle(600, 0, 520, 600)
  renderer._traffic_controls(renderer.scene, rect, ber.bem.view_params(rect))
  renderer._markers = None
  drawn.sort()
  assert [tile for _, _, _, tile in drawn] == [5, 2, 6]
  assert np.ptp([foot for _, foot, _, _ in drawn]) < .01
  assert all(a[0] + a[2] / 2 < b[0] - b[2] / 2 for a, b in zip(drawn, drawn[1:], strict=False))


def _seen_beside(tmp_path, path_of_car, speed=20., seconds=4.):
  """(measured x, drawn x, drawn y) per frame of one car, positions relative to us, on a road with lines 1.8 m either side."""
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  scene = _renderer_with_scene()[0].scene
  path, now, out = str(tmp_path / 'beside'), 10., []
  layer = ObjectLayer(Reader(path, lambda: round(now*1e9)), lambda: now)
  for i in range(round(seconds * 10)):
    now = 10. + i * .1
    x, y = path_of_car(i * .1)
    publish([Seen(VEHICLE, .95, x, y)] if x > 0. else [], frame_id=i, stamp_ns=round(now*1e9), path=path, yaw=0.)
    out += [(x, pose[0], pose[1]) for _, pose in layer.update(speed, True, [], 95., 4., lambda x: 0., scene)]
  assert not layer.failed
  return out


def test_a_car_we_pass_stays_in_its_lane_while_its_box_is_cut_off(tmp_path):
  def passed(t):
    x = 26. - 8. * t
    return x, -3.6 if x > 8. else -3.6 + .16 * (8. - x)  # the picture's edge cuts off its outer side
  drawn = _seen_beside(tmp_path, passed)
  beside = [y for x, _, y in drawn if x < 8.]
  assert len(beside) > 5 and max(beside) < -2.7


def test_a_car_beside_us_that_really_moves_over_is_followed(tmp_path):
  drawn = _seen_beside(tmp_path, lambda t: (6., min(0., -3.6 + 1.8 * max(0., t - 1.))), seconds=5.)
  assert drawn[8][2] < -2.7 and abs(drawn[-1][2]) < 1.


def _follow(path, yaw_rate=0., speed=8., road=0., dt=.075):
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import LeadCourses
  courses = LeadCourses()
  return [courses.update(k * dt, speed, yaw_rate, [(x, y, road)])[0] for k, (x, y) in enumerate(path)]


def test_a_lead_turning_off_points_along_the_ground_it_covers():
  # We drive on at 8 m/s; the lead does too, steering right at .4 rad/s.
  path, x, y, h = [], 18., 0., 0.
  for _ in range(24):
    path.append((x, y))
    x, y, h = x + (8. * math.cos(h) - 8.) * .075, y + 8. * math.sin(h) * .075, h + .4 * .075
  headings = _follow(path)
  assert abs(headings[-1] - h) < .25 and headings[0] == 0.
  assert _follow([(18., 0.)] * 24)[-1] == 0., 'one keeping its lane points along the road'


def test_a_lead_ahead_does_not_slide_sideways_while_we_turn():
  # A lead that has stopped: its body stays put over the ground while our view turns round it.
  path = []
  for k in range(20):
    h = .3 * .075 * k
    path.append((18. * math.cos(h), -18. * math.sin(h)))
  headings = _follow(path, yaw_rate=.3, speed=0.)
  assert abs(headings[-1] + .3 * .075 * 19) < .05


def test_lead_courses_fall_back_to_the_road_without_our_own_motion():
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import LeadCourses
  assert LeadCourses().update(1., None, 0., [(20., 0., .2)]) == [.2]


def test_two_leads_on_the_same_car_point_the_same_way():
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import LeadCourses
  courses, x, y, h = LeadCourses(), 18., 0., 0.
  for k in range(24):
    places = [(x, y, 0.)] if k < 20 else [(x, y, 0.), (x + .2, y + .1, 0.)]
    headings = courses.update(k * .075, 8., 0., places)
    x, y, h = x + (8. * math.cos(h) - 8.) * .075, y + 8. * math.sin(h) * .075, h + .4 * .075
  assert headings[0] > .3 and abs(headings[0] - headings[1]) < .05
