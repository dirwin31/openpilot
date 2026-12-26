import ctypes
import math
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.navigation.road_tiles import EXTENT, MAJOR, MOTORWAY, STREET, RoadTile, TileKey, world_xy
from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.starpilot.ui import birds_eye_map as bm

LAT, LON = 36.1, -115.15


def _north_south_tile(lat=LAT, lon=LON):
  """One tile holding a straight street running north-south through (lat, lon)."""
  wx, wy = world_xy(lat, lon)
  key = TileKey(14, int(wx), int(wy))
  px = (wx - key.x) * EXTENT
  points = np.array([(px, 0.0), (px, EXTENT * 0.5), (px, EXTENT - 1.0)], dtype=np.float32)
  return RoadTile(key, {STREET: (points, np.array([0, 3], dtype=np.int32))})


class _Reader:
  def __init__(self, tiles):
    self.tiles, self.wanted, self.jobs = {t.key: t for t in tiles}, (), 0

  def want(self, keys):
    self.wanted = tuple(keys)

  def snapshot(self, keys):
    return {k: self.tiles[k] for k in keys if k in self.tiles}

  def submit(self, job):
    self.jobs += 1
    job()

  def close(self):
    pass


class _Feed:
  def __init__(self, fix):
    self.fix, self.reads = fix, 0

  def read(self):
    self.reads += 1
    return SimpleNamespace(fix=self.fix)


class _Clock:
  def __init__(self, t=100.0):
    self.t = t

  def __call__(self):
    return self.t


def _fix(lat=LAT, lon=LON, bearing=0.0, speed=10.0, at=100.0, accuracy=None):
  return SimpleNamespace(latitude=lat, longitude=lon, bearing=bearing, speed=speed, monotonic=at, bearing_accuracy=accuracy)


def _drive(steps, yaw_rate=0.0):
  """The heading (degrees) after each (seconds, speed, GPS bearing, accuracy[, yaw rate in deg/s]) step at 10 Hz."""
  clock, feed = _Clock(), _Feed(None)
  underlay = bm.MapUnderlay(reader=_Reader([]), feed=feed, clock=clock)
  headings = []
  for seconds, speed, bearing, accuracy, *turning in steps:
    for _ in range(round(seconds * 10)):
      clock.t += 0.1001
      feed.fix = _fix(bearing=bearing, speed=speed, at=clock.t, accuracy=accuracy)
      underlay.update(math.radians(turning[0]) if turning else yaw_rate)
    headings.append(math.degrees(underlay._bearing) % 360)
  return headings


def test_to_car_turns_north_and_east_into_forward_and_right():
  assert bm.to_car([(10.0, 0.0)], 0.0, 0.0, 0.0) == pytest.approx(np.array([[10.0, 0.0]]))
  assert bm.to_car([(0.0, 10.0)], 0.0, 0.0, math.pi / 2) == pytest.approx(np.array([[10.0, 0.0]]), abs=1e-9)
  assert bm.to_car([(10.0, 0.0)], 0.0, 0.0, math.pi / 2) == pytest.approx(np.array([[0.0, -10.0]]), abs=1e-9), 'north is left when facing east'
  assert bm.to_car([(5.0, 2.0)], 5.0, 0.0, 0.0, lateral=1.5) == pytest.approx(np.array([[0.0, 3.5]]))
  m = bm.pose_matrix(3.0, -4.0, 0.7, lateral=0.5, turn=0.1)
  assert (np.array([8.0, 1.0, 0.0, 1.0]) @ m.T)[:2] == pytest.approx(bm.to_car([(8.0, 1.0)], 3.0, -4.0, 0.7, 0.5, 0.1)[0])


def test_road_at_finds_the_nearest_forward_line():
  segments = np.array([[(0.0, 3.0), (30.0, 3.0)], [(0.0, -1.0), (30.0, 1.0)], [(12.0, -20.0), (12.0, 20.0)]])
  y, angle = bm.road_at(segments)
  assert y == pytest.approx(-1.0 + 2.0 * 12.0 / 30.0) and angle == pytest.approx(math.atan(2.0 / 30.0))
  assert bm.road_at(segments[2:]) is None, 'a cross street is not the road ahead'
  assert bm.road_at(np.empty((0, 2, 2))) is None


def test_underlay_builds_each_tile_once_off_the_render_path_and_places_its_street_under_the_car():
  clock, reader = _Clock(), _Reader([_north_south_tile()])
  feed = _Feed(_fix(bearing=0.0, speed=0.0))
  underlay = bm.MapUnderlay(reader=reader, feed=feed, clock=clock)
  underlay.decorate = lambda anchor: 'drawn'
  (anchor, pose), = underlay.update()
  assert anchor.drawn == 'drawn' and reader.jobs == 1
  (road_class, line), = anchor.lines
  car = bm.to_car(line, *pose)
  assert road_class == STREET and np.abs(car[:, 1]).max() < 0.5, 'the street runs straight ahead'
  feed.fix = _fix(lat=LAT + 200.0 / 111_000, bearing=0.0, speed=0.0)
  for step in range(1, 4):
    clock.t = 100.0 + step
    (again, moved), = underlay.update()
  assert again is anchor and reader.jobs == 1, 'driving on never rebuilds a tile'
  assert moved[0] - pose[0] == pytest.approx(200.0, abs=2.0)


def test_underlay_reads_gps_at_10_hz_and_dead_reckons_between():
  clock = _Clock()
  feed = _Feed(_fix(bearing=90.0, speed=20.0, at=99.5))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  (_, (n0, e0, bearing)), = underlay.update()
  assert bearing == pytest.approx(math.pi / 2)
  clock.t = 100.05
  (_, (n1, e1, _)), = underlay.update()
  assert feed.reads == 1 and e1 - e0 == pytest.approx(1.0, abs=0.01) and n1 == pytest.approx(n0)
  feed.fix = _fix(bearing=200.0, speed=0.3, at=100.2)
  clock.t = 100.2
  assert underlay.update()[0][1][2] == pytest.approx(math.pi / 2), 'a creeping bearing is noise'
  feed.fix = None
  clock.t = 100.4
  assert underlay.update() is None
  assert bm.MapUnderlay(reader=_Reader([]), feed=_Feed(_fix(bearing=None)), clock=_Clock()).update() is None


def test_a_new_fix_eases_in_instead_of_jumping():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.0, speed=30.0, at=100.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  (_, (n0, _, _)), = underlay.update()
  clock.t = 100.1
  (_, (n1, _, _)), = underlay.update()
  assert n1 - n0 == pytest.approx(3.0, abs=0.01)
  feed.fix = _fix(lat=LAT + 4.0 / 111_320, bearing=0.0, speed=30.0, at=100.1)  # 1 m ahead of where the car is shown
  clock.t = 100.1 + bm.FEED_PERIOD_S
  (_, (n2, _, _)), = underlay.update()
  shown = n1 + 30.0 * bm.FEED_PERIOD_S
  assert n2 == pytest.approx(shown, abs=0.05), 'no jump the frame the fix lands'
  clock.t += 1.2
  (_, (n3, _, _)), = underlay.update()
  assert n3 == pytest.approx(shown + 30.0 * 1.2 + 1.0, abs=0.1), 'then it settles on the fix'
  feed.fix = _fix(lat=LAT + 500.0 / 111_320, bearing=0.0, speed=30.0, at=clock.t)
  clock.t += 2 * bm.FEED_PERIOD_S
  (_, (n4, _, _)), = underlay.update()
  assert n4 - n3 > 400.0, 'a relocation is shown at once'


