import math

import numpy as np
import pytest

from openpilot.selfdrive.ui.onroad import birds_eye_road as ber
from openpilot.starpilot.navigation.road_tiles import STREET
from openpilot.starpilot.ui import birds_eye_map as bm

HERE = (0.0, 0.0, 0.0)  # the car at a tile's origin, heading north: car x is north and y is east


def _anchor(*lines):
  lines = [(STREET, np.array(line, np.float64)) for line in lines]
  return bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines))


def _followed(placed, which=0, segment=0):
  own = ber.OwnRoad()
  own.follow(placed, which, segment, STREET, 0.0)
  return own


def test_the_road_goes_on_along_the_straightest_line_whichever_way_it_was_drawn():
  anchor = _anchor([(-60.0, 0.0), (0.0, 0.0), (50.0, 0.0)],
                   [(50.0, 0.0), (50.0, 80.0)],                       # a side street
                   [(300.0, 20.0), (120.0, 5.0), (50.0, 0.0)])        # the road itself, drawn the other way
  own = _followed([(anchor, HERE)])
  points = own.road.points
  assert points[0] == pytest.approx((-60.0, 0.0)) and points[-1] == pytest.approx((300.0, 20.0))
  assert (np.diff(points[:, 0]) > 0).all(), 'the way the car goes, each point once'
  assert own.on(anchor, 0) and own.on(anchor, 3) and not own.on(anchor, 2)
  south = _followed([(anchor, (0.0, 0.0, math.pi))])
  assert south.road.points[0, 0] > south.road.points[-1, 0], 'and the other way for a car going back'


def test_the_road_is_followed_into_the_next_tile_where_the_lines_overlap():
  here, there = _anchor([(-60.0, 0.0), (100.0, 0.0)]), _anchor([(-90.0, 0.3), (200.0, 0.3)])
  own = _followed([(here, HERE), (there, (-80.0, 0.0, 0.0))])  # the second tile's line runs from 10 m behind to 280 m ahead
  assert own.road.points[-1] == pytest.approx((280.0, 0.3)) and own.on(there, 0)


def _drawn(own, placed, lane, seconds=2.0, start=0.0, x=60.0, joint=()):
  """The strips of the road from x on, as float64, for seconds of pictures from start on."""
  out = [own.beyond(placed, 0.0, 0.0, start + i * 0.05, x, lane, joint) for i in range(round(seconds / 0.05))]
  return [None if road is None else road[0].astype(np.float64) for road in out]


def _middle(strip):
  return (strip[::2] + strip[1::2]) / 2


def test_the_road_ahead_carries_on_from_the_cars_lane():
  anchor = _anchor([(-50.0, 6.0), (300.0, 6.0)])
  own = _followed([(anchor, HERE)])
  joint = [(60.0, -1.4), (60.0, 2.2)]
  strips = _drawn(own, [(anchor, HERE)], (-1.4, 2.2, 0.05), joint=joint)
  assert strips[0] is None and strips[5][:, 0].max() < strips[10][:, 0].max() < 200.0, 'it grows out from the lane'
  strip = strips[-1]
  assert strip[:2] == pytest.approx(np.array(joint)) and strip[2:, 0].min() > 60.0 and strip[-1, 0] == pytest.approx(220.0, abs=90.0)
  middle = _middle(strip)
  slope = np.diff(middle[:, 1]) / np.diff(middle[:, 0])
  assert 0.02 < slope[0] < 0.05 and abs(slope[-1]) < 0.002, "from the lane's direction into the road's"
  assert np.abs(np.diff(slope)).max() < math.tan(math.radians(2.0)), 'without a corner'
  assert np.hypot(*(strip[1::2] - strip[::2]).T) == pytest.approx(3.6, abs=1e-3), 'as wide as the lane'


