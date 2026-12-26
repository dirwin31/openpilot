"""Which lane of the phone's lane guidance is which on the road, and where its arrows are painted.

Guidance lists the lanes from left to right without saying which one we are in. Our own lane comes from the model's lane
lines; its place in the list from the lanes that fit between it and the road edges, counted first from the side of the
maneuver, where a ramp or turn lane is. The place is remembered in lanes, so a noisy edge does not move the arrows.
"""
from __future__ import annotations

import math

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem

AHEAD_S, AHEAD_M = 10.0, 80.0  # the arrows start this long, or at least this far, before the maneuver
ROW_SPACING = 45.0   # m between rows, painted on the road: they come closer and pass under the car
ROW_RANGE = (-3.0, 75.0)
ROW_BEFORE = 10.0    # m before the maneuver from which no row is painted
FADE_S = 0.5
NEXT_STEP_M = 100.0  # m farther than before: the same kind of maneuver again, not a corrected distance
GAP_S = 1.5          # s without lanes, as between two messages, before the arrows go
FAR_FADE = 15.0      # m over which a row comes in at the far end
SHOULDER = 0.35      # lanes of paved shoulder between the outer lane and the road edge ...
HIGHWAY_SHOULDER = 0.8, (15.0, 25.0)  # ... and right of the road at highway speed (m/s), where it is nearly a lane wide
EDGE_STD = 1.5       # m: an edge less sure than this, as beside an opening junction, does not move a count we have
COUNT_SPEED = 1.0    # m/s below which we stay in the lane we are in
COUNT_X = 20.0       # m ahead at which the lanes are counted
COUNT_S = 1.0
KEEP_LANE = 0.6      # lanes the count must be off before we are taken to be in another one
LINE_PROB = 0.3
WIDTHS = (2.5, 5.0)
SPLIT_NEAR_M, SPLIT_PAST_M = 200.0, 80.0  # m before a split from which our lane is looked at, and past it for which the answer holds
SPLIT_SURE_M = 15.0     # m driven in a lane that goes one way before it is believed
SPLIT_SAME_M = 40.0     # m a split may be reported off its expected place and still be the same one
LANE_SHORT = 0.12       # lanes a space may fall short of a whole lane and still hold it
BESIDE_PROB = 0.5       # a line on the far side of the lane beside ours at least this sure: there is a lane