def test_far_tiles_are_not_placed():
  far = _north_south_tile(lat=LAT + 0.05)
  underlay = bm.MapUnderlay(reader=_Reader([far]), feed=_Feed(_fix(speed=0.0)), clock=_Clock())
  assert underlay.update() == []


def test_map_ops_draw_major_roads_last_and_alignment_eases_onto_the_model_road():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  line = np.array([(-50.0, 4.0), (0.0, 4.0), (60.0, 4.0)])
  lines = [(MOTORWAY, line), (STREET, line + 20.0)]
  anchor = bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines))
  cells = ber._map_cells(anchor)
  assert cells.layers[-1][0] == MOTORWAY, 'major roads draw last'
  assert [c for c, _ in cells.layers] == [STREET, MOTORWAY], 'ground roads use one fill apiece'
  assert len(cells.calls) == len(cells.centres) + 1, 'one strip per cell and class'
  assert [key for *_, key in cells.calls] == [c for c, layer in cells.layers for _ in layer], 'flat calls keep the draw order'
  assert len(cells.cell_of) == len(cells.calls)
  view, _ = _renderer_with_scene()
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 5.0]
  for _ in range(200):
    lateral, turn = view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
  assert lateral == pytest.approx(-4.0, abs=0.05) and abs(turn) < 1e-6


def test_map_lines_are_cut_into_cells_and_each_cells_pieces_join_into_one_strip():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  long_road = ber._densify(np.array([(0.0, 0.0), (450.0, 0.0)]), ber.MAP_CELL / 2)
  pieces = [long_road[lo:hi] for lo, hi in ber._cuts(long_road, ber.MAP_CELL)]
  assert len(pieces) >= 4 and all(np.ptp(p[:, 0]) <= ber.MAP_CELL + 1e-6 for p in pieces)
  assert pieces[0][0, 0] == 0.0 and pieces[-1][-1, 0] == 450.0
  assert all(a[-1].tolist() == b[0].tolist() for a, b in zip(pieces[:-1], pieces[1:], strict=True)), 'no gaps'
  bend = np.array([(x, 0.002 * max(x, 0.0) ** 2) for x in np.arange(-150.0, 150.0, 5.0)])
  cells = ber._map_cells(bm.Anchor(0.0, 0.0, 1.0, ((STREET, bend),), bm.segments_of([(STREET, bend)])))
  ends = [np.frombuffer((ctypes.c_float * (n * 2)).from_address(ptr), dtype=np.float32).reshape(-1, 2)
          for c, layer in cells.layers if c < ber.MAP_EDGE_KEY for _, (ptr, n) in layer]
  assert len(ends) >= 2
  tails = {tuple(np.round(v, 3)) for strip in ends for v in (strip[-2], strip[-1])}
  heads = [tuple(np.round(v, 3)) for strip in ends for v in (strip[0], strip[1])]
  assert sum(head in tails for head in heads) == 2 * (len(ends) - 1), 'pieces meet edge to edge on a curve'
  lines = [(STREET, np.array([(10.0, 10.0), (10.0, 60.0)])), (STREET, np.array([(30.0, 10.0), (30.0, 60.0)]))]
  cells = ber._map_cells(bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines)))
  ((_, layer),) = [x for x in cells.layers if x[0] < ber.MAP_EDGE_KEY]
  assert len(layer) == 1 and layer[0][1][1] == 2 * 2 + 2 + 2 * 2, 'two ribbons and a two-vertex bridge in one call'
  assert cells.radii[0] >= np.hypot(25.0, 25.0)


def test_the_route_near_the_car_is_cut_once_and_placed_like_a_tile():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.0, speed=0.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  assert underlay.route(((LAT, LON), (LAT + 0.01, LON))) is None, 'nothing before the first fix'
  underlay.update()
  route = tuple((LAT + i * 0.002, LON) for i in range(-20, 21))  # 0.002 deg ~ 222 m: the car sits on it
  (anchor, pose) = underlay.route(route)
  (road_class, line), = anchor.lines
  assert road_class == bm.LINK and np.hypot(*line.T).max() < bm.ROUTE_REACH_M + 250.0, 'only the route near the car'
  car = bm.to_car(line, *pose)
  assert np.abs(car[:, 1]).max() < 1.0 and car[:, 0].min() < 0 < car[:, 0].max(), 'the route runs straight through the car'
  assert underlay.route(route)[0] is anchor, 'kept while the car stays close'
  feed.fix = _fix(lat=LAT + 800.0 / 111_000, bearing=0.0, speed=0.0)
  clock.t += 1.0
  underlay.update()
  assert underlay.route(route)[0] is not anchor, 'cut again once the car has moved on'
  assert underlay.route(()) is None


def test_map_matching_snaps_the_car_onto_its_road():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  far = np.array([(-50.0, 40.0), (60.0, 40.0)])  # 40 m to the side: beyond any GPS error
  near = np.array([(-50.0, 15.0), (60.0, 21.0)])  # 15 m right of the GPS fix and angled 3 degrees
  def placed(*lines):
    anchor = bm.Anchor(0.0, 0.0, 1.0, tuple((MOTORWAY, l) for l in lines), bm.segments_of([(MOTORWAY, l) for l in lines]))
    return [(anchor, (0.0, 0.0, 0.0))]
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego = 10.0
  view.scene.edges = view.scene.lanes = []
  view._map_alignment(view.scene, placed(far))
  assert not view._map_locked, 'no road near enough: not matched, so not shown'
  lateral, turn = view._map_alignment(view.scene, placed(far, near))
  assert view._map_locked, 'stopped or without a model road it still matches'
  y0 = 15.0 + 50.0 * 6.0 / 110.0
  assert turn == pytest.approx(-math.atan(6.0 / 110.0)) and lateral == pytest.approx(-y0), \
    'the first match snaps: the road under the car, turned to the road'
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 9.0]

  straight = placed(np.array([(-50.0, 4.0), (60.0, 4.0)]))

  def drive(lane, seconds):
    view.scene.lanes = [edge * (lane + y) for y in (-5.4, -1.8, 1.8, 5.4)]
    for _ in range(round(seconds / 0.05)):
      now[0] += 0.05
      shift = view._map_alignment(view.scene, straight)
    return shift
  lateral, turn = drive(0.5, 15.0)
  assert lateral == pytest.approx(-3.5, abs=0.02), "with a model, the road is in the car's lane, wherever the road's edges are"
  assert turn == pytest.approx(0.0, abs=1e-4), 'which runs the way the road does'
  assert drive(-0.5, 1.5)[0] == pytest.approx(-4.5, abs=0.02), 'and stays in it'
  assert -4.4 < drive(2.7, 0.35)[0] < -2.5, 'to another lane it glides'
  assert drive(2.7, 6.0)[0] == pytest.approx(-1.3, abs=0.02)
  view.scene.edges = []
  now[0] += ber.MAP_LOCK_LOST_S + 0.1
  view._map_alignment(view.scene, placed(far))
  assert not view._map_locked, 'moving without a match for a while hides it again'