def test_the_road_ahead_runs_straight_on_where_the_maps_line_steps_aside():
  # A divided road: its line steps 5 m aside where it splits.
  anchor = _anchor([(-50.0, 0.0), (140.0, 0.0), (155.0, 5.0), (400.0, 5.0)])
  own = _followed([(anchor, HERE)])
  middle = _middle(_drawn(own, [(anchor, HERE)], (-1.8, 1.8, 0.0))[-1])
  assert middle[-1, 0] > 200.0 and np.abs(middle[:, 1]).max() < 0.3
  x = np.arange(5.0, 66.0, 10.0)
  assert own.steps_aside([(anchor, HERE)], x) == pytest.approx(0.0, abs=0.01), 'far off yet'
  near, there = (own.steps_aside([(anchor, (north, 0.0, 0.0))], x) for north in (100.0, 125.0))
  assert 0.5 < near < there < 5.0, 'the map goes over to it on the way there'
  assert own.steps_aside([(anchor, (200.0, 5.0, 0.0))], x) == pytest.approx(0.0, abs=0.01), 'and is there by then'


def test_the_road_ahead_ends_before_a_corner():
  anchor = _anchor([(-50.0, 0.0), (140.0, 0.0), (200.0, 60.0), (300.0, 160.0)])
  own = _followed([(anchor, HERE)])
  middle = _middle(_drawn(own, [(anchor, HERE)], (-1.8, 1.8, 0.0))[-1])
  assert 110.0 < middle[-1, 0] < 145.0 and np.abs(middle[:, 1]).max() < 0.5
  curve = np.array([(300.0 * math.sin(a), 300.0 * (1.0 - math.cos(a))) for a in np.linspace(-0.2, 0.9, 40)])
  anchor = _anchor(curve)
  own = _followed([(anchor, HERE)], segment=8)
  slope = math.tan(math.asin(60.0 / 300.0))
  y = 300.0 * (1.0 - math.cos(math.asin(60.0 / 300.0)))
  assert _middle(_drawn(own, [(anchor, HERE)], (y - 1.8, y + 1.8, slope))[-1])[-1, 0] > 180.0, 'a bend is not one'


def test_the_road_ahead_goes_while_the_lane_runs_another_way():
  anchor = _anchor([(-50.0, 0.0), (300.0, 0.0)])
  own = _followed([(anchor, HERE)])
  assert _drawn(own, [(anchor, HERE)], (-1.8, 1.8, 0.0))[-1] is not None
  leaving = _drawn(own, [(anchor, HERE)], (-1.8, 1.8, 0.4), start=2.0)
  assert leaving[0] is not None and leaving[-1] is None
  assert _drawn(own, [(anchor, HERE)], (-1.8, 1.8, 0.0), start=4.0)[-1] is not None


def test_another_road_starts_anew_from_the_lane():
  anchor = _anchor([(-50.0, 0.0), (300.0, 0.0)], [(-50.0, 8.0), (60.0, 8.0), (300.0, 28.0)])
  placed, lane = [(anchor, HERE)], (-1.8, 1.8, 0.0)
  own = _followed(placed)
  far = _drawn(own, placed, lane, seconds=4.0)[-1][-1, 0]
  own.follow(placed, 0, 0, STREET, 4.0, same=True)
  assert _drawn(own, placed, lane, start=4.0)[0][-1, 0] == pytest.approx(far), 'more of the same road just goes on'
  own.follow(placed, 0, 1, STREET, 6.0)
  strips = _drawn(own, placed, lane, start=6.0)
  assert strips[0][:, 0].max() < 70.0 and strips[-1][:, 0].max() > 150.0


def test_the_road_ahead_meets_a_lane_that_moves_at_once_and_its_far_part_eases_after():
  anchor = _anchor([(-60.0, 0.0), (300.0, 0.0)])  # with a point right where the lane ends
  own = _followed([(anchor, HERE)])
  still = _middle(_drawn(own, [(anchor, HERE)], (-1.8, 1.8, 0.0), seconds=4.0)[-1])
  assert np.abs(still[:, 1]).max() < 0.01
  moved = [_middle(strip) for strip in _drawn(own, [(anchor, HERE)], (-0.8, 2.8, 0.0), seconds=4.0, start=4.0)]
  near = moved[0][0]
  assert near[0] < 75.0 and near[1] > 0.85, 'no step where it carries on from the lane'
  assert np.abs(np.diff(moved[0][:, 1])).max() < 0.4, 'nor a corner behind it'
  far = np.array([middle[-1, 1] for middle in moved])
  assert far[0] < 0.2 and (np.diff(far) > -1e-6).all() and far[-1] == pytest.approx(1.0, abs=0.02)


