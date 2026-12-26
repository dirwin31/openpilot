"""The 3D view's detected-object layer: render_objectsd's latest frame, kept on the road by ObjectMemory.

Costs one stat() a frame while the detector is off. A failed frame blanks the layer and the next frame starts over.
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, replace

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.starpilot.render_objects.channel import MAX_CAPTURE_AGE_S, Reader
from openpilot.starpilot.render_objects.crossing import CrossTraffic
from openpilot.starpilot.render_objects.display_tracks import DisplayTracks, leaving_road
from openpilot.starpilot.render_objects.memory import ObjectMemory, Shown
from openpilot.starpilot.render_objects.classes import VEHICLE


class ObjectLayer:
  def __init__(self, reader=None, clock=time.monotonic):
    self.reader = reader if reader is not None else Reader()
    self.memory = ObjectMemory()
    self.cross_traffic = CrossTraffic()
    self.display = DisplayTracks()
    self.clock = clock
    self.shown: list[Shown] = []
    self.live = False
    self.failed = False
    self._last = None
    self._directions = {}
    self._offsets = {}  # track_id -> lane-centring offset (m) at the last detection
    self._streets = {}  # crossing track_id -> (street depth, ray scale, heading, matched at)
    self._lanes = {}  # track_id -> (offset from our lane's centre (m), inside our lane since)

  def clear(self):
    self.cross_traffic.clear()
    self.memory.clear()
    self.display.clear()
    self.live = False
    self.shown = []
    self._last = None
    self._directions = {}
    self._offsets = {}
    self._streets = {}
    self._lanes = {}

  def update(self, speed, active, leads, x_max, length, heading, scene=None, get_streets=None):
    try:
      frame = self.reader.latest() if active else None
      if frame is None or frame.shed:
        if self.live:
          self.clear()
        return []
      now = self.clock()
      delay = max(0., now - frame.stamp_ns * 1e-9)
      if frame.age_s + delay > MAX_CAPTURE_AGE_S:
        self.clear()
        return []
      self.live = True
      yaw = frame.yaw
      self.memory.advance(now, speed, yaw)
      if frame.stamp_ns != self._last:
        self._offsets = {tid: offset for tid, (_, offset) in self._directions.items()}
        self._directions.clear()
        self.memory.observe(now, frame.frame_id, frame.objects, age_s=frame.age_s + delay, delay=delay, yaw_rate=yaw)
        self._last = frame.stamp_ns
      self.shown = self.cross_traffic.update(self.memory.visible(now), frame, now, speed, yaw, self.memory.objects)
      if not self.shown:
        self.display.clear()
        return []
      taken = [pose for _, pose in leads]
      proposals = []
      streets = None
      beside = set()  # cars held in their lane while they pass
      for o in self.shown:
        if o.cls != VEHICLE:
          continue
        x = o.x if o.side or o.crossing else o.x + length / 2
        if not -12. <= x <= x_max:
          continue
        lead = overlapping(x, o.y, taken)
        if lead is not None:
          if scene is not None and x < LANE_WATCH_X and not (o.crossing or o.side):  # the lead's own position is the better one to pass with
            self._lanes[o.track_id] = lead[1] - lane_centre(scene, x), None
          continue
        y = o.y
        # Interpolate a track between camera updates without re-sampling its lane on every display frame.
        if o.crossing or o.side:
          angle = (o.crossing or 1) * (math.pi / 2)
          latched = self._streets.get(o.track_id)
          if get_streets is not None and abs(o.crossing) == 1. and on_cross_street(o, x, y, latched is not None):
            if streets is None:
              streets = get_streets()
            street = match_street(x, y, streets, latched[0] if latched else None)
            if street is not None:
              depth, slope = street
              snapped = depth + max(-1.5, min(1.5, x - depth))
              latched = self._streets[o.track_id] = depth, snapped / x, math.atan2(o.crossing, o.crossing * slope), now
          # Hold the street through a missed gate or match, then let go once.
          if latched is not None and now - latched[3] > STREET_HOLD_S:
            del self._streets[o.track_id]
            latched = None
          if latched is not None:
            _, scale, angle, _ = latched
            x, y = x * scale, y * scale
            if x > x_max:
              continue
        else:
          if o.track_id not in self._directions:
            offset = lane_offset(scene, x, y) if scene is not None and abs(o.vy) < 1. else 0.
            held = self._offsets.get(o.track_id)
            if held is not None:  # a line dipping in and out of confidence must not hop the car sideways
              offset = held + LANE_EASE * (offset - held)
            self._directions[o.track_id] = heading(x), offset
          angle, offset = self._directions[o.track_id]
          y += offset
          if scene is not None and x < LANE_WATCH_X:
            held = self._hold_lane(o, x, y, lane_centre(scene, x), now)
            if held is not None:
              y = held
              beside.add(o.track_id)
        # Missed crossing profiles move several meters per detector interval.
        alpha = min(o.alpha, max(0., (.45 - o.unseen) / .25)) if o.crossing else o.alpha
        proposals.append((alpha, (x, y, angle), o.track_id))
      if self._streets:
        ids = {o.track_id for o in self.shown}
        self._streets = {tid: held for tid, held in self._streets.items() if tid in ids}
      if self._lanes:
        ids = {o.track_id for o in self.shown}
        self._lanes = {tid: held for tid, held in self._lanes.items() if tid in ids}
      shown = [replace(o, vy=0.) if o.track_id in beside else o for o in self.shown] if beside else self.shown
      bodies = self.display.update(proposals, shown, now, speed, yaw, taken, self.memory.objects)
      # Coasting and smoothed tracks can enter a lead's footprint after association.
      visible = distinct_cars(bodies, taken)
      self.failed = False
      return visible
    except (ArithmeticError, AttributeError, IndexError, KeyError, OSError, TypeError, ValueError):
      self.clear()
      if not self.failed:
        from openpilot.common.swaglog import cloudlog
        cloudlog.exception("3D view object layer failed")
      self.failed = True
      return []

  def _hold_lane(self, o, x, y, centre, now):
    """Lateral position of a car beside us, kept where it was before the camera began to lose its outer side. None
    leaves the measurement alone: farther ahead, in our own lane, or seen well inside our lane for LANE_ENTER_S."""
    across = y - centre
    held, inside = self._lanes.get(o.track_id, (across, None))
    if x >= LANE_HOLD_X:
      if o.unseen < LANE_SEEN_S:
        self._lanes[o.track_id] = across, None
      return None
    if abs(held) < LANE_BESIDE_M:
      self._lanes[o.track_id] = across, None
      return None
    if across * held > 0. and abs(across) > abs(held):  # a cut-off box only ever reads too far in
      held = across
    if o.unseen < LANE_SEEN_S:
      inside = None if across * held > 0. and abs(across) >= LANE_BESIDE_M - .3 else now if inside is None else inside
    if inside is not None and now - inside >= LANE_ENTER_S:
      held, inside = across, None
      self._lanes[o.track_id] = held, inside
      return None
    self._lanes[o.track_id] = held, inside
    return centre + math.copysign(max(abs(held), LANE_CLEAR_M), held)


class LeadCourses:
  """Which way each lead points. Along the road, until the ground it has covered says it is turning; then along that
  ground, so it steers through a turn instead of sliding sideways. A lead that stops keeps the way it was pointing."""

  def __init__(self):
    self.clear()

  def clear(self):
    self._clock = None
    self._x = self._y = self._heading = 0.  # our own pose over the ground
    self._leads = []

  def update(self, now, speed, yaw_rate, places):
    """The heading for each (x, y, road heading) of `places`, all in the car frame."""
    if speed is None or yaw_rate is None or not (math.isfinite(speed) and math.isfinite(yaw_rate)):
      self.clear()
      return [road for _, _, road in places]
    dt = 0. if self._clock is None else now - self._clock
    if not 0. <= dt < 1.:
      self.clear()
      dt = 0.
    self._clock = now
    middle = self._heading + .5 * yaw_rate * dt
    self._x += speed * dt * math.cos(middle)
    self._y += speed * dt * math.sin(middle)
    self._heading += yaw_rate * dt
    c, s = math.cos(self._heading), math.sin(self._heading)
    ease = -math.expm1(-dt / COURSE_TAU_S)
    held, self._leads, headings = self._leads, [], []
    for x, y, road in places:
      wx, wy = self._x + c * x - s * y, self._y + s * x + c * y
      road += self._heading
      lead = min((h for h in held if abs(h.x - x) < 4. and abs(h.y - y) < 1.6), key=lambda h: abs(h.x - x) + abs(h.y - y), default=None)
      if lead is None:
        # The radar and the model often report the same car: a second one on the same spot points the same way.
        same = next((h for h in (*self._leads, *held) if abs(h.x - x) < 1.5 and abs(h.y - y) < 1.5), None)
        lead = _Course(x, y, road, deque(((now, wx, wy),), maxlen=COURSE_POINTS)) if same is None else \
          _Course(x, y, same.heading, deque(same.path, maxlen=COURSE_POINTS), same.turned)
      else:
        held = [h for h in held if h is not lead]
        lead.x, lead.y = x, y
        _, px, py = lead.path[-1]
        if math.hypot(wx - px, wy - py) >= COURSE_STEP_M:
          lead.path.append((now, wx, wy))
        target = self._target(lead, now, wx, wy, road, abs(yaw_rate))
        lead.heading += max(-COURSE_RATE * dt, min(COURSE_RATE * dt, math.remainder(target - lead.heading, math.tau) * ease))
      self._leads.append(lead)
      headings.append(math.remainder(lead.heading - self._heading, math.tau))
    return headings

  @staticmethod
  def _target(lead, now, wx, wy, road, turning):
    for t, px, py in reversed(lead.path):
      if now - t > COURSE_MAX_S:
        break
      covered = math.hypot(wx - px, wy - py)
      if covered >= COURSE_M and now - t >= COURSE_MIN_S:
        off = math.remainder(math.atan2(wy - py, wx - px) - road, math.tau)
        if abs(off) > COURSE_BACKWARD:  # range noise on a slow lead
          break
        turned = off * leaving_road(off, math.atan2(COURSE_NOISE_M + COURSE_NOISE * lead.x, covered), COURSE_SLACK)
        lead.turned = abs(turned) > COURSE_SLACK
        return road + turned
    # Too slow to tell. While we turn ourselves, the lane lines ahead don't say how a standing car is parked either.
    return lead.heading if lead.turned or turning > COURSE_OWN_TURN else road


@dataclass
class _Course:
  x: float
  y: float
  heading: float         # over the ground
  path: deque            # (time, x, y) over the ground, COURSE_STEP_M apart
  turned: bool = False   # last seen driving out of the road's direction


COURSE_M = 4.            # m of ground a lead's direction is read from: about a car's length ...
COURSE_MIN_S = .3        # ... over at least this long ...
COURSE_MAX_S = 2.        # ... and at most this long ago
COURSE_STEP_M = .5
COURSE_POINTS = 40
COURSE_TAU_S = .15       # s: the body eases onto its direction ...
COURSE_RATE = 1.5        # ... turning at most this fast (rad/s)
COURSE_SLACK = math.radians(5.)      # a lead moving this close to the road's direction is keeping its lane
COURSE_BACKWARD = math.radians(110.)
COURSE_NOISE_M, COURSE_NOISE = .15, .006  # m a lead's sideways position can be off: up close, and more per meter away
COURSE_OWN_TURN = .08    # rad/s: we are turning ourselves


def overlapping(x, y, leads):
  # Range uncertainty increases with distance. Keep the measured/fused lead, including its label.
  return next((lead for lead in leads if abs(x - lead[0]) < 4. + .2 * max(lead[0], 0.) and abs(y - lead[1]) < 1.6), None)


def lane_centre(scene, x):
  """Our lane's centre at x, or straight ahead of the car while its lines are unsure."""
  if len(scene.lanes) != 4 or len(scene.lane_probs) < 4 or min(scene.lane_probs[1], scene.lane_probs[2]) < .3:
    return 0.
  x = max(x, 2.)
  centre = .5 * (bem.lateral_at(scene.grid, scene.lanes[1], x, math.nan) + bem.lateral_at(scene.grid, scene.lanes[2], x, math.nan))
  return centre if math.isfinite(centre) else 0.