def test_a_road_matched_for_a_moment_does_not_pull_the_map_over():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego = 25.0
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 5.0]

  def drive(road_class, y, seconds):
    line = [(road_class, np.array([(-50.0, y), (60.0, y)]))]
    anchor = bm.Anchor(0.0, 0.0, 1.0, tuple(line), bm.segments_of(line), seg_class=np.array([road_class], np.int8))
    for _ in range(round(seconds / 0.05)):
      now[0] += 0.05
      lateral, _ = view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
    return lateral
  assert drive(MOTORWAY, 0.0, 2.0) == pytest.approx(0.0)
  for _ in range(5):  # a frontage road 12 m over is matched again and again, never for long
    assert drive(STREET, 12.0, 0.8 * ber.MAP_JUMP_CONFIRM_S) == pytest.approx(0.0)
    assert view._map_road[0] == MOTORWAY and view._map_locked
    drive(MOTORWAY, 0.0, 0.2)
  assert drive(STREET, 12.0, ber.MAP_JUMP_CONFIRM_S + 12.0) == pytest.approx(-12.0, abs=0.2), 'one that stays is our road'
  assert view._map_road[0] == STREET


def test_traffic_controls_show_only_on_the_cars_own_road_one_per_intersection():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.navigation.building_tiles import STOP_SIGN, TRAFFIC_SIGNALS, YIELD_SIGN
  road = np.array([(-50.0, 0.0), (99.0, 0.0)])         # straight ahead (north, east)
  side = np.array([(40.0, 3.0), (40.0, 60.0)])          # a side street off to the right
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((STREET, road), (STREET, side)), bm.segments_of([(STREET, road), (STREET, side)]))
  controls = np.array([
    (TRAFFIC_SIGNALS, 60.0, 0.5),    # on the road
    (TRAFFIC_SIGNALS, 75.0, 1.0),    # the same intersection's other approach: one light
    (STOP_SIGN, 40.0, 12.0),         # the side street's stop sign: not for this car
    (YIELD_SIGN, 90.0, -1.0),
    (STOP_SIGN, -10.0, 0.0),         # behind
  ], dtype=np.float32)
  mesh = SimpleNamespace(controls=controls)

  class Underlay:
    def buildings(self):
      return [(mesh, (0.0, 0.0, 0.0))]
  view, _ = _renderer_with_scene()
  view.scene.v_ego = 10.0
  view.scene.edges = []
  view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
  view.map_underlay, view._map_vis, view._map_shift = Underlay(), 1.0, (0.0, 0.0)
  places = view._control_places(view.scene, view.view_config())
  assert [cls for cls, _, _, _ in places] == [TRAFFIC_SIGNALS, YIELD_SIGN]
  assert places[0][1] == pytest.approx(60.0, abs=0.1) and len(places) == ber.CONTROL_MAX
  view.scene.stop_d = 52.0
  assert view._control_places(view.scene, view.view_config())[0][1] == 60.0, 'the mapped post stays put when the planned stop moves'
  view._map_vis = 0.0
  assert view._control_places(view.scene, view.view_config()) == [], 'not while the map is hidden'


def test_tile_anchor_knows_each_segments_class_and_bridge_level_and_road_at_names_the_segment():
  from openpilot.starpilot.navigation.road_tiles import BRIDGE
  key = TileKey(14, 100, 200)
  points = np.array([(0, 0), (100, 0), (200, 0), (0, 50), (100, 50)], dtype=np.float32)
  tile = RoadTile(key, {MOTORWAY: (points[:3], np.array([0, 3], np.int32)), STREET: (points[3:], np.array([0, 2], np.int32))},
                  flags={MOTORWAY: np.array([BRIDGE], np.uint8)}, layers={MOTORWAY: np.array([2], np.int8)})
  cls, level = bm.tile_anchor(tile).class_level()
  assert cls.tolist() == [MOTORWAY, MOTORWAY, STREET] and level.tolist() == [2, 2, 0]
  plain_cls, plain_level = bm.Anchor(0.0, 0.0, 1.0, (), np.zeros((3, 2, 2))).class_level()
  assert plain_cls.tolist() == [-1] * 3 and plain_level.tolist() == [0] * 3, 'anchors without them: unknown, on the ground'
  segments = np.array([[[0.0, 5.0], [30.0, 5.0]], [[0.0, -2.0], [30.0, -2.0]]])
  assert bm.road_at(segments, x=10.0, index=True) == (-2.0, 0.0, 1)