class LaneGuide:
  def __init__(self):
    self.clear()

  def clear(self) -> None:
    self.lanes = ()
    self.fade = 0.0
    self._key = self._at = self._seen = self._edges = self._centre = self._count = self._index = self._distance = None
    self._travel = 0.0
    self._sure = False
    self._width = bem.DEFAULT_LANE_WIDTH

  def update(self, now, speed, nav, distance, bend, scene, path_y) -> None:
    """Once per frame. distance: m to the maneuver, None without one; bend: its right-positive turn, or None."""
    dt = 0.0 if self._at is None else min(0.5, max(0.0, now - self._at))
    self._at = now
    self._travel = (self._travel + speed * dt) % ROW_SPACING
    lanes = tuple(getattr(nav, 'lanes', ()) or ())
    wanted = distance is not None and 2 <= len(lanes) <= 6
    if wanted:
      key = nav.maneuver_type, nav.modifier, len(lanes)  # not its text, which the phone rewords on the way
      if key != self._key or (self._distance is not None and distance > self._distance + NEXT_STEP_M):
        self.clear()
        self._key, self._at = key, now
      self._distance = distance
      self.lanes = lanes
      if self._seen is not None or distance <= max(AHEAD_M, AHEAD_S * speed):
        self._seen = now
    elif self._seen is None:
      return
    else:
      self._distance = max(0.0, self._distance - speed * dt)
    shown = (distance is not None and distance <= self._distance + NEXT_STEP_M and self._seen is not None and
             now - self._seen < GAP_S)
    self.fade = max(0.0, min(1.0, self.fade + (dt if shown else -dt) / FADE_S))
    if not shown and not self.fade and self._seen is not None:
      self.clear()
      return
    if scene.edges is not self._edges:  # a new model frame
      self._edges = scene.edges
      self._locate(scene, bend, path_y, now, speed)

  def _own_lane(self, scene, x, path_y, measure=False) -> float:
    """Centre of our lane at x, from both of its lines, one of them, or the path; measure remembers its width."""
    left = right = math.nan
    if len(scene.lanes) >= 3 and len(scene.lane_probs) >= 3:
      left, right = (bem.lateral_at(scene.grid, scene.lanes[i], x, math.nan) if scene.lane_probs[i] > LINE_PROB else math.nan
                     for i in (1, 2))
    if math.isfinite(left) and math.isfinite(right):
      if measure and WIDTHS[0] <= right - left <= WIDTHS[1]:
        self._width += 0.1 * (right - left - self._width)
      return (left + right) / 2
    if math.isfinite(left):
      return left + self._width / 2
    return right - self._width / 2 if math.isfinite(right) else path_y(scene, x)

  def _locate(self, scene, bend, path_y, now, speed) -> None:
    centre, width, n = self._own_lane(scene, COUNT_X, path_y, measure=True), self._width, len(self.lanes)
    if self._centre is not None and self._count is not None:
      hop = round((centre - self._centre) / width)  # the model's own lane became the next one: the road did not move
      if hop:
        self._count += hop
        self._index += hop
    self._centre = centre
    if len(scene.edges) != 2:
      return
    left, right = (bem.lateral_at(scene.grid, edge, COUNT_X, math.nan) for edge in scene.edges)
    wide, (low, high) = HIGHWAY_SHOULDER
    shoulder = SHOULDER + (wide - SHOULDER) * max(0.0, min(1.0, (speed - low) / (high - low)))
    from_left = (centre - left) / width - 0.5 - SHOULDER
    from_right = n - 1 - ((right - centre) / width - 0.5 - shoulder)
    stds = [float(std) for std in scene.edge_stds] if len(scene.edge_stds) == 2 else [1.0, 1.0]
    active = [i for i, lane in enumerate(self.lanes) if lane[0]]
    side = bend or (sum(active) / len(active) - (n - 1) / 2 if active else 0.0)
    near, near_std, other, other_std = ((from_right, stds[1], from_left, stds[0]) if side > 0 else
                                        (from_left, stds[0], from_right, stds[1]))
    if not math.isfinite(near) or (near_std > EDGE_STD > other_std and math.isfinite(other)):
      near, near_std, other = other, other_std, math.nan
    if not math.isfinite(near) or (self._sure and (near_std > EDGE_STD or speed < COUNT_SPEED)):
      self._counted = now
      return
    if math.isfinite(other) and (not side or abs(near - other) < 1.0) and other_std < EDGE_STD:
      near = (near + other) / 2
    near = max(0.0, min(n - 1.0, near))
    if self._count is None or (near_std <= EDGE_STD and not self._sure):  # the first count, or the first good one
      self._count, self._index = near, round(near)
      self._counted, self._sure = now, near_std <= EDGE_STD
      return
    self._count += (near - self._count) * -math.expm1(-max(0.0, now - self._counted) / COUNT_S)
    self._counted = now
    if abs(self._count - self._index) > KEEP_LANE:
      self._index = round(self._count)

  def rows(self, scene, far, path_y) -> list:
    """(x, [(y, lane)], strength) of each painted row, only the lanes that are on the road."""
    if not self.fade or self._index is None:
      return []
    end = min(far, ROW_RANGE[1])
    limit = min(end, self._distance - ROW_BEFORE)
    x = ROW_SPACING - self._travel
    while x - ROW_SPACING >= ROW_RANGE[0]:
      x -= ROW_SPACING
    out = []
    while x < limit:
      at = max(x, 2.0)
      centre = self._own_lane(scene, at, path_y)
      left, right = ((bem.lateral_at(scene.grid, edge, at, math.nan) for edge in scene.edges) if len(scene.edges) == 2
                     else (math.nan, math.nan))
      ys = [(centre + (i - self._index) * self._width, lane) for i, lane in enumerate(self.lanes)]
      out.append((x, [(y, lane) for y, lane in ys if not (y < left or y > right)],
                  self.fade * min(1.0, (end - x) / FAR_FADE)))
      x += ROW_SPACING
    return out


