import subprocess
import threading
import weakref

import numpy as np
import pytest

from openpilot.selfdrive.ui.onroad import birds_eye_worker as bew

WIDTHS = {0: 11.0, 2: 6.5}


def _bend():
  return np.array([(x, 0.002 * max(x, 0.0) ** 2) for x in np.arange(-150.0, 150.0, 5.0)])


def test_helper_survives_idle_gap_and_exits_when_parent_pipe_closes():
  helper = bew.GeometryHelper()
  try:
    helper.call('map_cells', (), WIDTHS)
    process = helper._process
    # Cached geometry can leave the helper idle between requests.
    with pytest.raises(subprocess.TimeoutExpired):
      process.wait(timeout=31)
    helper.call('map_cells', (), WIDTHS)
    assert helper._process is process
    process.stdin.close()
    assert process.wait(timeout=5) == 0
  finally:
    helper.close()


def test_helper_process_builds_the_same_cells_and_restarts_after_exiting():
  lines = ((2, _bend()), (0, np.array([(-50.0, 4.0), (60.0, 4.0)])))
  local = bew.map_cells_data(lines, WIDTHS)
  helper = bew.GeometryHelper()
  try:
    remote = helper.call('map_cells', lines, WIDTHS)
    np.testing.assert_allclose(remote[0], local[0])
    np.testing.assert_allclose(remote[1], local[1])
    assert [(c, [i for i, _ in layer]) for c, layer in remote[2]] == [(c, [i for i, _ in layer]) for c, layer in local[2]]
    for (_, a), (_, b) in zip(remote[2], local[2], strict=True):
      for (_, x), (_, y) in zip(a, b, strict=True):
        np.testing.assert_array_equal(x, y)
    helper._process.kill()
    helper._process.wait()
    again = helper.call('map_cells', lines, WIDTHS)
    np.testing.assert_allclose(again[0], local[0])
  finally:
    helper.close()


def test_renderer_cells_from_the_helper_match_the_local_build():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.starpilot.ui import birds_eye_map as bm
  line = _bend()
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((bm.STREET, line),), bm.segments_of([(bm.STREET, line)]))
  local, remote = ber._map_cells(anchor), ber._map_cells_off_thread(anchor)
  assert [(n, key) for _, n, key in local.calls] == [(n, key) for _, n, key in remote.calls]
  np.testing.assert_array_equal(local.cell_of, remote.cell_of)


def test_route_is_smoothed_without_moving_its_ends_or_a_straight_line():
  rng = np.random.default_rng(0)
  x = np.arange(0.0, 300.0, 5.0)
  straight = np.column_stack((x, np.zeros_like(x)))
  (points, dash), = bew.route_pieces([straight], (), 2.0)
  np.testing.assert_allclose(points[:, 1], 0.0, atol=1e-9)
  assert dash.any() and not dash.all()
  noisy = straight + rng.uniform(-0.55, 0.55, straight.shape) * [0.0, 1.0]  # route points quantized to about a meter
  (points, _), = bew.route_pieces([noisy], (), 2.0)
  np.testing.assert_allclose(points[[0, -1]], noisy[[0, -1]], atol=1e-9)
  wiggle = np.abs(np.diff(points[:, 1], 2))[5:-5].max()
  assert wiggle < 0.2 * np.abs(np.diff(bew.resample(noisy, 2.0)[:, 1], 2)).max()


def test_route_keeps_its_shift_through_a_junction_and_eases_it_onto_the_road():
  route = np.column_stack((np.arange(0.0, 200.0, 2.0), np.zeros(100)))
  before = np.array([[[0.0, 3.0], [90.0, 3.0]]])
  after = np.array([[[110.0, 3.0], [200.0, 3.0]]])  # no road heading the route's way in the junction between
  matched, = bew.match_route([route], [before, after], 2.0)
  np.testing.assert_allclose(matched[:, 1], 3.0, atol=1e-6)
  shifted = np.array([[[0.0, 1.0], [100.0, 1.0]], [[100.0, 4.0], [200.0, 4.0]]])
  matched, = bew.match_route([route], [shifted], 2.0)
  assert np.abs(np.diff(matched[:, 1])).max() < 0.5, 'no jog where the nearest road changes'