def test_the_road_the_car_is_on_is_highlighted_while_the_map_shows(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  monkeypatch.setattr(ber, '_software', lambda: False)
  view._map_road, view._map_vis = (MOTORWAY, 0), 1.0
  assert view._own_road_fill() == (ber.ROAD, 215), 'only where overpasses are held back to cross over it'
  monkeypatch.setattr(ber, '_software', lambda: True)
  view._map_road, view._map_vis = None, 0.0
  assert view._own_road_fill() == (ber.ROAD, 215), 'no map: the plain road, a little see-through'
  view._map_road, view._map_vis = (MOTORWAY, 0), 1.0
  assert view._own_road_fill() == (ber.OWN_ROAD, 255), 'the road it is on, opaque, a step lighter than the map'
  assert sum(ber.OWN_ROAD) > sum(ber.map_key_rgb(MOTORWAY)) and len(set(ber.MAP_FILL.values())) == 1, 'every other road one grey'
  view._map_vis = 0.5
  rgb, alpha = view._own_road_fill()
  assert alpha == pytest.approx(235) and rgb != ber.ROAD, 'eased with the map fading in'
  view._map_road = (-1, 0)
  assert view._own_road_fill() == (ber.ROAD, 215), 'a road of unknown class keeps the plain fill'


def test_the_matched_map_replaces_model_road_edges_but_keeps_lane_lines(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _draw_ops, _renderer_with_scene
  view, _ = _renderer_with_scene()
  monkeypatch.setattr(ber, '_software', lambda: False)
  view.road_fill = True
  now = [100.0]
  view.clock = lambda: now[0]

  def colors(ops):
    return [(op[3].r, op[3].g, op[3].b, op[3].a) for op in _draw_ops(ops)]

  reference = view._reference(720.0, view.config.x_max)
  road = view._road_draw(view.scene, reference)
  edge_rgb = (150, 158, 176)
  assert road.road and any(rgba[:3] == edge_rgb for rgba in colors(road.lines))

  line = np.array([[-50.0, 0.0], [150.0, 0.0]])
  lines = ((MOTORWAY, line),)
  anchor = bm.Anchor(0.0, 0.0, 1.0, lines, bm.segments_of(lines), seg_class=np.array([MOTORWAY], np.int8))
  view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
  view._map_vis = 1.0
  fused = view._road_draw(view.scene, reference)
  assert not fused.road
  assert 0 < len(fused.lines) < len(road.lines)
  assert colors(fused.lines) == [rgba for rgba in colors(road.lines) if rgba[:3] != edge_rgb]
  assert view._road_draw(view.scene, reference) is fused

  now[0] += 1.0
  view._map_alignment(view.scene, [(anchor, (0.0, -100.0, 0.0))])
  fallback = view._road_draw(view.scene, reference)
  assert fallback.road and colors(fallback.lines) == colors(road.lines)


def test_the_cars_level_counts_its_own_road_rising_onto_a_bridge_ahead():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  own_ground = [[-10.0, 0.0], [40.0, 0.0]]
  own_deck = [[40.0, 0.0], [120.0, 0.0]]
  crossing = [[50.0, -30.0], [50.0, 30.0]]   # a street bridge over it: crosses, so never matched ahead
  segments = np.array([own_ground, own_deck, crossing])
  kinds = np.array([[MOTORWAY, 0], [MOTORWAY, 1], [STREET, 2]], np.int8)
  oneway = np.zeros(3, bool)
  assert ber.BirdsEyeRenderer._own_level(segments, oneway, kinds, (MOTORWAY, 0)) == 1, 'its own deck stays under its fill'
  kinds[1] = (MAJOR, 1)  # a different road ahead on a bridge: not the car's
  assert ber.BirdsEyeRenderer._own_level(segments, oneway, kinds, (MOTORWAY, 0)) == 0


def test_with_the_road_fill_off_the_model_road_still_fills_in_its_map_roads_color_while_the_map_shows(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  view.road_fill = False
  assert view._road_pair(view.scene, (ber.ROAD, 215)) == [], 'no map: no fill, as StarPort set it'
  monkeypatch.setattr(ber, '_software', lambda: True)
  view._map_road, view._map_vis = (MOTORWAY, 0), 1.0
  assert len(view._road_pair(view.scene, view._own_road_fill())) == 2, 'the map shows: the car stands on its road'


def test_the_cars_map_colored_road_is_only_its_ego_lane():
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  grid = np.arange(0.0, 60.0, 1.0)
  full = lambda y: np.full(grid.shape, y)  # noqa: E731
  scene = SimpleNamespace(grid=grid, lanes=[full(y) for y in (-4.77, -1.57, 1.91, 5.21)], lane_probs=np.array([0.1, 0.98, 1.0, 0.9]),
                          lane_ystds=[], edges=[full(-2.66), full(7.55)], edge_ystds=[])
  (a, _), (b, _) = ber.BirdsEyeRenderer._lane_pair(scene)
  assert a[0] == pytest.approx(-1.57 - ber.SLAB_MARGIN) and b[0] == pytest.approx(1.91 + ber.SLAB_MARGIN), \
    'the ego lane a margin past its lines, even with a sure outer line beside it'
  scene.edges = [full(-1.6), full(1.95)]
  (a, _), (b, _) = ber.BirdsEyeRenderer._lane_pair(scene)
  assert (a[0], b[0]) == (-1.6, 1.95), 'never past the road edges'
  scene.edges = [full(-2.66), full(7.55)]
  scene.lane_probs = np.array([0.1, 0.2, 0.3, 0.9])
  (a, _), (b, _) = ber.BirdsEyeRenderer._lane_pair(scene)
  assert (a[0], b[0]) == (pytest.approx(-1.57 - ber.SLAB_MARGIN), pytest.approx(1.91 + ber.SLAB_MARGIN)), \
    'unsure ego lines: still the ego lane, not the edges'
  scene.lanes = []
  assert ber.BirdsEyeRenderer._lane_pair(scene) == [], 'no lane lines: nothing'


def test_the_highlighted_lane_stays_narrow_and_glides_to_new_sides():
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  grid = np.arange(0.0, 60.0, 1.0)
  full = lambda y: np.full(grid.shape, y)  # noqa: E731
  scene = SimpleNamespace(grid=grid, lanes=[full(y) for y in (-5.0, -1.7, 1.7, 5.0)], lane_probs=np.array([0.1, 0.98, 1.0, 0.9]),
                          lane_ystds=[], edges=[full(-8.0), full(8.0)], edge_ystds=[])
  for probs in ([0.1, 0.98, 1.0, 0.9], [0.9, 0.98, 1.0, 0.9], [0.1, 0.3, 0.2, 0.1]) * 10:
    scene.lane_probs = np.array(probs)
    (a, _), (b, _) = view._steady_lane_pair(scene)
    assert (a[0], b[0]) == (pytest.approx(-1.7 - ber.SLAB_MARGIN), pytest.approx(1.7 + ber.SLAB_MARGIN)), \
      'the ego lane however sure the model is of any line'
  scene.lanes = [full(y) for y in (-4.5, -1.2, 2.2, 5.5)]  # the lane moves: eases over, does not jump
  (_, _), (b, _) = view._steady_lane_pair(scene)
  assert 1.7 + ber.SLAB_MARGIN < b[0] < 2.2 + ber.SLAB_MARGIN


def _turning_scene(points, lanes=(-5.2, -1.7, 1.8, 5.3)):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  scene = ber.BirdsEyeScene()
  scene.lanes = [np.full(scene.grid.shape, float(y)) for y in lanes]
  scene.path_points = np.asarray(points, dtype=np.float64)
  scene.path = bem.resample_line(scene.path_points[:, 0], scene.path_points[:, 1], scene.grid, extend_back=False)
  return ber, scene


def _arc(radius, degrees, side=1):
  a = np.radians(np.linspace(0.0, degrees, 33))
  return np.stack((radius * np.sin(a), side * radius * (1 - np.cos(a))), axis=1)


@pytest.mark.parametrize('side', [1, -1])
def test_the_highlighted_lane_ends_where_the_path_turns_out_of_it(side):
  ber, scene = _turning_scene(_arc(8.0, 90.0, side))
  pair = ber.BirdsEyeRenderer._lane_until_turn(scene, ber.BirdsEyeRenderer._lane_pair(scene))
  shown = scene.grid[np.isfinite(pair[0][0])]
  assert shown[0] == scene.grid[0] and 3.0 < shown[-1] < 8.0


def test_the_highlighted_lane_stays_through_a_lane_change_and_a_bend_it_follows():
  x = np.linspace(0.0, 80.0, 33)
  for points in (np.stack((x, 3.5 * np.clip(x / 40.0, 0, 1)), axis=1), np.stack((x[:1].repeat(33), x[:1].repeat(33)), axis=1)):
    ber, scene = _turning_scene(points)
    pair = ber.BirdsEyeRenderer._lane_pair(scene)
    assert ber.BirdsEyeRenderer._lane_until_turn(scene, pair) is pair
  ber, scene = _turning_scene(_arc(60.0, 60.0))
  scene.lanes = [scene.path + y for y in (-5.2, -1.7, 1.8, 5.3)]
  pair = ber.BirdsEyeRenderer._lane_pair(scene)
  assert ber.BirdsEyeRenderer._lane_until_turn(scene, pair) is pair


def test_lines_too_far_apart_to_be_a_lane_are_not_highlighted():
  ber, scene = _turning_scene([(0.0, 0.0), (50.0, 0.0)], lanes=(-9.0, -5.0, 5.0, 9.0))
  pair = ber.BirdsEyeRenderer._lane_until_turn(scene, ber.BirdsEyeRenderer._lane_pair(scene))
  assert not np.isfinite(pair[0][0]).any()


def test_the_path_is_drawn_through_a_turn_that_doubles_back():
  ber, scene = _turning_scene(_arc(4.0, 150.0))
  scene.valid = True
  view = ber.BirdsEyeRenderer(text=SimpleNamespace())
  end = view._build_path(scene, view._reference(1000.0, 60.0), scene.draw_distance).end
  assert end[:2] == pytest.approx((4.0 * math.sin(math.radians(150)), 4.0 * (1 - math.cos(math.radians(150)))), abs=0.05)
  assert not bem.turns_off(_arc(60.0, 40.0)) and not bem.turns_off(np.zeros((33, 2)))
  _, rows = bem.path_along(_arc(20.0, 90.0), 1.0, 10.0)
  assert rows[-1, 0] == pytest.approx(10.0), 'a lead or a stop ahead still cuts it'


def test_a_map_lane_once_shown_needs_less_room_to_stay():
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  grid = np.arange(0.0, 60.0, 1.0)
  full = lambda y: np.full(grid.shape, y)  # noqa: E731
  scene = SimpleNamespace(grid=grid, lanes=[full(y) for y in (-5.2, -1.7, 1.8, 5.3)], lane_probs=np.array([0.1, 0.98, 1.0, 0.1]),
                          edges=[full(-1.7 - 3.5 * 0.6), full(1.8 + 3.5 * 0.2)])
  assert ber.BirdsEyeRenderer._map_lane_lines(scene, 2) == [], '0.6 lane of room: too little for a new lane'
  assert len(ber.BirdsEyeRenderer._map_lane_lines(scene, 2, shown=(1, 0))) == 1, 'enough for one already shown'


def test_the_map_turns_until_its_road_runs_along_the_cars_lane():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego, view.scene.draw_distance = 20.0, 80.0
  grid = view.scene.grid
  view.scene.edges = []
  off = math.tan(math.radians(6.0))  # the GPS heading is 6 degrees off
  line = np.array([(x, 2.0 + x * off) for x in (-60.0, 0.0, 60.0, 300.0)])
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((MOTORWAY, line),), bm.segments_of([(MOTORWAY, line)]))

  def drive(lines, seconds):
    view.scene.lanes = lines
    for _ in range(round(seconds / 0.05)):
      now[0] += 0.05
      shift = view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
    return shift
  straight = [np.full(grid.shape, y) for y in (-5.4, -1.8, 1.8, 5.4)]
  drive(straight, 1.0)
  lateral, turn = drive(straight, 6.0)
  assert math.degrees(turn) == pytest.approx(-6.0, abs=0.05)
  on_screen = bm.to_car(line, 0.0, 0.0, 0.0, lateral, turn)
  assert np.abs(on_screen[:, 1]).max() < 0.1, 'the whole road lies in the lane'
  bent = [y + 0.01 * np.clip(grid, 0.0, None) ** 2 for y in (-5.4, -1.8, 1.8, 5.4)]
  assert drive(bent, 2.0)[1] == pytest.approx(turn, abs=1e-3), 'a lane leaving the road does not turn the map with it'
  fanned = [straight[0], straight[1] - np.clip(grid - 10.0, 0.0, None), straight[2] + np.clip(grid - 10.0, 0.0, None), straight[3]]
  assert drive(fanned, 2.0)[1] == pytest.approx(turn, abs=1e-3), 'nor does too little of one'


def test_the_map_goes_over_to_the_right_road_once_and_stays_there():
  # Held on a road that by now is further off than GPS ever is, the map goes to the road the car is on by GPS.
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego, view.scene.draw_distance, view.scene.edges = 28.0, 80.0, []
  view.scene.lanes = [np.full(view.scene.grid.shape, y) for y in (-5.4, -1.8, 1.8, 5.4)]
  highway = -ber.MAP_BIAS_MAX - 1.0
  lines = [(MOTORWAY, np.array([(-60.0, highway), (300.0, highway)])), (STREET, np.array([(-60.0, 0.5), (300.0, 0.5)]))]
  anchor = bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines), seg_class=np.array([MOTORWAY, STREET], np.int8))
  view._map_shift, view._map_slide_target, view._map_locked, view._map_lock_at = (-highway, 0.0), -highway, True, 0.0
  view._map_road = (MOTORWAY, 0)
  roads = []
  for _ in range(240):
    now[0] += 0.05
    lateral, _ = view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
    roads.append(view._map_road[0])
  assert roads[-1] == STREET and lateral == pytest.approx(-0.5, abs=0.05)
  assert np.count_nonzero(np.diff(roads)) <= 1, 'and not back'


