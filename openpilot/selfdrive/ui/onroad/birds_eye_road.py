"""The map road the car is on, as the one lane the car is in.

The map knows where a road runs, not its lanes. Here the road under the car is followed from map line to map line, and
carries on from the car's own lane where the model's lane lines end, in the lane's place and direction there. Where a map
line steps aside (a divided road's does where it splits) it runs straight on, as the lanes do. It ends where the map
can't be the lane: before a corner, and at the lane's end while the two don't run the same way.
"""

from dataclasses import dataclass
import math

import numpy as np

from openpilot.selfdrive.ui.onroad import birds_eye_worker as bew
from openpilot.starpilot.ui.birds_eye_map import WIDTHS

AHEAD_M, BEHIND_M = 220.0, 90.0     # of road followed from the car
AHEAD_MIN_M = 150.0                 # with less than this left it is followed again ...
FOLLOW_EVERY_S = 1.0                # ... at most this often
JOIN_M = 1.5                        # lines whose ends are this close meet
JOIN_COS = math.cos(math.radians(40.0))    # the road goes on along a line at most this far off its direction
MEET_COS = math.cos(math.radians(25.0))    # or, across a tile's border, along one already running this way
ROW_M, SMOOTH_M = 10.0, 8.0         # it is a row of points this far apart, each the mean of the road this far around it
SHARP_COS = math.cos(math.radians(6.0))  # a row where it turns more than this: a corner, not a bend
ASIDE_ROWS, ASIDE_MIN = 4, math.radians(2.0)  # it steps aside where it runs this far off its direction this many rows before and after
SAME_AT_M = 60.0                    # ahead of the car: more of the same road is put where the road was there
BEND_M = 30.0                       # it goes over from the lane's place and direction to its own within a few times this far
BEND_MAX, BEND_OK = 0.1, 0.06       # those directions differ too much (as a slope) to draw it on, and little enough to again
EASE_S, EASE_BEND_S = 0.5, 0.4      # how quickly its far part follows the lane's place, and its near part its direction
GROW, SHRINK = 100.0, 300.0         # m/s: how quickly its far end goes out, and comes back
SHOWN_M = 25.0                      # it is drawn in full once it goes on for this far
SAME_END_M = 1.5                    # another road whose line is this close at the far end takes over without starting anew
SAME_SHAPE_M = 0.7                  # rms: a road and a lane that differ by more than this do not run together
MISFIT_MAX = 6.0                    # m: a road running further than this from the lane, or gone by there, is simply not it
ORIGIN_LINES, ORIGIN_COS = 4, math.cos(math.radians(60.0))  # lines before a road's start that are looked at, turning this much at most
TURN_OFF_COS = math.cos(math.radians(35.0))  # another road runs the lane's way there, to within this


@dataclass(eq=False)
class Road:
  anchor: object        # the tile whose frame the points are in
  points: np.ndarray    # (N, 2) along the road, the way the car goes
  line: np.ndarray      # (M, 2) the same as the map has it, corners and all
  across: np.ndarray    # (N, 2) one meter to the right of each point
  lines: dict           # (id of a tile's Anchor, its line) -> that Anchor, of each map line it runs along
  sharp: np.ndarray     # (N,) whether it has a corner at each point
  aside: np.ndarray     # (N,) m the map's own line lies to its right there (_straightened)
  half: float           # m, half its width
  shift: float | None = None  # m the lane lies to its right where the lane ends; None until it has met the lane
  bend: float = 0.0     # and how much further with each meter on


def line_starts(anchor) -> np.ndarray:
  """(L + 1,) the first segment of each of a tile's lines."""
  held = getattr(anchor, 'line_start', None)
  if held is None:
    held = anchor.line_start = np.cumsum([0] + [len(line) - 1 for _, line in anchor.lines])
  return held


def _line_of(anchor, segment: int) -> int:
  return int(np.searchsorted(line_starts(anchor), segment, side='right')) - 1


