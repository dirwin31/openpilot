import math
from types import SimpleNamespace

import numpy as np

from openpilot.selfdrive.ui.onroad import birds_eye_lanes as lanes_mod
from openpilot.selfdrive.ui.onroad.birds_eye_lanes import LaneGuide, LaneSplit

GRID = np.arange(0., 100., 5.)


def _scene(left, right, centre=0., stds=(.5, .5)):
  """Our lane 3.7 m wide around centre, the road edges at left and right."""
  line = np.ones_like(GRID)
  return SimpleNamespace(grid=GRID, lanes=[line * (centre + y) for y in (-5.55, -1.85, 1.85, 5.55)], lane_probs=[.9] * 4,
                         edges=[line * left, line * right], edge_stds=stds)


def _nav(active, count, modifier='right'):
  return SimpleNamespace(maneuver_type='off ramp', modifier=modifier, lanes=tuple((i in active, (), '') for i in range(count)))


def _drive(nav, scene, *, speed=30., start=200., seconds=3., bend=1.):
  guide, frames = LaneGuide(), []
  for i in range(round(seconds * 20)):
    t = i / 20
    moved = SimpleNamespace(**vars(scene(t) if callable(scene) else scene))
    moved.edges = list(moved.edges)
    guide.update(10. + t, speed, nav(t) if callable(nav) else nav, start - speed * t, bend, moved, lambda scene, x: 0.)
    frames.append(guide.rows(moved, 95., lambda scene, x: 0.))
  return guide, frames


def _lit(row):
  return [round(y, 1) for y, lane in row[1] if lane[0]]


def test_arrows_sit_in_the_model_lanes_not_in_shares_of_the_paved_width():
  # Six lanes, the right three leave; we are in the fifth and a full-width shoulder lies right of the sixth.
  _, frames = _drive(_nav((3, 4, 5), 6), _scene(-16.7, 8.5))
  assert _lit(frames[-1][-1]) == [-3.7, 0., 3.7]


def test_lanes_that_are_not_on_the_road_yet_are_not_painted():
  _, frames = _drive(_nav((3,), 4), _scene(-5.6, 2.9), speed=14., start=120.)
  assert [round(y, 1) for y, _ in frames[-1][-1][1]] == [-3.7, 0.] and _lit(frames[-1][-1]) == [0.]


def test_arrows_are_painted_on_the_road_until_the_maneuver():
  guide, frames = _drive(_nav((2,), 3), _scene(-9.6, 4.9), speed=25., start=240., seconds=9.)
  shown = [i / 20 for i, rows in enumerate(frames) if any(strength > .5 for _, _, strength in rows)]
  assert shown[-1] - shown[0] > 7., 'not a glimpse'
  for before, after in zip(frames, frames[1:], strict=False):
    moves = [min(abs(x - 25. / 20 - other) for other, _, _ in after) for x, _, _ in before if after and x - 1.25 > -2.]
    assert all(move < 1e-6 for move in moves[:-1]), 'the rows come closer at our speed'
  assert all(x < 240. - 1.25 * i - lanes_mod.ROW_BEFORE for i, rows in enumerate(frames) for x, _, _ in rows)


def test_a_noisy_edge_or_our_own_lane_change_does_not_move_the_arrows():
  noisy = lambda t: _scene(-9.6, 4.9 + (3.7 if 1.5 < t < 1.8 else 0.))  # noqa: E731
  _, frames = _drive(_nav((2,), 3), noisy)
  assert {_lit(rows[-1])[0] for rows in frames if rows} == {0.}
  # The model's own lane becomes the next one over: the same paint is now one lane to the right of us.
  _, frames = _drive(_nav((2,), 3), lambda t: _scene(-9.6, 4.9, centre=0. if t < 1.5 else -3.7))
  assert {_lit(rows[-1])[0] for rows in frames if rows} == {0.}


def test_a_short_gap_keeps_the_arrows_and_the_next_step_ends_them():
  nav, none = _nav((2,), 3), SimpleNamespace(maneuver_type='', modifier='', lanes=())
  _, frames = _drive(lambda t: none if 1. < t < 1.8 else nav, _scene(-9.6, 4.9))
  assert all(frames[21:])
  guide, _ = _drive(nav, _scene(-9.6, 4.9))
  scene = _scene(-9.6, 4.9)
  for i in range(20):
    guide.update(13. + i / 20, 30., none, 4000., None, scene, lambda scene, x: 0.)
  assert guide.rows(scene, 95., lambda scene, x: 0.) == [] and math.isclose(guide.fade, 0.)