def _on_a_highway(*lines, v_ego=25.0):
  """(view, drive) of a car in the middle of its lane on the first of lines. drive(seconds, lane, bearing) holds it there
  with the lane's middle at those y over the grid, the map's bearing a function of the time, and gives the map's turns less that."""
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego, view.scene.draw_distance, view.scene.edges = v_ego, 100.0, []
  lines = [(MOTORWAY, np.array(line)) for line in lines]
  anchor = bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines))

  def drive(seconds, lane=0.0, bearing=lambda t: 0.0):
    view.scene.lanes, turns = [lane + np.full(view.scene.grid.shape, y) for y in (-5.4, -1.8, 1.8, 5.4)], []
    for _ in range(round(seconds / 0.05)):
      now[0] += 0.05
      heading = bearing(now[0])
      turns.append(view._map_alignment(view.scene, [(anchor, (0.0, 0.0, heading))])[1] - heading)
    return np.degrees(turns)
  return view, anchor, drive


def test_the_map_does_not_swing_with_gps_while_the_lane_shows_its_heading():
  _, _, drive = _on_a_highway([(-90.0, 0.0), (300.0, 0.0)])
  drive(4.0)
  assert np.abs(drive(6.0, bearing=lambda t: math.radians(3.0) * math.sin(t))).max() < 0.2


def test_the_map_does_not_turn_to_where_its_line_steps_aside():
  _, _, drive = _on_a_highway([(-90.0, 0.0), (30.0, 0.0), (45.0, 5.0), (300.0, 5.0)])  # a road that splits in two
  assert np.abs(drive(6.0)[20:]).max() < 0.5


def test_where_the_road_forks_the_map_goes_with_the_lane():
  ramp = [(x, 0.002 * x * x) for x in np.arange(0.0, 201.0, 20.0)]
  view, anchor, drive = _on_a_highway([(-90.0, 0.0), (300.0, 0.0)], ramp[:4], ramp[3:])
  drive(4.0)
  assert view._own_road.on(anchor, 0) and not view._own_road.on(anchor, 3), 'the lane runs along the highway'
  lane = 0.002 * np.clip(view.scene.grid, 0.0, None) ** 2
  drive(0.3, lane)
  assert not view._own_road.on(anchor, 3), 'not for one look at it'
  drive(3.0, lane)
  assert view._own_road.on(anchor, 3)