def lane_offset(scene, x, y):
  """Ease a car near a measured lane centre onto it. Leave straddling cars and uncertain lanes alone."""
  if x <= 0. or len(scene.lanes) != 4 or len(scene.lane_probs) < 4:
    return 0.
  j = int(scene.grid.searchsorted(x))
  if not 0 < j < len(scene.grid):
    return 0.
  weight = (x - float(scene.grid[j-1])) / (float(scene.grid[j]) - float(scene.grid[j-1]))
  left = math.nan
  for i, line in enumerate(scene.lanes):
    right = math.nan
    if scene.lane_probs[i] >= .5:
      right = (1. - weight) * float(line[j-1]) + weight * float(line[j])
    if 2.5 < right - left < 4.8:
      error = (left + right) * .5 - y
      if abs(error) < 1.:
        return error * min(1., 2. * (1. - abs(error)))
    left = right
  return 0.


def cross_streets(roads, shift):
  """Filter once for all crossing cars, using the same rotation and translation as the drawn map."""
  lateral, turn = shift
  c, s = math.cos(turn), math.sin(turn)
  dx, dy = (roads[:, 1] - roads[:, 0]).T
  along, across = c * dx - s * dy, s * dx + c * dy
  mask = (abs(across) >= 10.) & (abs(along) <= .4 * abs(across))
  streets = []
  spans = across[mask]
  slopes = along[mask] / spans
  for (x, y), slope, span in zip(roads[mask, 0].tolist(), slopes.tolist(), spans.tolist(), strict=True):
    x, y = c * x - s * y, s * x + c * y + lateral
    streets.append((x - slope * y, slope, min(y, y + span), max(y, y + span)))
  return streets


