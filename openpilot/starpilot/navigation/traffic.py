"""How a route drives: Mapbox's congestion between its points, as runs of one level."""
from __future__ import annotations

import numpy as np

UNKNOWN, CLEAR, SLOW, JAM = range(4)
NAMES = ('unknown', 'clear', 'slow', 'jam')  # starpilotNavigation's Traffic.Level
CONGESTION = {'low': CLEAR, 'moderate': SLOW, 'heavy': JAM, 'severe': JAM}
SLOW_MIN_M = 150.     # slow for less than this with no jam beside it is the queue at a light, not a slowdown
MAX_RUNS = 256        # what lies past this many is unknown
SAME_AHEAD_M = 3000.  # a newer answer must run along this much of the route ahead ...
SAME_SHARE = .5       # ... for at least this share, or it is about another way
SAME_POINTS = 8       # points a newer answer may have between two of the route's


def leg_levels(leg, count: int) -> np.ndarray | None:
  """(count - 1,) the level between each two of a leg's points, None when Mapbox didn't say."""
  annotation = leg.get('annotation') if isinstance(leg, dict) else None
  found = annotation.get('congestion') if isinstance(annotation, dict) else None
  if not isinstance(found, list) or len(found) < count - 1:
    return None
  return np.array([CONGESTION.get(value, UNKNOWN) if isinstance(value, str) else UNKNOWN for value in found[:count - 1]], np.int8)


def runs(levels: np.ndarray, along: np.ndarray, places: np.ndarray) -> list[dict]:
  """The route end to end as {'end', 'level'}. along: meters to each of its points; places: where each is among those published."""
  ends = np.append(np.flatnonzero(np.diff(levels)) + 1, len(levels))
  starts = np.append(0, ends[:-1])
  level = levels[starts]
  jam = np.concatenate(([False], level == JAM, [False]))
  brief = (level == SLOW) & (along[ends] - along[starts] < SLOW_MIN_M) & ~jam[:-2] & ~jam[2:]
  level = np.where(brief, CLEAR, level)
  last = np.append(level[1:] != level[:-1], True)
  ends, level = ends[last], level[last]
  if len(ends) > MAX_RUNS:
    ends, level = np.append(ends[:MAX_RUNS - 1], ends[-1]), np.append(level[:MAX_RUNS - 1], UNKNOWN)
  return [{'end': float(places[end]), 'level': NAMES[value]} for end, value in zip(ends, level, strict=True)]


def carried(points, newer, levels: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
  """(the level between each two of a route's points by a newer answer, whether that runs along there)."""
  number: dict = {}
  for i, place in enumerate(newer):
    number.setdefault(place, i)
  here = [number.get(place) for place in points]
  out, along = np.zeros(len(points) - 1, np.int8), np.zeros(len(points) - 1, bool)
  first = next((k for k, i in enumerate(here) if i is not None), 0)
  if first and 0 < here[first] <= SAME_POINTS:  # the car is between two of the route's points, where the newer answer starts
    out[first - 1], along[first - 1] = max(levels[:here[first]]), True
  for k, (a, b) in enumerate(zip(here, here[1:], strict=False)):
    if a is not None and b is not None and 0 < b - a <= SAME_POINTS:
      out[k], along[k] = max(levels[a:b]), True
  return out, along