def _ends(anchor, starts) -> tuple[np.ndarray, np.ndarray]:
  """((2L, 2) every line's first then last points, (2L, 2) unit directions leaving them along the line)."""
  first, last = anchor.segments[starts[:-1]], anchor.segments[starts[1:] - 1]
  at = np.concatenate((first[:, 0], last[:, 1]))
  out = np.concatenate((first[:, 1] - first[:, 0], last[:, 0] - last[:, 1]))
  return at, out / np.maximum(np.hypot(out[:, 0], out[:, 1]), 1e-6)[:, None]


def _smoothed(points) -> np.ndarray:
  """A line as evenly spaced points with its corners rounded off, its ends where they were."""
  step = np.diff(points, axis=0)
  s = np.concatenate(([0.0], np.cumsum(np.hypot(step[:, 0], step[:, 1]))))
  at = np.linspace(0.0, s[-1], max(round(s[-1] / ROW_M), 1) + 1)
  around = np.minimum(np.minimum(at, s[-1] - at), SMOOTH_M)
  before, here, after = (np.stack([np.interp(q, s, points[:, k]) for k in (0, 1)], axis=1) for q in (at - around, at, at + around))
  return (before + 2 * here + after) / 4


def _corners(points) -> np.ndarray:
  """(N,) whether a row of points has a corner at each of them."""
  way = np.diff(points, axis=0)
  way /= np.maximum(np.hypot(way[:, 0], way[:, 1]), 1e-6)[:, None]
  out = np.zeros(len(points), bool)
  out[1:-1] = (way[1:] * way[:-1]).sum(axis=1) < SHARP_COS
  return out


def _straightened(points) -> np.ndarray:
  """A row of evenly spaced points without the places where it steps aside: runs another way than both before and after, by
  more than those two differ. A map's line does where one road becomes two, though the lanes run straight on. What comes
  after moves over with them."""
  step = np.diff(points, axis=0)
  way, at = np.unwrap(np.arctan2(step[:, 1], step[:, 0])), np.arange(len(step))
  before, after = way[np.maximum(at - ASIDE_ROWS, 0)], way[np.minimum(at + ASIDE_ROWS, len(way) - 1)]
  aside = np.abs(way - (before + after) / 2) > np.maximum(np.abs(after - before), ASIDE_MIN)
  aside = np.convolve(aside, np.ones(3), 'same') > 0  # with the rows it is rounded off into
  if not aside.any() or aside.all():
    return points
  way = np.where(aside, np.interp(at, at[~aside], way[~aside]), way)
  step = np.hypot(step[:, 0], step[:, 1])[:, None] * np.column_stack((np.cos(way), np.sin(way)))
  return np.concatenate((points[:1], points[0] + np.cumsum(step, axis=0)))