LANE_HOLD_X = 8.     # m ahead within which a car beside us is only partly in the picture
LANE_WATCH_X = 30.   # m ahead from which a car's lane is remembered
LANE_CLEAR_M = 2.8   # m from our lane's centre at which a car beside us is wholly over the line
LANE_BESIDE_M = 1.8  # m from our lane's centre: farther out is another lane
LANE_SEEN_S = .3     # s since the last sighting for a position to count as measured
LANE_ENTER_S = .6    # s a car must be seen inside our lane before it leaves its own
LANE_EASE = .35      # share of a changed lane-centring offset taken up at each detection
STREET_HOLD_S = .5   # s a crossing car keeps its street after the gate or the match last held
STREET_KEEP_M = 3.   # m the street a car was on may move (ego motion, range noise) and still be preferred


def on_cross_street(o, x, y, latched):
  """Gate for snapping a crossing profile to a map street, looser to stay on than to get on."""
  if latched:
    return 2.5 < o.vy * o.crossing < 26. and abs(o.vx) < 4. and o.score >= .4 and 8. < x < 90. and abs(y) < 1.8 * x
  return 4. < o.vy * o.crossing < 23. and abs(o.vx) < 3. and o.score >= .55 and 12. < x < 80. and abs(y) < 1.5 * x


