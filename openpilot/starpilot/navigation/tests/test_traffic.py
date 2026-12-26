import numpy as np
import pytest

from openpilot.starpilot.navigation import traffic
from openpilot.starpilot.navigation.owner import ValidationError
from openpilot.starpilot.navigation.route_engine import MapboxRouteEngine, NavigationRoute

DESTINATION = {'longitude': .09, 'latitude': 0.}


def answer(points, congestion=None):
  """A Mapbox route along the equator, about 1112 m per .01."""
  meters = (points[-1][0] - points[0][0]) * 111195.
  leg = {'steps': [{'distance': meters, 'duration': 100., 'maneuver': {'type': 'depart', 'instruction': 'Head east'}},
                   {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive', 'instruction': 'You have arrived'}}]}
  if congestion is not None:
    leg['annotation'] = {'congestion': congestion}
  return {'distance': meters, 'duration': 100., 'geometry': {'coordinates': [list(p) for p in points]}, 'legs': [leg]}


def corners(count=10):
  """Points .01 apart that each turn a little, so the preview keeps them all."""
  return [(i * .01, .001 * (i % 2)) for i in range(count)]


def told(route):
  return [(round(run['end'], 3), run['level']) for run in route.traffic]


def test_a_route_tells_how_it_drives_end_to_end():
  route = NavigationRoute(answer(corners(), ['low', 'low', 'moderate', 'heavy', 'severe', 'unknown', 'low', 'low', 'low']))
  assert told(route) == [(2., 'clear'), (3., 'slow'), (5., 'jam'), (6., 'unknown'), (9., 'clear')]


def test_its_places_are_among_the_points_that_are_published():
  straight = [(i * .01, 0.) for i in range(10)]
  route = NavigationRoute(answer(straight, ['low'] * 3 + ['heavy'] * 6))
  assert len(route.preview()) == 2, 'a straight road needs two points'
  assert [run['level'] for run in route.traffic] == ['clear', 'jam']
  assert [run['end'] for run in route.traffic] == pytest.approx([1 / 3, 1.])


@pytest.mark.parametrize('congestion', [None, [], ['low'] * 3, 'low', {'low': 1}])
def test_a_route_without_usable_congestion_still_guides(congestion):
  route = NavigationRoute(answer(corners(), congestion))
  assert route.traffic == [] and route.progress((.005, 0.), 5., 90.).instruction['text'] == 'You have arrived'


def test_unreadable_levels_are_unknown_not_clear():
  assert traffic.leg_levels({'annotation': {'congestion': ['low', None, 7, 'closed']}}, 5).tolist() == [1, 0, 0, 0]


def test_a_short_slow_stretch_shows_only_beside_a_jam():
  along = np.array([0., 1000., 1100., 2000., 2100., 2500.])
  def shown(*levels):
    return [run['level'] for run in traffic.runs(np.array(levels, np.int8), along, np.arange(6.))]
  assert shown(traffic.CLEAR, traffic.SLOW, traffic.CLEAR, traffic.CLEAR, traffic.CLEAR) == ['clear'], 'the queue at a light'
  assert shown(traffic.CLEAR, traffic.SLOW, traffic.JAM, traffic.CLEAR, traffic.CLEAR) == ['clear', 'slow', 'jam', 'clear']
  assert shown(traffic.CLEAR, traffic.CLEAR, traffic.SLOW, traffic.CLEAR, traffic.CLEAR) == ['clear', 'slow', 'clear']


def test_what_lies_past_the_most_runs_is_unknown():
  levels = np.tile(np.array([traffic.CLEAR, traffic.JAM], np.int8), 400)
  runs = traffic.runs(levels, np.arange(801.), np.arange(801.))
  assert len(runs) == traffic.MAX_RUNS and runs[-1] == {'end': 800., 'level': 'unknown'}


def test_a_newer_answer_replaces_every_level():
  points = corners()
  route = NavigationRoute(answer(points, ['heavy'] * 9))
  newer = [(.012, .0002), *points[2:]]  # asked on the way, between the second point and the third
  levels = traffic.leg_levels({'annotation': {'congestion': ['low'] * 6 + ['heavy', 'low']}}, len(newer))
  route.traffic = route.renewed_traffic(newer, levels, .078 * 111195.)
  assert told(route) == [(1., 'unknown'), (7., 'clear'), (8., 'jam'), (9., 'clear')], 'a jam that cleared goes'


def test_a_newer_answer_with_more_points_between_still_counts():
  points = corners()
  newer = sorted(points + [(.035, .0005), (.037, .0005)])
  levels = np.full(len(newer) - 1, traffic.CLEAR, np.int8)
  levels[newer.index((.035, .0005))] = traffic.JAM
  got, along = traffic.carried(points, newer, levels)
  assert along.all() and got.tolist() == [1, 1, 1, 3, 1, 1, 1, 1, 1]


def test_an_answer_about_another_way_is_not_used():
  route = NavigationRoute(answer(corners(), ['heavy'] * 9))
  other = [(i * .01, .002 + .001 * (i % 2)) for i in range(10)]
  assert route.renewed_traffic(other, np.full(9, traffic.CLEAR, np.int8), .09 * 111195.) is None
  meets_late = other[:5] + corners()[5:]
  assert route.renewed_traffic(meets_late, np.full(9, traffic.CLEAR, np.int8), .09 * 111195.) is None, 'the road just ahead is what counts'


class Budget:
  def __init__(self):
    self.spent = []

  def spend(self, count=1, *, enforce=True):
    self.spent.append(enforce)


def test_one_request_asks_for_route_and_traffic_and_a_renewal_for_little_else(monkeypatch):
  from openpilot.starpilot.navigation import route_engine
  asked = []
  points = corners()
  rows = [answer(points, ['low'] * 9)]
  monkeypatch.setattr(route_engine, 'response_json', lambda session, url, params: asked.append((url, params)) or {'code': 'Ok', 'routes': rows})
  engine = MapboxRouteEngine(None, Budget())
  route = engine.fetch('pk.test', (0., 0.), DESTINATION, 90.)
  assert told(route) == [(9., 'clear')]
  rows[0] = answer(points, ['severe'] * 9)
  assert engine.traffic('pk.test', (0., 0.), DESTINATION, 90., ('toll',), route, .09 * 111195.) == [{'end': 9., 'level': 'jam'}]
  (first, full), (second, light) = asked
  assert first == second and '/driving-traffic/' in first
  assert full['annotations'] == light['annotations'] == 'congestion' and full['overview'] == light['overview'] == 'full'
  assert full['steps'] == full['alternatives'] == 'true' and 'steps' not in light and 'alternatives' not in light
  assert light['exclude'] == 'toll' and light['bearings'] == full['bearings']
  assert engine.budget.spent == [False, True], 'a renewal stays within the free allowance'
  rows[0] = {'geometry': {}}
  with pytest.raises(ValidationError):
    engine.traffic('pk.test', (0., 0.), DESTINATION, None, (), route, 1000.)