def test_the_map_turns_at_once_to_suit_a_road_it_goes_over_to():
  ramp = [(x, 0.002 * x * x) for x in np.arange(0.0, 201.0, 20.0)]
  view, anchor, drive = _on_a_highway([(-90.0, 0.0), (300.0, 0.0)], ramp)
  drive(20.0)  # long enough to be sure of a heading that the ramp shows to be 4 degrees off
  x = np.clip(view.scene.grid, 0.0, None)
  lane = 0.002 * x ** 2 + x * math.tan(math.radians(4.0))
  for _ in range(100):
    drive(0.05, lane)
    if view._own_road.on(anchor, 1):
      break
  assert view._own_road.on(anchor, 1)
  assert drive(1.5, lane)[-1] == pytest.approx(4.0, abs=0.5)


def test_a_wide_road_is_not_taken_for_the_ramp_beside_it():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  from openpilot.starpilot.navigation.road_tiles import LINK
  segments = np.array([[(-50.0, y), (90.0, y)] for y in (1.0, -4.0)])  # a ramp under the car, the highway beside it
  kinds, oneway = np.array([(LINK, 0), (MOTORWAY, 0)], np.int8), np.zeros(2, bool)
  pick = lambda y, width: BirdsEyeRenderer._road_near(segments, oneway, kinds, 12.0, y, width)  # noqa: E731
  assert pick(0.0, 7.0)[2] == 0 and pick(0.0, 7.0)[0] == pytest.approx(1.0), 'on the ramp'
  assert pick(0.0, 15.0)[2] == 1 and pick(0.0, 15.0)[0] == pytest.approx(-4.0), 'on the highway, where the ramp joins'
  assert pick(-4.0, 7.0)[2] == 1, 'and nearest to where the road was last'
  assert pick(60.0, 7.0) is None


def test_the_cars_lane_is_only_taken_from_lines_that_are_a_lane():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  grid = np.arange(0.0, 60.0, 1.0)
  centre = lambda a, b: BirdsEyeRenderer._lane_centre(SimpleNamespace(  # noqa: E731
    grid=grid, lanes=[np.full(grid.shape, y) for y in (a - 3.6, a, b, b + 3.6)]), 5.0)
  assert centre(-1.4, 2.2) == pytest.approx(0.4)
  assert centre(-6.0, 6.0) == 0.0, 'fanned out in a junction'
  assert centre(3.0, 6.5) == 0.0, 'not the lane the car is in'


def test_the_maps_correction_stays_with_the_ground_through_a_turn():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [10.0]
  view.clock = lambda: now[0]
  view.scene.v_ego, view.scene.yaw_rate = 5.0, 0.5
  view._map_shift, view._map_slide_at = (6.0, 0.0), now[0]
  for _ in range(40):  # one radian
    now[0] += 0.05
    lateral, _ = view._carry_map(view.scene, now[0])
  assert lateral == pytest.approx(6.0 * math.cos(1.0), abs=1e-6)


def test_named_streets_get_label_points_along_them_and_alleys_and_ramps_do_not():
  from openpilot.starpilot.navigation.road_tiles import LINK, MINOR
  north = np.array([(0.0, 0.0), (200.0, 0.0)])
  east = np.array([(50.0, -60.0), (50.0, 60.0)])
  lines = [(STREET, north), (MOTORWAY, east), (MINOR, east), (LINK, east), (STREET, east)]
  labels = bm.street_labels(lines, ['Main St', 'I 15', 'Alley', 'Ramp', ''])
  assert labels.names == ('Main St',) * 5 + ('I 15',) * 3
  assert labels.points[:5].tolist() == [[20.0, 0.0], [60.0, 0.0], [100.0, 0.0], [140.0, 0.0], [180.0, 0.0]]
  assert labels.headings[:5] == pytest.approx(0.0) and labels.headings[5:] == pytest.approx(math.pi / 2)
  key = TileKey(14, 100, 200)
  tile = RoadTile(key, {STREET: (np.array([(0, 0), (0, 4000)], np.float32), np.array([0, 2], np.int32))},
                  names={STREET: ('Elm St',)})
  assert set(bm.tile_anchor(tile).labels.names) == {'Elm St'}
  assert not len(bm.tile_anchor(_north_south_tile()).labels.points), 'old tiles carry no names'


def test_street_labels_name_the_cross_streets_ahead_and_keep_a_named_one_until_it_leaves():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  own = np.array([(-50.0, 0.0), (300.0, 0.0)])
  cross = [(STREET, np.array([(d, -80.0), (d, 80.0)])) for d in (30.0, 60.0, 90.0, 120.0)]
  lines = [(STREET, own)] + cross
  anchor = bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines),
                     labels=bm.street_labels(lines, ['Own Rd', 'First St', 'Second St', 'Third St', 'Fourth St']))
  view, _ = _renderer_with_scene()
  view._map_placed, view._map_vis, view._map_shift = [(anchor, (0.0, 0.0, 0.0))], 1.0, (0.0, 0.0)
  picked = view._pick_labels(0.0, 0.0, 4.0, 140.0, 1.0)
  assert [name for name, *_ in picked] == ['First St', 'Second St', 'Third St'], 'nearest cross streets, never the own road'
  assert len(picked) == ber.STREET_LABEL_MAX
  for _name, a, i, _ in picked:
    assert ber.STREET_LABEL_SIDE[0] < abs(a.labels.points[i][1]) < ber.STREET_LABEL_SIDE[1]
  view._street_names = [p for p in picked if p[0] != 'First St'] + [('Fourth St', anchor, 0, 0.5)]
  kept = view._pick_labels(0.0, 0.0, 4.0, 140.0, 2.0)
  assert [name for name, *_ in kept] == ['Second St', 'Third St', 'Fourth St'], 'shown streets stay ahead of a nearer new one'
  assert kept[2][3] == 0.5, 'and keep the time they appeared, so they do not fade in again'
  drawn = []
  view.text = SimpleNamespace(measure=lambda text, size: (40.0, 10.0), draw=lambda text, *args: drawn.append(text))
  rect = SimpleNamespace(x=0.0, y=0.0, width=1280.0, height=720.0)
  shown, _ = view._views(rect, view.view_config())
  view.clock, view._street_names_at = (lambda: 5.0), 5.0
  first = picked[0][2]  # First St, 30 m ahead: well below where the map fades out at the horizon
  view._street_names = [('First St', anchor, first, 0.0), ('Twin St', anchor, first, 0.0)]
  view._street_labels(rect, shown)
  assert set(drawn) == {'First St'}, 'a label that would overlap a nearer one is left out'
  drawn.clear()
  ahead = {round(float(p[0])): i for i, p in enumerate(anchor.labels.points[:9])}  # along the own road, every 40 m
  view._street_names = [('Near Rd', anchor, ahead[50], 0.0)]
  view._street_labels(rect, shown)
  assert drawn == ['Near Rd', 'Near Rd'], 'text and its shadow'
  drawn.clear()
  view._street_names = [('Far Rd', anchor, ahead[130], 0.0)]
  view._street_labels(rect, shown)
  assert drawn == [], 'none in the band where the map fades into the horizon'
  view._map_vis = 0.0
  view._street_labels(rect, shown)
  assert view._street_names == [], 'not while the map is hidden'


