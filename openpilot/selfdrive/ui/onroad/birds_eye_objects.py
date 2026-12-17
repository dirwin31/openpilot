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

  def clear(self):
    self.cross_traffic.clear()
    self.memory.clear()
    self.display.clear()
    self.live = False
    self.shown = []
    self._last = None
    self._directions = {}

  def update(self, speed, active, leads, x_max, length, heading):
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
        self._directions.clear()
        self.memory.observe(now, frame.frame_id, frame.objects, age_s=frame.age_s + delay, delay=delay, yaw_rate=yaw)
        self._last = frame.stamp_ns
      self.shown = self.cross_traffic.update(self.memory.visible(now), frame, now, speed, yaw, self.memory.objects)
      if not self.shown:
        self.display.clear()
        return []
      taken = [pose for _, pose in leads]
      proposals = []
      for o in self.shown:
        if o.cls != VEHICLE:
          continue
        x = o.x if o.side or o.crossing else o.x + length / 2
        if not -12. <= x <= x_max or overlaps(x, o.y, taken):
          continue
        # Interpolate a track between camera updates without re-sampling its lane on every display frame.
        if o.crossing or o.side:
          angle = (o.crossing or 1) * (math.pi / 2)
        else:
          if o.track_id not in self._directions:
            self._directions[o.track_id] = heading(x)
          angle = self._directions[o.track_id]
        proposals.append((o.alpha, (x, o.y, angle), o.track_id))
      bodies = self.display.update(proposals, self.shown, now, speed, yaw, taken, self.memory.objects)
      # Coasting and smoothed tracks can enter a lead's footprint after association.
      visible = [(alpha, pose) for alpha, pose, _ in bodies if not overlaps(*pose[:2], taken)]
      self.failed = False
      return visible[-8:]  # DisplayTracks already orders bodies far to near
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