class LaneSplit:
  """Which way our lane goes where the road splits. Where the lanes after a split add up to those before it, each leads one
  way. Which one is ours is told by the lanes that fit beside it; when several may be ours, all of them must go the same way."""

  def __init__(self):
    self._lanes = self._told = self._at = self._centre = None
    self._ahead = self._sure = 0.0

  @property
  def side(self) -> int:
    """-1 left, 1 right, 0 when that isn't sure or no split is near."""
    return int(self._sure) if self._lanes is not None and self._ahead <= SPLIT_NEAR_M else 0

  def update(self, now, speed, split, scene) -> None:
    """split: (m to the next one, lanes that go left, lanes that go right), a new tuple each time it is told, or None."""
    driven = 0.0 if self._at is None else min(0.5, max(0.0, now - self._at)) * speed
    self._at = now
    self._ahead -= driven
    if self._lanes is not None and self._ahead < -SPLIT_PAST_M:
      self._lanes, self._sure = None, 0.0
    if split is not None and split is not self._told:
      ahead, *lanes = split
      same = lanes == self._lanes and abs(ahead - self._ahead) <= SPLIT_SAME_M
      if not same and (self._lanes is None or self._ahead > SPLIT_SAME_M):  # the one here or just passed is kept: the road parts there
        self._lanes, self._sure, same = lanes, 0.0, True
      if same:
        self._ahead = ahead
    self._told = split
    if self._lanes is not None and 0 < self._ahead <= SPLIT_NEAR_M:
      self._sure = max(-1.0, min(1.0, self._sure + self._goes(scene) * driven / SPLIT_SURE_M))

  def _goes(self, scene) -> int:
    """Which way our lane goes by this look at the road, 0 when it can't tell."""
    if len(scene.lanes) != 4 or len(scene.lane_probs) != 4 or len(scene.edges) != 2 or len(scene.edge_stds) != 2:
      return 0
    far_left, left, right, far_right = (bem.lateral_at(scene.grid, line, COUNT_X, math.nan) for line in scene.lanes)
    edges = [bem.lateral_at(scene.grid, edge, COUNT_X, math.nan) for edge in scene.edges]
    width = right - left
    if not WIDTHS[0] <= width <= WIDTHS[1] or min(scene.lane_probs[1:3]) <= LINE_PROB:
      return 0
    centre = (left + right) / 2
    if self._centre is not None and abs(centre - self._centre) > width / 2:
      self._sure = 0.0  # we are in another lane
    self._centre = centre
    goes_left, count = self._lanes[0], sum(self._lanes)
    fits = [math.floor(space / width + LANE_SHORT) if math.isfinite(space) and std <= EDGE_STD else count
            for space, std in zip((left - edges[0], edges[1] - right), scene.edge_stds, strict=True)]
    beside = [prob > BESIDE_PROB and WIDTHS[0] <= space <= WIDTHS[1]
              for prob, space in ((scene.lane_probs[0], left - far_left), (scene.lane_probs[3], far_right - right))]
    first = max(count - 1 - fits[1], int(beside[0]))  # the fewest lanes there may be to our left, and the most
    last = min(fits[0], count - 1 - int(beside[1]))
    if first > last:
      return 0  # the road is not as wide as the map has it
    return -1 if last < goes_left else int(first >= goes_left)