def test_route_beside_the_car_heading_its_way_is_locked_onto_the_car_and_eased_back_ahead():
  x = np.arange(-20.0, 300.0, 2.0)
  beside = np.column_stack((x, np.full_like(x, 5.0)))   # the route on the road's centre line, the car a lane over
  assert bew.route_offset_at_car([beside]) == 5.0
  shifted = bew.shift_near_car(beside, 5.0)
  np.testing.assert_allclose(shifted[x <= bew.ROUTE_LOCK_HOLD, 1], 0.0, atol=1e-9)
  np.testing.assert_allclose(shifted[x >= bew.ROUTE_LOCK_FADE, 1], 5.0)
  assert np.all(np.diff(shifted[:, 1]) >= -1e-9), 'eases back without overshoot'
  across = np.column_stack((np.full(20, 10.0), np.linspace(-40.0, 40.0, 20)))
  assert bew.route_offset_at_car([across]) is None, 'a route crossing in front is not the car\'s road'
  assert bew.route_offset_at_car([beside + [0.0, 10.0]]) is None, 'too far to be the car\'s lane'
  hairpin = [beside + [0.0, -10.0], beside + [0.0, 1.0]]  # two stretches of route heading the car's way, 11 m apart
  assert bew.route_offset_at_car(hairpin) is None, 'route on both sides: no single lane'


def test_route_snaps_onto_a_road_up_to_twenty_metres_away_but_not_between_two():
  route = np.column_stack((np.arange(0.0, 100.0, 2.0), np.zeros(50)))
  road = np.array([[[0.0, 14.0], [100.0, 14.0]]])
  matched, = bew.match_route([route], [road], 2.0)
  np.testing.assert_allclose(matched[:, 1], 14.0, atol=1e-6)
  other = np.array([[[0.0, -15.0], [100.0, -15.0]]])
  tied, = bew.match_route([route], [road, other], 2.0)
  np.testing.assert_allclose(tied, route)


def test_closing_active_route_job_drops_queued_work_and_releases_inputs():
  job = bew.LatestJob('test-route-close')
  entered, finish, queued = threading.Event(), threading.Event(), threading.Event()
  points = _bend()
  ref = weakref.ref(points)

  def snap(data=points):
    entered.set()
    finish.wait(2)
    return data

  job.submit(1, snap)
  del snap, points
  try:
    assert entered.wait(2)
    job.submit(2, queued.set)
    job.close()
  finally:
    finish.set()
    job.close()
  assert not job._thread.is_alive()
  assert not queued.is_set()
  assert job.take(1) is None and ref() is None


def test_superseded_route_result_is_discarded():
  job = bew.LatestJob('test-route-replace')
  started, finish, replacement = threading.Event(), threading.Event(), threading.Event()

  def first():
    started.set()
    finish.wait(2)
    return 'old'

  try:
    job.submit(1, first)
    assert started.wait(2)
    job.submit(2, replacement.set)
    finish.set()
    assert replacement.wait(2)
    assert job.take(1) is None
  finally:
    finish.set()
    job.close()


def test_parallel_lane_split_keeps_a_straight_route_straight():
  line = np.column_stack((np.arange(0., 200., 2.), np.zeros(100)))
  roads = np.array([[[0., 3.], [60., 3.]], [[60., -3.], [110., -3.]], [[110., 3.], [200., 3.]]])
  matched, = bew.match_route([line], [roads], 2.)
  np.testing.assert_allclose(matched[:, 1], 3., atol=1e-6)


def test_turn_pin_follows_route_length_around_a_corner():
  line = np.array([[-5., 0.], [20., 0.], [20., -40.]])
  np.testing.assert_allclose(bew.maneuver_point([line], 30.), [20., -10.])
  np.testing.assert_allclose(bew.maneuver_point([line - [5., 0.]], 25.), [15., -10.])
  assert bew.maneuver_point([line], 100.) is None