def test_the_roads_corners_are_rounded_off():
  corner = np.array([(0.0, 0.0), (100.0, 0.0), (200.0, 50.0)])
  points = ber._smoothed(corner)
  way = np.degrees(np.arctan2(*np.diff(points, axis=0).T[::-1]))
  assert np.diff(way).max() < 0.7 * math.degrees(math.atan(0.5)) and way[0] == 0.0
  assert points[0].tolist() == [0.0, 0.0] and points[-1] == pytest.approx((200.0, 50.0))


def test_the_road_moves_with_the_map_and_goes_when_its_tile_does():
  anchor = _anchor([(-50.0, 0.0), (300.0, 0.0)])
  own = _followed([(anchor, HERE)])
  strip = _drawn(own, [(anchor, (0.0, 0.0, 0.3))], None, x=10.0)[-1]
  left, right = strip[::2], strip[1::2]
  middle = (left + right) / 2
  assert math.atan2(-middle[-1, 1], middle[-1, 0]) == pytest.approx(0.3)
  assert np.hypot(*(right - left).T) == pytest.approx(bm.WIDTHS[STREET], abs=1e-3)
  assert own.beyond([], 0.0, 0.0, 2.0, 10.0) is None and own.road is None


def test_the_lanes_direction_is_compared_with_the_road_only_where_both_have_one_shape():
  anchor = _anchor([(-50.0, 0.0), (300.0, 0.0)])
  own, x = _followed([(anchor, HERE)]), np.arange(5.0, 51.0, 5.0)
  assert own.turned_off([(anchor, HERE)], 0.0, x, 1.0 + 0.05 * x) == pytest.approx(math.atan(0.05))
  assert own.turned_off([(anchor, (0.0, 0.0, 0.1))], 0.1, x, 1.0 + 0.05 * x) == pytest.approx(math.atan(0.05)), 'as the map is turned'
  assert own.turned_off([(anchor, HERE)], 0.0, x, 0.01 * x ** 2) is None, 'an exit'
  assert own.turned_off([(anchor, (280.0, 0.0, 0.0))], 0.0, x, 0.0 * x) is None, 'the road ends first'
  assert own.turned_off([], 0.0, x, 0.0 * x) is None


def test_it_is_followed_again_only_for_another_road_or_near_its_end():
  anchor = _anchor([(-50.0, 0.0), (400.0, 0.0)])
  own = ber.OwnRoad()
  assert own.wants([(anchor, HERE)], False, 0.0), 'nothing followed yet'
  own.follow([(anchor, HERE)], 0, 0, STREET, 0.0)
  assert not own.wants([(anchor, HERE)], True, 5.0)
  assert own.wants([(anchor, (300.0, 0.0, 0.0))], True, 10.0), '100 m of it left'
  assert own.wants([(anchor, HERE)], False, 10.1), 'another road'


def test_which_side_another_road_runs_on():
  anchor = _anchor([(-50.0, 0.0), (300.0, 0.0)], [(20.0, 0.0), (120.0, 20.0)], [(20.0, 0.0), (300.0, -56.0)])
  placed = [(anchor, HERE)]
  own = _followed(placed)
  right, left = (own.trace(placed, 0, segment, STREET) for segment in (1, 2))
  assert own.beside(placed, right, 0.0, 70.0) == pytest.approx(10.0, abs=1.0)
  assert own.beside(placed, left, 0.0, 70.0) == pytest.approx(-10.0, abs=1.0)
  assert own.beside(placed, right, 0.0, 200.0) == 0.0, 'it ended before'