class OwnRoad:
  def __init__(self):
    self.clear()

  def clear(self) -> None:
    self.road: Road | None = None
    self._line_ends: dict = {}
    self._followed_at = -math.inf
    self._clock: float | None = None
    self._origin: tuple = (None, {})         # (the road followed, its _origins)
    self._held: dict = {}                    # id of a tile's Anchor -> (road, segments, mask) (holds)
    self._fits = True                        # whether the road ran the lane's way, and so was drawn on from it
    self._drawn: Road | None = None          # the road the last picture had,
    self._tip: tuple[float, float] | None = None  # and where it ended, in the car frame

  # ---- which road ---------------------------------------------------------------------------------

  def on(self, anchor, segment: int) -> bool:
    """Whether a tile's segment is part of the road followed."""
    return self.road is not None and self.runs(self.road, anchor, segment)

  line_of = staticmethod(_line_of)

  def at(self, placed, x: float, y: float) -> float | None:
    """Where the followed road crosses x ahead of the car nearest to y, on the map as GPS has it."""
    pose = self._pose(placed, self.road)
    if pose is None:
      return None
    px, py, _, _ = self._on_screen(self.road, pose, 0.0, 0.0)
    hit = self._crossed(px, py, x, y)
    return None if hit is None else hit[1]

  def steps_aside(self, placed, x: np.ndarray) -> float:
    """How far to its right the map's line of the followed road lies over x (m ahead) on average, more than at the first."""
    pose = self._pose(placed, self.road)
    if pose is None or not self.road.aside.any():
      return 0.0
    px, _, _, _ = self._on_screen(self.road, pose, 0.0, 0.0)
    near = int(np.argmin(np.hypot(*(self.road.points - pose[:2]).T)))
    way = np.maximum.accumulate(px[near:])
    aside = np.interp(x, way, self.road.aside[near:])
    return float(aside.sum() / len(aside) - aside[0])

  @staticmethod
  def runs(road, anchor, segment: int) -> bool:
    """Whether a road runs along a tile's segment."""
    return road.lines.get((id(anchor), _line_of(anchor, segment))) is anchor

  def holds(self, anchor, segments) -> np.ndarray:
    """Which of a tile's segments (their numbers) are part of the road followed; worked out once for each such array."""
    held = self._held.get(id(anchor))
    if held is None or held[0] is not self.road or held[1] is not segments:
      lines = [line for (_, line), tile in self.road.lines.items() if tile is anchor] if self.road is not None else []
      mask = np.isin(np.searchsorted(line_starts(anchor), segments, side='right') - 1, lines)
      if len(self._held) > 16:
        self._held = {}
      held = self._held[id(anchor)] = self.road, segments, mask
    return held[2]

  def wants(self, placed, same: bool, now: float) -> bool:
    """Whether to follow() the road the car is matched to: another one than the last (not same), or its end is near."""
    if not same or self.road is None or (held := self._pose(placed, self.road)) is None:
      return True
    if now - self._followed_at < FOLLOW_EVERY_S:
      return False
    self._followed_at = now
    return self._ahead(held) < AHEAD_MIN_M

  def follow(self, placed, which: int, segment: int, cls: int, now: float, same: bool = False) -> None:
    """Take the road that segment of placed[which] is on: a new one, or (same) more of the one followed."""
    held, pose = self.road, self._pose(placed, self.road)
    if not same or pose is None:
      self.take(self.trace(placed, which, segment, cls), now)
      return
    # On from its end, in the frame of the tile the car is on by now. What lies behind the car is let go.
    here = np.asarray(placed[which][1][:2])
    line = held.line - pose[:2] + here
    gone = np.flatnonzero(np.hypot(*(line - here).T) < BEHIND_M)
    line = line[max(int(gone[0]) - 1, 0) if gone.size else 0:]
    lines = {key: anchor for key, anchor in held.lines.items() if any(anchor is a for a, _ in placed)}
    line = self._extend(placed, which, line, AHEAD_M, here, lines, True)
    road = self._road(placed[which][0], line, lines, cls)
    road.half, road.shift, road.bend = held.half, held.shift, held.bend
    # A place where the map's line steps aside may be behind it by now: the lane doesn't move for that.
    old, new = (self._forward(placed, one, 0.0, 0.0, SAME_AT_M) for one in (held, road))
    if held.shift is not None and old is not None and new is not None:
      road.shift += float(np.interp(SAME_AT_M, *old) - np.interp(SAME_AT_M, *new))
    if self._drawn is held:
      self._drawn = road
    self.take(road, now)

  def take(self, road, now: float) -> None:
    """Follow a road traced before."""
    self.road, self._followed_at = road, now

  def trace(self, placed, which: int, segment: int, cls: int) -> Road:
    """The road that segment of placed[which] is on."""
    return self._road(placed[which][0], *self._trace(placed, which, segment), cls)

  @staticmethod
  def _road(anchor, line, lines: dict, cls: int) -> Road:
    there = _smoothed(line)
    points = _straightened(there)
    across = bew.ribbon(points, 1.0)[0] - points
    return Road(anchor, points, line, across, lines, _corners(points), ((there - points) * across).sum(axis=1), WIDTHS.get(cls, 3.6) / 2)

  def _pose(self, placed, road):
    return next((pose for anchor, pose in placed if anchor is road.anchor), None) if road is not None else None

  def _ahead(self, pose) -> float:
    """How far ahead of the car, in a straight line, the followed road ends."""
    return math.hypot(*(self.road.points[-1] - pose[:2]))

  def _trace(self, placed, which: int, segment: int) -> tuple[np.ndarray, dict]:
    """The road through a segment, AHEAD_M and BEHIND_M along the map's lines from it, in that tile's frame, and the
    lines it runs along."""
    anchor, pose = placed[which]
    line = _line_of(anchor, segment)
    lines = {(id(anchor), line): anchor}
    points, k = np.asarray(anchor.lines[line][1], np.float64), segment - int(line_starts(anchor)[line])
    heading = points[k + 1] - points[k]
    if heading[0] * math.cos(pose[2]) + heading[1] * math.sin(pose[2]) < 0:
      points, k = points[::-1], len(points) - 2 - k
    at = np.asarray(pose[:2])
    ahead = self._extend(placed, which, points[k:], AHEAD_M, at, lines, True)
    behind = self._extend(placed, which, points[:k + 2][::-1], BEHIND_M, at, lines, False)
    return np.concatenate((behind[::-1][:-2], ahead)), lines

  def _extend(self, placed, which, points, reach, at, lines: dict, onward: bool) -> np.ndarray:
    """points, carried on along the lines that go on from its end (added to lines) until it is reach from at. They run
    the way the car goes (onward) or back from it, never along a one-way road against its traffic."""
    parts, before, end = [points], points[-2], points[-1]
    for _ in range(24):
      if math.hypot(*(end - at)) >= reach:
        break
      way = (end - before) / max(math.hypot(*(end - before)), 1e-6)
      more = self._onward(placed, which, end, way, onward)
      if more is None:
        break
      more, anchor, line = more
      parts.append(more)
      lines[id(anchor), line] = anchor
      before, end = more[-2] if len(more) > 1 else end, more[-1]
    points = np.concatenate(parts)
    return points[np.concatenate(([True], np.hypot(*np.diff(points, axis=0).T) > 0.05))]

  def _onward(self, placed, which, end, way, onward: bool) -> tuple | None:
    """(the rows after end of the line that goes on from it, that line's Anchor, which of its lines)."""
    origin = np.asarray(placed[which][1][:2])
    best, best_cos = None, JOIN_COS
    for anchor, pose in placed:
      if not len(anchor.segments):
        continue
      starts = line_starts(anchor)
      held = self._line_ends.get(id(anchor))
      if held is None or held[0] is not anchor:
        self._line_ends = {key: v for key, v in self._line_ends.items() if any(v[0] is a for a, _ in placed)}
        held = self._line_ends[id(anchor)] = (anchor, *_ends(anchor, starts), anchor.oneway_mask()[starts[:-1]])
      here = end - origin + pose[:2]
      off, lines = np.abs(held[1] - here), len(starts) - 1
      for i in np.flatnonzero((off[:, 0] < JOIN_M) & (off[:, 1] < JOIN_M)).tolist():
        cos = float(held[2][i] @ way)
        if cos > best_cos and not (held[3][i % lines] and (i < lines) != onward):
          points = np.asarray(anchor.lines[i % lines][1], np.float64)
          best_cos = cos
          best = (points[1:] if i < lines else points[::-1][1:]) - pose[:2] + origin, anchor, i % lines
    return best if best is not None else self._across_border(placed, origin, end, way, onward)

  @staticmethod
  def _across_border(placed, origin, end, way, onward: bool) -> tuple | None:
    """_onward along the rest of a line that passes through end without ending there: the same road in the next tile."""
    for anchor, pose in placed:
      here = end - origin + pose[:2]
      a, step = anchor.segments[:, 0], anchor.segments[:, 1] - anchor.segments[:, 0]
      length = np.maximum(np.hypot(step[:, 0], step[:, 1]), 1e-6)
      gone = ((here - a) * step).sum(axis=1) / length
      side = np.abs((here[0] - a[:, 0]) * step[:, 1] - (here[1] - a[:, 1]) * step[:, 0]) / length
      cos = (step @ way) / length
      left = np.where(cos > 0, length - gone, gone)
      hit = np.flatnonzero((side < JOIN_M) & (gone > -JOIN_M) & (gone < length + JOIN_M) & (left > JOIN_M) & (np.abs(cos) > MEET_COS) &
                           (~anchor.oneway_mask() | ((cos > 0) == onward)))
      if hit.size:
        i = int(hit[np.argmin(side[hit])])
        line = _line_of(anchor, i)
        points, k = np.asarray(anchor.lines[line][1], np.float64), i - int(line_starts(anchor)[line])
        return (points[k + 1:] if cos[i] > 0 else points[:k + 1][::-1]) - pose[:2] + origin, anchor, line
    return None

  # ---- where it is --------------------------------------------------------------------------------
  # Run for every picture: short arrays, so the searches along them are plain loops.

  @staticmethod
  def _on_screen(road, pose, lateral: float, turn: float) -> tuple[np.ndarray, np.ndarray, float, float]:
    """The road's x and y in the car frame, on the map as it is slid and turned, and the turn's cosine and sine."""
    c, s = math.cos(turn - pose[2]), math.sin(turn - pose[2])
    north, east = road.points[:, 0] - pose[0], road.points[:, 1] - pose[1]
    return c * north - s * east, s * north + c * east + lateral, c, s

  @staticmethod
  def _crossed(px, py, x: float, y: float) -> tuple[int, float] | None:
    """(row before it, y there) where the road crosses x going forward, nearest to y."""
    px, py, found = px.tolist(), py.tolist(), None
    for i in range(len(px) - 1):
      if px[i] <= x < px[i + 1]:
        at = py[i] + (x - px[i]) / (px[i + 1] - px[i]) * (py[i + 1] - py[i])
        if found is None or abs(at - y) < abs(found[1] - y):
          found = i, at
    return found

  def _forward(self, placed, road, lateral: float, turn: float, x: float) -> tuple | None:
    """(x, y) of a road from x m ahead to where it doubles back, on the map as it is slid and turned."""
    pose = self._pose(placed, road)
    if pose is None:
      return None
    px, py, _, _ = self._on_screen(road, pose, lateral, turn)
    first = self._crossed(px, py, x, 0.0)
    if first is None:
      return None
    px, py = px[first[0]:], py[first[0]:]
    back = np.flatnonzero(px[1:] <= px[:-1])
    end = int(back[0]) + 1 if back.size else len(px)
    return px[:end], py[:end]

  def turned_off(self, placed, turn: float, x: np.ndarray, y: np.ndarray) -> float | None:
    """How far the lane through (x, y) points to the right of the road, on the map as it is turned; None when they don't
    have the same shape."""
    road = self._forward(placed, self.road, 0.0, turn, float(x[0]))
    if road is None or road[0][-1] < x[-1]:
      return None
    d, u = y - np.interp(x, *road), x - x.sum() / len(x)
    d -= d.sum() / len(x)
    slope = float(u @ d) / float(u @ u)
    off = d - slope * u
    return math.atan(slope) if float(off @ off) < len(x) * SAME_SHAPE_M ** 2 else None

  def misfit(self, placed, road, turn: float, slack: float, x: np.ndarray, y: np.ndarray) -> float:
    """How differently a road and the lane through (x, y) run, m (rms), on the map as it is turned, give or take slack (rad).
    How far one lies beside the other doesn't count: the map has one line for a road of any width."""
    ahead = self._forward(placed, road, 0.0, turn, float(x[0]))
    if ahead is None or ahead[0][-1] < x[len(x) // 2]:
      return MISFIT_MAX
    there = x <= ahead[0][-1]
    off, u = np.interp(x[there], ahead[0], ahead[1]) - y[there], x[there] - x[there].sum() / np.count_nonzero(there)
    off -= off.sum() / len(off)
    off -= min(max(float(u @ off) / float(u @ u), -slack), slack) * u
    off = np.minimum(np.abs(off), MISFIT_MAX)
    return math.sqrt((float(off @ off) + (len(x) - len(off)) * MISFIT_MAX ** 2) / len(x))

  def beside(self, placed, road, turn: float, x: float) -> float:
    """How far to the right of the one followed another road runs x m ahead, on the map as it is turned; 0 when either ends before."""
    mine, other = (self._forward(placed, one, 0.0, turn, x) for one in (self.road, road))
    return 0.0 if mine is None or other is None else float(np.interp(x, *other) - np.interp(x, *mine))

  def leaves(self, placed, road) -> bool:
    """Whether a road comes off the one followed: a car on either could have come along the same line."""
    if self._origin[0] is not self.road:
      self._origin = self.road, self._origins(placed, self.road)
    mine = self._origin[1]
    return any(mine.get(key) is anchor for key, anchor in self._origins(placed, road).items())

  def _origins(self, placed, road) -> dict:
    """A road's lines, with those that lead to where it starts, ORIGIN_LINES deep."""
    lines, pose = dict(road.lines), self._pose(placed, road)
    starts = [(road.line[0] - pose[:2], road.line[1] - road.line[0])] if pose is not None else []  # from the car, and the way on
    for _ in range(ORIGIN_LINES):
      before = []
      for end, way in starts:
        for anchor, pose in placed:
          a, step = anchor.segments[:, 0] - pose[:2], anchor.segments[:, 1] - anchor.segments[:, 0]
          square = np.maximum((step * step).sum(axis=1), 1e-6)
          off = a + np.clip(((end - a) * step).sum(axis=1) / square, 0.0, 1.0)[:, None] * step - end
          cos = step @ way / np.sqrt(square) / max(math.hypot(*way), 1e-6)
          for i in np.flatnonzero(((off * off).sum(axis=1) < JOIN_M ** 2) & (np.where(anchor.oneway_mask(), cos, np.abs(cos)) > ORIGIN_COS)).tolist():
            line = _line_of(anchor, i)
            if (id(anchor), line) not in lines:
              lines[id(anchor), line] = anchor
              points = np.asarray(anchor.lines[line][1], np.float64) - pose[:2]
              before.append((points[0], points[1] - points[0]) if cos[i] > 0 else (points[-1], points[-2] - points[-1]))
      starts = before
    return lines

  def branches(self, placed, turn: float, x: float, y: float, way: float, reach: float) -> list:
    """[(which of placed, segment)] of the other lines within reach of (x, y), on the map as it is turned, that run the
    way of the lane there (rad to the right)."""
    out = []
    for which, (anchor, pose) in enumerate(placed):
      if not len(anchor.segments):
        continue
      c, s = math.cos(turn - pose[2]), math.sin(turn - pose[2])
      a, step = anchor.segments[:, 0] - pose[:2], anchor.segments[:, 1] - anchor.segments[:, 0]
      ax, dx = c * a[:, 0] - s * a[:, 1], c * step[:, 0] - s * step[:, 1]
      cross = np.flatnonzero((np.minimum(ax, ax + dx) <= x) & (x < np.maximum(ax, ax + dx)))
      cross = cross[~self.holds(anchor, cross)] if cross.size else cross
      if not cross.size:
        continue
      ax, dx, dy = ax[cross], dx[cross], (s * step[:, 0] + c * step[:, 1])[cross]
      at = (s * a[:, 0] + c * a[:, 1])[cross] + (x - ax) / dx * dy
      cos = (dx * math.cos(way) + dy * math.sin(way)) / np.hypot(dx, dy)
      fits = (np.abs(at - y) < reach) & np.where(anchor.oneway_mask()[cross], cos > TURN_OFF_COS, np.abs(cos) > TURN_OFF_COS)
      out += [(which, int(i)) for i in cross[fits]]
    return out

  def beyond(self, placed, lateral: float, turn: float, now: float, x: float, lane=None, joint=()) -> tuple | None:
    """(strip, share of its color) of the road from x m ahead on, on the map as it is slid and turned: (2N, 2) float32 of
    its left and right sides by turns in the car frame. joint: points the strip starts with. None with nothing to draw.

    lane: (left, right, slope) of the car's lane at x, which the road carries on; None leaves it as it was."""
    dt = 0.0 if self._clock is None else min(max(now - self._clock, 0.0), 0.5)
    self._clock = now
    road, pose = self.road, self._pose(placed, self.road)
    if pose is None:
      self.road = self._tip = None
      return None
    px, py, c, s = self._on_screen(road, pose, lateral, turn)
    middle = 0.0 if lane is None else (lane[0] + lane[1]) / 2
    at = self._crossed(px, py, x, middle - (road.shift or 0.0))
    if at is None:
      self._tip = None
      return None
    i, bend, near = at[0] + 1, 0.0, road.shift or 0.0
    if lane is not None:
      shift, half = middle - at[1], (lane[1] - lane[0]) / 2
      bend = lane[2] - float(py[i] - py[i - 1]) / float(px[i] - px[i - 1])
      if road.shift is None:
        road.shift, road.bend, road.half = shift, bend, half
      share = -math.expm1(-dt / EASE_S)
      road.shift += (shift - road.shift) * share
      road.half += (half - road.half) * share
      road.bend += (bend - road.bend) * -math.expm1(-dt / EASE_BEND_S)
      bend, near = road.bend, shift
    corners = np.flatnonzero(road.sharp[i:])
    rows = slice(i, i + int(corners[0]) + 1 if corners.size else None)
    px, across = px[rows], road.across[rows]
    # Exactly on the lane at x and running its way there, then over to where the road was, as a critically damped spring would.
    far, on = road.shift or 0.0, (px - x) / BEND_M
    py = py[rows] + far + (near - far + (bend * BEND_M + near - far) * on) * np.exp(-on)
    self._fits = abs(bend) < (BEND_MAX if self._fits else BEND_OK)
    end = self._far_end(px, py, x, self._fits, dt)
    if end <= x:
      return None
    # Up to its far end, which lies between two of its points.
    past = np.flatnonzero(px >= end)
    k = int(past[0]) if past.size else len(px) - 1
    x0, y0 = (px[k - 1], py[k - 1]) if k else (x, at[1] + near)
    px, py = px[:k + 1], py[:k + 1]
    py[k] = y0 + (py[k] - y0) * (end - x0) / max(px[k] - x0, 1e-6)
    px[k] = end
    self._tip = end, float(py[k])
    ax, ay = (c * across[:k + 1, 0] - s * across[:k + 1, 1]) * road.half, (s * across[:k + 1, 0] + c * across[:k + 1, 1]) * road.half
    n = len(joint)
    out = np.empty((n + 2 * len(px), 2), np.float32)
    if n:
      out[:n] = joint
    out[n::2, 0], out[n::2, 1], out[n + 1::2, 0], out[n + 1::2, 1] = px - ax, py - ay, px + ax, py + ay
    return out, min((end - x) / SHOWN_M, 1.0)

  def _far_end(self, px, py, x: float, fits: bool, dt: float) -> float:
    """How far ahead the road is drawn: out to its last point, and back to x while it doesn't fit the lane. Another road
    than the last picture's starts from x again, unless it runs to the same place."""
    end = x if self._tip is None else self._tip[0]
    if self.road is not self._drawn:
      there = self._crossed(px, py, *self._tip) if self._tip is not None else None
      if there is None or abs(there[1] - self._tip[1]) > SAME_END_M:
        end = x
      self._drawn = self.road
    end = max(end, x) + GROW * dt if fits else end - SHRINK * dt
    return min(end, float(px.max()))