def test_mapd_lane_count_is_per_direction():
  from openpilot.starpilot.ui.onroad_map import lanes_each_way
  assert lanes_each_way(SimpleNamespace(lanes=3, oneWay=True, tileLoaded=True)) == 3
  assert lanes_each_way(SimpleNamespace(lanes=5, oneWay=False, tileLoaded=True)) == 2, 'centre turn lane to neither'
  assert lanes_each_way(SimpleNamespace(lanes=0, oneWay=True, tileLoaded=True)) == 0
  assert lanes_each_way(SimpleNamespace(lanes=4, oneWay=True, tileLoaded=False)) == 0


def test_mapd_lanes_beyond_the_models_are_added_on_the_side_with_room():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  scene = view.scene
  ones = np.ones_like(scene.grid)
  scene.lanes = [ones * y for y in (-5.4, -1.8, 1.8, 5.4)]
  scene.lane_probs = np.array([0.6, 0.95, 0.95, 0.6])
  scene.edges = [ones * -7.0, ones * 14.0]           # room for two more lanes on one side only
  assert ber.BirdsEyeRenderer._map_lane_lines(scene, 3) == [], 'the model already shows three lanes'
  added = ber.BirdsEyeRenderer._map_lane_lines(scene, 5)
  assert [outer for _, outer in added] == [3, 3]
  assert [float(line[0]) for line, _ in added] == pytest.approx([9.0, 12.6])
  added = ber.BirdsEyeRenderer._map_lane_lines(scene, 8)
  assert len(added) == 2, 'never past the road edge, whatever the count says'
  scene.edges = []
  assert ber.BirdsEyeRenderer._map_lane_lines(scene, 5) == [], 'no edges: nowhere to put them'


def test_light_state_follows_the_models_stop_decision():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.should_stop, scene.stop_d, scene.lead_one_d = False, None, None
  assert ber.BirdsEyeRenderer.light_state(scene, 40.0) == 'green'
  assert ber.BirdsEyeRenderer.light_state(scene, 90.0) is None, 'too far to say'
  scene.lead_one_d = 15.0
  assert ber.BirdsEyeRenderer.light_state(scene, 40.0) is None, 'behind a car: the car is why it slows'
  scene.should_stop = True
  assert ber.BirdsEyeRenderer.light_state(scene, 40.0) == 'red'


def test_sparse_navigation_route_crossing_the_car_is_preserved():
  ax, ay = bm.world_xy(LAT, LON)
  anchor = bm.route_anchor(((LAT - 0.05, LON), (LAT + 0.05, LON)), ax, ay)
  (_, line), = anchor.lines
  assert line[0, 0] == pytest.approx(-bm.ROUTE_REACH_M)
  assert line[-1, 0] == pytest.approx(bm.ROUTE_REACH_M)


def test_sign_jitter_is_held_without_delaying_a_new_sign():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  clock = _Clock()
  view.clock = clock
  assert view._sign_x('A', 140.) == 140.
  clock.t += 0.05
  assert view._sign_x('A', 141.5) == 140.
  assert view._sign_x('B', 155.) == 155.
  clock.t += 0.05
  assert 140. < view._sign_x('A', 148.) < 148.


def test_heading_eases_across_north():
  clock = _Clock()
  feed = _Feed(_fix(bearing=359.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  underlay.update()
  feed.fix = _fix(bearing=1.0, at=100.2)
  clock.t = 100.2
  bearing = underlay.update()[0][1][2]
  assert 359.0 < math.degrees(bearing) < 360.0


# GPS as the car stopped at a light on a straight road (00000165--f3d7c86d37, 1499-1506 s): (s, m/s, bearing, accuracy)
STRAIGHT_STOP = [(5.0, 14.0, 270.5, 1.5), (1.0, 9.6, 270.9, 2.4), (1.0, 7.8, 271.7, 2.9), (1.0, 5.9, 272.6, 3.9), (1.0, 4.3, 274.3, 5.3),
                 (1.0, 2.8, 276.8, 8.0), (0.5, 1.6, 281.1, 17.3), (1.0, 0.3, 286.6, 44.5), (60.0, 0.0, 131.0, 44.0)]


def test_the_map_stays_straight_when_the_car_stops_on_a_straight_road():
  headings = _drive(STRAIGHT_STOP)
  assert all(abs(heading - 270.5) < 3.0 for heading in headings)
  assert headings[-1] == headings[-2], 'and does not turn while the car waits'
  assert _drive(STRAIGHT_STOP, yaw_rate=None)[-1] > 275.0, 'the GPS bearing alone would leave it turned'


def test_a_slow_turn_is_followed_through_poor_gps_bearings():
  headings = _drive([(5.0, 10.0, 0.0, 1.5), (6.0, 1.8, 45.0, 16.0, 15.0), (2.0, 0.0, 45.0, 44.0)])
  assert headings[1] == pytest.approx(90.0, abs=12.0) and headings[2] == headings[1]


def test_one_wild_bearing_near_a_stop_does_not_turn_the_map():
  assert _drive([(5.0, 10.0, 268.0, 1.5), (1.0, 1.6, 292.7, 19.8)])[-1] == pytest.approx(268.0, abs=1.0)


def test_a_poor_first_heading_is_replaced_by_the_first_good_one():
  assert _drive([(2.0, 0.0, 200.0, 45.0), (0.2, 3.0, 90.0, 6.0)]) == pytest.approx([200.0, 90.0], abs=0.1)


def test_a_heading_taken_while_backing_up_is_dropped_once_the_car_drives_forward():
  assert math.remainder(_drive([(1.0, 3.0, 180.0, 9.0), (1.5, 4.0, 0.0, 6.0)])[-1], 360.0) == pytest.approx(0.0, abs=5.0)


def test_the_renderer_hands_the_map_the_models_yaw_rate():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  scene = ber.BirdsEyeScene()
  scene.yaw_rate = bem.yaw_rate(SimpleNamespace(orientationRate=SimpleNamespace(z=[0.2, 0.3])))
  scene.v_ego, scene.valid = 5.0, True
  seen = []
  view = SimpleNamespace(map_underlay=SimpleNamespace(update=lambda rate: seen.append(rate)), _yaw_rate=ber.BirdsEyeRenderer._yaw_rate)
  for scene.v_ego, scene.valid in ((5.0, True), (0.1, True), (5.0, False)):
    ber.BirdsEyeRenderer._navigation_route(view, scene, 100.0)
  assert seen == [pytest.approx(0.2), 0.0, None]
  assert bem.yaw_rate(SimpleNamespace(orientationRate=SimpleNamespace(z=[]))) is None


def test_turn_dead_reckons_along_the_new_course_while_the_view_rotates():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  underlay.update()
  clock.t += 0.2
  feed.fix = _fix(bearing=90., speed=10., at=clock.t - 0.2)
  underlay.update()
  assert underlay._car is not None
  _, _, north, east, heading = underlay._car
  assert north == pytest.approx(0., abs=1e-8) and east == pytest.approx(2.)
  assert 45. < math.degrees(heading) < 90.


def test_traffic_control_posts_stand_beside_the_cars_path_wherever_the_map_put_them(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.navigation.building_tiles import STOP_SIGN
  view, _ = _renderer_with_scene()
  view._map_vis = 1.0
  posts = []
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda x, y, w, h, c: posts.append(x))
  for name in ('draw_poly', 'draw_triangle', 'draw_circle_v', 'draw_rectangle_rounded'):
    monkeypatch.setattr(ber.rl, name, lambda *args: None)
  monkeypatch.setattr(view.text, 'draw', lambda *args: None, raising=False)
  monkeypatch.setattr(view.text, 'measure', lambda text, size: (size, size), raising=False)
  rect = ber.rl.Rectangle(0, 0, 800, 600)
  reference = view._reference(rect.height, 120.0).view
  for lateral in (-3.0, 0.5, 6.0):  # the map's node in the left lane, on the centre line, past the right lane
    view._sign_positions.clear()
    monkeypatch.setattr(view, '_control_places', lambda scene, v, lateral=lateral: [(STOP_SIGN, 30.0, lateral, ('m', 0))])
    view._traffic_controls(view.scene, rect, reference)
  assert len(posts) == 3 and max(posts) - min(posts) <= 1


def test_stop_sign_stays_up_while_the_car_waits_at_it():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.navigation.building_tiles import STOP_SIGN
  road = np.array([(-50.0, 0.0), (99.0, 0.0)])
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((STREET, road),), bm.segments_of([(STREET, road)]))
  view, _ = _renderer_with_scene()
  view.scene.edges = []
  view.scene.v_ego = 10.0
  view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])

  def shown(north):
    mesh = SimpleNamespace(controls=np.array([(STOP_SIGN, north, 0.0)], dtype=np.float32))

    class Underlay:
      def buildings(self):
        return [(mesh, (0.0, 0.0, 0.0))]
    view.map_underlay, view._map_vis, view._map_shift = Underlay(), 1.0, (0.0, 0.0)
    view._control_masks.clear()
    return bool(view._control_places(view.scene, view.view_config()))

  assert shown(3.5), 'two meters past the bumper, rolling up to the line'
  view.scene.v_ego = 0.0
  assert shown(3.5) and shown(-1.0), 'stopped at it, even where GPS puts it a little behind the bumper'
  view.scene.v_ego = 10.0
  assert not shown(-1.0), 'driven past'