def test_software_map_tiles_pick_the_same_triangles_as_drawing_each_strip():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  rng = np.random.default_rng(3)
  lines = tuple((int(rng.integers(0, 3)), rng.uniform(-400, 400, 2) + np.cumsum(rng.normal(0, 25, (int(rng.integers(2, 9)), 2)), axis=0))
                for _ in range(40))
  cells = ber._cells_from_data(bew.map_cells_data(lines, WIDTHS))
  matrix = np.array([[0.1, 2.0, 0.0, 640], [1.5, -0.2, 0.0, 300], [0, 0, 1, 0], [0.01, 0.002, 0, 1.0]])
  colors = {key: ber._ccolor((7 * key % 255, 50, 90, 255)) for key in {call[2] for call in cells.calls}}
  tile = ber._cells_triangles(cells)
  for shown in (rng.random(len(cells.centres)) < 0.5, np.ones(len(cells.centres), bool)):
    rows = np.cumsum([0] + [len(array) for array in cells.keep])
    start = {array.ctypes.data: int(row) for array, row in zip(cells.keep, rows[:-1], strict=True)}
    pixels = ber._ground_screen(matrix, np.concatenate(cells.keep))
    expected = ber._CpuFill()
    for pointer, count, key in map(cells.calls.__getitem__, np.flatnonzero(shown[cells.cell_of]).tolist()):
      if count >= 3:
        expected.add(pixels[start[pointer]:start[pointer] + count], True, colors[key])
    vertices, index, keys = ber._tile_pick(tile, shown)
    palette = np.array([ber._packed_color(colors[key]) for key in tile.keys], np.uint32)
    np.testing.assert_array_equal(ber._ground_screen(matrix, vertices)[index], np.concatenate(expected.points))
    np.testing.assert_array_equal(palette[keys], np.concatenate(expected.colors))
    assert ber._tile_pick(tile, shown)[1] is index  # kept while the same cells are in view


def test_tile_triangles_skip_short_strips_and_number_layers_by_first_use():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  sizes = [4, 2, 3, 0, 5]
  calls = [(0, n, key) for n, key in zip(sizes, [7, 3, 3, 9, 7], strict=True)]
  cell_of = np.array([5, 6, 7, 8, 9], np.int32)
  cells = ber.MapCells(np.zeros((10, 2)), np.ones(10), [], np.zeros((sum(sizes), 2), np.float32), [], cell_of, calls, [])
  tile = ber._cells_triangles(cells)
  np.testing.assert_array_equal(tile.index.reshape(-1, 3), [[0, 1, 2], [1, 2, 3], [6, 7, 8], [9, 10, 11], [10, 11, 12], [11, 12, 13]])
  assert tile.keys == (7, 3)
  np.testing.assert_array_equal(tile.key, [0] * 6 + [1] * 3 + [0] * 9)
  np.testing.assert_array_equal(tile.cell, [5] * 6 + [7] * 3 + [9] * 9)
  np.testing.assert_array_equal(tile.row_cell, np.repeat(cell_of, sizes))
  assert (tile.index.dtype, tile.cell.dtype, tile.key.dtype) == (np.intp, np.int32, np.int16)


def test_map_cells_leave_the_collector_nothing_to_scan_and_free_with_their_tile():
  import gc
  import pickle
  import weakref
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  rng = np.random.default_rng(5)
  lines = tuple((int(rng.integers(0, 3)), rng.uniform(-400, 400, 2) + np.cumsum(rng.normal(0, 25, (6, 2)), axis=0)) for _ in range(30))
  data = pickle.loads(pickle.dumps(bew.map_cells_data(lines, WIDTHS), protocol=pickle.HIGHEST_PROTOCOL))  # as the helper sends it
  cells = ber._cells_from_data(data)
  del data
  gc.collect()
  assert not any(gc.is_tracked(arr) or isinstance(arr.base, memoryview) for arr in cells.keep)
  assert not any(gc.is_tracked(call) for call in cells.calls)
  for arr, (ptr, n, _) in zip(cells.keep, cells.calls, strict=True):
    assert arr.ctypes.data == ptr and len(arr) == n
  tile = ber._cells_triangles(cells)
  assert ber._cells_triangles(cells) is tile and tile.flat is cells.vertices
  gone = weakref.ref(tile.flat)
  del cells, tile
  assert gone() is None, 'a dropped tile frees its triangles without waiting for a full collection'


def test_bridges_draw_over_the_ground_roads_and_tunnels_under_them():
  line = np.array([[0.0, 0.0], [0.0, 80.0]])
  lines = ((2, line, 0, 0), (0, line + 5.0, bew.BRIDGE, 1), (2, line + 10.0, bew.TUNNEL, 0), (4, line + 15.0, bew.BRIDGE, 2))
  _, _, layers = bew.map_cells_data(lines, {0: 11.0, 2: 6.5, 4: 4.0})
  keys = [key for key, _ in layers]
  assert keys == [bew.MAP_TUNNEL_KEY + 2, 2, bew.MAP_DECK_KEY + bew.MAP_EDGE_KEY, bew.MAP_DECK_KEY,
                  2 * bew.MAP_DECK_KEY + bew.MAP_EDGE_KEY + 4, 2 * bew.MAP_DECK_KEY + 4]
  assert keys == sorted(keys, key=bew.key_order)
  assert bew.map_cells_data(((2, line),), {2: 6.5})[2][0][0] == 2, 'ground roads only need an asphalt fill'