def match_street(x, y, streets, prefer=None):
  """(depth, slope) of the one transverse road on this bearing, else None; prefer is the car's last street depth."""
  ray = y / x
  found = []
  for intercept, slope, start, end in streets:
    depth = intercept / (1. - slope * ray)
    if abs(depth - x) <= min(6., .22 * x) and start <= depth * ray <= end:
      found.append((depth, slope))
  if not found:
    return None
  if prefer is not None:
    held = min(found, key=lambda street: abs(street[0] - prefer))
    if abs(held[0] - prefer) < STREET_KEEP_M:
      return held
  if max(d for d, _ in found) - min(d for d, _ in found) > 2.:
    return None
  return min(found, key=lambda street: abs(street[0] - x))


def crossing_pose(x, y, direction, streets, prefer=None):
  """Match the camera bearing to one transverse road. Competing streets leave the observation alone."""
  street = match_street(x, y, streets, prefer)
  if street is None:
    return x, y, direction * math.pi / 2
  depth, slope = street
  # Keep the measured side of the street's centre line so opposing traffic stays apart.
  snapped = depth + max(-1.5, min(1.5, x - depth))
  return snapped, snapped * y / x, math.atan2(direction, direction * slope)


def distinct_cars(bodies, leads):
  """Suppress overlapping display bodies after smoothing, including cars coasting through a track change."""
  kept = []
  for alpha, pose, _ in sorted(bodies, key=lambda item: (-item[0], item[1][0])):
    x, y, h = pose
    if overlapping(x, y, leads) is not None:
      continue
    c, s = math.cos(h), math.sin(h)
    for _, (px, py, ph) in kept:
      dx, dy = x - px, y - py
      if abs(dx) > 4. or abs(dy) > 4.:
        continue
      if abs(math.cos(h - ph)) < .8:
        if dx * dx + dy * dy < 4.:
          break
      elif abs(c * dx + s * dy) < 3.8 and abs(c * dy - s * dx) < 1.55:
        break
    else:
      kept.append((alpha, pose))
  kept.sort(key=lambda item: -item[1][0])
  return kept[-8:]