def test_road_at_skips_a_one_way_road_running_against_the_car():
  ahead = np.array([[[0.0, 3.0], [30.0, 3.0]]])       # 3 m right, drawn the car's way
  against = np.array([[[30.0, -1.0], [0.0, -1.0]]])   # 1 m left: nearer, but drawn the other way
  segments = np.concatenate((ahead, against))
  assert bm.road_at(segments)[0] == pytest.approx(-1.0), 'without one-way data the nearer line wins'
  y, _ = bm.road_at(segments, oneway=np.array([True, True]))
  assert y == pytest.approx(3.0), 'the opposite carriageway is never matched'
  assert bm.road_at(segments, oneway=np.array([True, False]))[0] == pytest.approx(-1.0), 'a two-way road counts either way'


def test_tile_anchor_marks_one_way_segments_and_draws_turn_lanes_as_streets():
  from openpilot.starpilot.navigation.road_tiles import BRIDGE, LINK, ONEWAY, STREET_LINK
  key = TileKey(14, 100, 200)
  points = np.array([(0, 0), (100, 0), (200, 0), (0, 50), (100, 50), (0, 90), (90, 90)], dtype=np.float32)
  tile = RoadTile(key, {MOTORWAY: (points[:3], np.array([0, 3], np.int32)), LINK: (points[3:], np.array([0, 2, 4], np.int32))},
                  flags={MOTORWAY: np.array([ONEWAY | BRIDGE], np.uint8), LINK: np.array([STREET_LINK, ONEWAY], np.uint8)},
                  layers={MOTORWAY: np.array([1], np.int8), LINK: np.array([0, 0], np.int8)})
  anchor = bm.tile_anchor(tile)
  assert [c for c, _ in anchor.lines] == [MOTORWAY, STREET, LINK], 'the turn lane is a street; the ramp stays a link'
  assert anchor.info == ((ONEWAY | BRIDGE, 1), (STREET_LINK, 0), (ONEWAY, 0))
  assert anchor.oneway_mask().tolist() == [True, True, False, True]
  plain = bm.tile_anchor(_north_south_tile())
  assert not plain.oneway_mask().any() and plain.info == ((0, 0),)


@pytest.mark.skipif(bm._native_to_car is None, reason="native _ribbon not built")
def test_native_to_car_and_road_at_match_numpy(monkeypatch):
  # Bit-identical on the comma; macOS NumPy's matmul may round differently in the last bit.
  rng = np.random.default_rng(5)
  for k in range(200):
    points = rng.normal(0, 3000, (int(rng.integers(0, 50)), 2, 2))
    pose = (*rng.normal(0, 5000, 2), rng.uniform(-4, 4), rng.normal(0, 2), rng.normal(0, 0.01))
    segments = rng.normal(0, 30, (int(rng.integers(1, 80)), 2, 2))
    segments[rng.random(len(segments)) < 0.05] = np.nan
    oneway = rng.random(len(segments)) < 0.5 if k % 2 else None
    got = bm.to_car(points, *pose), bm.road_at(segments, x=8.0, max_y=25.0, max_angle=0.8, oneway=oneway, index=True)
    monkeypatch.setattr(bm, '_native_to_car', None)
    monkeypatch.setattr(bm, '_native_road_at', None)
    want = bm.to_car(points, *pose), bm.road_at(segments, x=8.0, max_y=25.0, max_angle=0.8, oneway=oneway, index=True)
    monkeypatch.undo()
    np.testing.assert_allclose(got[0], want[0], rtol=1e-12, atol=1e-9)
    assert got[0].shape == want[0].shape
    assert (got[1] is None) == (want[1] is None)
    if got[1] is not None:
      assert got[1][2] == want[1][2]
      np.testing.assert_allclose(got[1][:2], want[1][:2], rtol=1e-12)


def test_a_turn_fades_the_road_being_left_and_a_bend_does_not():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]

  def drive(speed, yaw, leaves, seconds=1.0):
    view.scene.v_ego, view.scene.yaw_rate, view._turn_out = speed, yaw, leaves
    for _ in range(round(seconds / 0.05)):
      now[0] += 0.05
      view._watch_turn(view.scene)
    return view._turning, view._turn_fade
  assert drive(5.0, 0.0, 8.0) == (False, 1.0), 'waiting to turn'
  assert drive(5.0, 0.1, 8.0) == (True, 0.0), 'turning in'
  assert drive(5.0, 0.4, math.inf) == (True, 0.0), 'half way round'
  assert drive(5.0, 0.02, math.inf) == (False, 1.0) and view._turned_at > 0.0
  assert drive(5.0, 0.1, math.inf) == (False, 1.0), 'a bend the lane follows'
  assert drive(30.0, 0.25, math.inf) == (False, 1.0), 'a fast bend'


def test_a_tile_is_shaped_before_anything_is_built_from_it():
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=_Feed(_fix(speed=0.0)), clock=_Clock())
  seen = []
  underlay.shape = lambda tile: seen.append(tile.key) or tile
  underlay.decorate = lambda anchor: len(seen)
  underlay.update()
  assert seen and all(anchor.drawn for anchor in underlay.geometry.values())