def test_the_route_snaps_onto_a_one_way_road_only_in_its_direction():
  route = [np.array([[float(x), 0.0] for x in range(0, 200, 2)])]
  ours = np.array([[[0.0, 6.0], [200.0, 6.0]]])     # our carriageway, 6 m right
  other = np.array([[[200.0, -2.0], [0.0, -2.0]]])  # the opposite one, 2 m left: nearer
  blind = bew.match_route(route, (ours, other), 2.0)
  assert blind[0][50, 1] == pytest.approx(-2.0, abs=0.2), 'direction-blind, the nearer carriageway wins'
  snapped = bew.match_route(route, (ours, other), 2.0, (np.array([True]), np.array([True])))
  assert snapped[0][50, 1] == pytest.approx(6.0, abs=0.2)


def test_a_ribbon_keeps_its_width_through_a_bend():
  bend = np.array([(0.0, 0.0), (40.0, 0.0), (60.0, 34.64)])  # 60 degrees, with legs of the same length
  left, right = bew.ribbon(bend, 3.0)
  assert np.hypot(*(left - right).T) == pytest.approx([6.0, 6.0 / np.cos(np.radians(30)), 6.0], rel=1e-3)
  repeated = np.array([(0.0, 0.0), (10.0, 0.0), (10.0, 0.0), (20.0, 0.0)])
  assert np.isfinite(np.stack(bew.ribbon(repeated, 3.0))).all()


def test_corners_are_rounded_close_to_the_road_without_moving_its_ends():
  corner = np.array([(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)])
  straight = np.array([(0.0, 80.0), (30.0, 80.0), (60.0, 80.5)])
  points, offsets = bew.round_corners(np.concatenate((corner, straight)), np.array([0, 3, 6], np.int32), 6.5)
  assert len(offsets) == 3 and offsets[-1] == len(points)
  turned, plain = points[offsets[0]:offsets[1]], points[offsets[1]:]
  np.testing.assert_allclose(plain, straight)
  np.testing.assert_allclose(turned[[0, -1]], corner[[0, -1]])
  step = np.diff(turned, axis=0)
  bends = np.abs(np.diff(np.unwrap(np.arctan2(step[:, 1], step[:, 0]))))
  assert bends.max() < np.radians(35), 'no spike left'
  assert np.hypot(*(turned - corner[1]).T).min() <= bew.ROUND_OFF_SHARE * 6.5 + 1e-6, 'side streets still meet the road'


def test_only_ends_nothing_covers_get_a_round_tip():
  through = np.array([(1000, 1000), (1500, 1000), (2000, 1000)])
  side = np.array([(1500, 1000), (1500, 1400)])      # starts on the road above, ends in the open
  onward = np.array([(2000, 1000), (2500, 1000)])    # runs straight on from it
  lines = {2: (np.concatenate((through, side, onward)).astype(np.float32), np.array([0, 3, 5, 7], np.int32))}
  # The through road starts, and the onward one ends, where the data does: they go on in the next tile.
  assert bew.open_ends(lines, WIDTHS)[2].tolist() == [0, 0, 0]
  lines[0] = np.array([(0, 0), (4096, 4096)], np.float32), np.array([0, 2], np.int32)
  assert bew.open_ends(lines, WIDTHS)[2].tolist() == [bew.OPEN_START, bew.OPEN_END, bew.OPEN_END]


def test_rounded_roads_keep_every_line_and_its_flags():
  lines = {2: (np.array([(100, 100), (900, 100), (900, 900), (2000, 2000), (2600, 2000)], np.float32), np.array([0, 3, 5], np.int32))}
  rounded, flags = bew.round_roads(lines, {2: np.array([4, bew.BRIDGE], np.uint8)}, WIDTHS, 0.5)
  points, offsets = rounded[2]
  assert len(offsets) == 3 and offsets[-1] == len(points) > 5 and points.dtype == np.float32
  assert (flags[2] & 63).tolist() == [4, bew.BRIDGE]