def test_an_unsure_edge_at_a_red_light_does_not_move_the_arrows():
  def scene(t):  # stopped beside an opening junction, the left edge wanders off two lanes
    return _scene(-3., 9.) if t < 1. else _scene(-9.5, 9., stds=(2.2, 2.2) if t < 2. else (.5, .5))
  _, frames = _drive(_nav((0,), 4, 'left'), scene, speed=0., start=60., bend=-1.)
  assert {_lit(rows[-1])[0] for rows in frames if rows} == {0.}


def _place(index, count, *, sure=True, lines=True):
  """The road with our lane at index of count lanes: its edges, and the lines of the lanes beside ours."""
  scene = _scene(-1.85 - 3.7 * index - .4, 1.85 + 3.7 * (count - 1 - index) + .4, stds=(.5, .5) if sure else (4., 4.))
  scene.lane_probs = [.9 if lines and index else .05, .9, .9, .9 if lines and index < count - 1 else .05]
  return scene


def _near_split(scene, lanes=(3, 1), *, start=150., speed=25., seconds=4., told=None):
  """LaneSplit after each picture of a drive toward a split start m ahead, told of as mapd does: twice a second."""
  guide, sides, split = LaneSplit(), [], None
  for i in range(round(seconds * 20)):
    t = i / 20
    if i % 10 == 0:
      split = (start - speed * t, *lanes) if told is None else told(t)
    guide.update(10. + t, speed, split, scene(t) if callable(scene) else scene)
    sides.append(guide.side)
  return sides


def test_the_way_our_lane_goes_follows_from_the_lanes_beside_it():
  for index, side in enumerate((-1, -1, -1, 1)):
    assert _near_split(_place(index, 4))[-1] == side, f'lane {index}: the right one of four leaves'
  for index, side in enumerate((-1, 1, 1)):
    assert _near_split(_place(index, 3), (1, 2))[-1] == side
  sides = _near_split(_place(3, 4))
  assert not any(sides[:5]), 'not from one look'


def test_a_lane_that_may_go_either_way_says_nothing():
  assert not any(_near_split(_place(3, 4, sure=False, lines=False))), 'neither edge is sure and no lane is seen beside ours'
  assert _near_split(_place(1, 4, sure=False))[-1] == -1, 'a lane to our right is enough: only the last one leaves'
  assert not any(_near_split(_place(1, 2))), 'the road is narrower than the map has it'
  blind = _place(3, 4)
  blind.lane_probs = [.9, .1, .9, .05]
  assert not any(_near_split(blind)), 'our own lane is not seen'
  assert not any(_near_split(_place(3, 4), start=600.)), 'far off yet'
  assert not any(_near_split(_place(3, 4), told=lambda t: None))


def test_the_answer_holds_through_the_split_and_goes_after_it():
  # mapd loses the road where it parts, then tells of the next split; the model sees another road by then.
  told = lambda t: (100. - 25. * t, 3, 1) if t < 3.5 else None if t < 5. else (900. - 25. * t, 2, 1)  # noqa: E731
  sides = _near_split(lambda t: _place(3, 4) if t < 3.9 else _place(0, 2), told=told, seconds=9.)
  assert sides[60] == 1 and set(sides[60:140]) == {1}, '80 m past it'
  assert not any(sides[150:])


def test_another_lane_is_looked_at_anew():
  sides = _near_split(lambda t: _place(3, 4) if t < 2. else _place(2, 4), seconds=5.)
  assert sides[38] == 1 and sides[-1] == -1
  moved = _place(2, 4)
  moved.lanes, moved.edges = ([line - 3.7 for line in lines] for lines in (moved.lanes, moved.edges))  # the same road, one lane over
  sides = _near_split(lambda t: _place(3, 4) if t < 2. else moved, seconds=2.2)
  assert sides[38] == 1 and sides[-1] == 0


def test_an_exit_lane_that_opens_just_before_the_split_does_not_take_the_lane_beside_it():
  # Three lanes, then a fourth opens on the right: only from there on is the split told (next_split). We stay in the third.
  told = lambda t: (150. - 25. * t, 3, 1) if t >= 3. else None  # noqa: E731
  sides = _near_split(lambda t: _place(2, 3 if t < 3. else 4), told=told, seconds=7.)
  assert not any(sides[:60]) and sides[-1] == -1 and 1 not in sides
