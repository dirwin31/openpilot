"""The 3D view's detected-object layer: render_objectsd's latest frame, kept on the road by ObjectMemory.

Costs one stat() a frame while the detector is off. A failed frame blanks the layer and the next frame starts over.
"""
from __future__ import annotations

import math
import time

from openpilot.starpilot.render_objects.channel import MAX_CAPTURE_AGE_S, Reader
from openpilot.starpilot.render_objects.crossing import CrossTraffic
from openpilot.starpilot.render_objects.display_tracks import DisplayTracks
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
      for o in self.shown:
        if o.cls != VEHICLE:
          continue
        x = o.x if o.side or o.crossing else o.x + length / 2
        if not -12. <= x <= x_max or overlaps(x, o.y, taken):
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
        # Missed crossing profiles move several meters per detector interval.
        alpha = min(o.alpha, max(0., (.45 - o.unseen) / .25)) if o.crossing else o.alpha
        proposals.append((alpha, (x, y, angle), o.track_id))
      if self._streets:
        ids = {o.track_id for o in self.shown}
        self._streets = {tid: held for tid, held in self._streets.items() if tid in ids}
      bodies = self.display.update(proposals, self.shown, now, speed, yaw, taken, self.memory.objects)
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


def overlaps(x, y, leads):
  # Range uncertainty increases with distance. Keep the measured/fused lead, including its label.
  return any(abs(x - lx) < 4. + .1 * max(lx, 0.) and abs(y - ly) < 1.6 for lx, ly, _ in leads)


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
    if overlaps(x, y, leads):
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
