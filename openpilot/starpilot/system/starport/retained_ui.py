"""Independently refreshed car widgets over a live camera and model pass."""
from __future__ import annotations

import math
import time

from openpilot.starpilot.ui.render_target import load_identity, modelview_transform

INTERVAL = {"nav_map": .095, "birds_eye": .080, "clock": .25, "weather": .5, "now_playing": .095, "nav_card": .095}
MAX_PIXELS = 350_000


class RetainedUI:
  def __init__(self, readback, layout, clock=time.monotonic):
    self.readback = readback
    self.rl = readback.rl
    self.layout = layout
    self.clock = clock
    self.cache = {}
    self.hits = {}
    self.document = None
    self.camera_view = None
    self.enabled = False
    self.busy = False
    self.last_draw = 0.

  def begin(self, started, now):
    document = self.layout.customization
    self.enabled = bool(started and document and not self.readback.broken)
    if not self.enabled or self.document is not document or now - self.last_draw > .25:
      self.cache.clear()
    self.document = document
    self.last_draw = now
    if self.layout.map is not None:
      self.layout.map.canvas_budget_s = .003 if self.enabled and self.busy else .008

  def finish(self, seconds):
    if seconds > .045:
      self.busy = True
    elif seconds < .032:
      self.busy = False

  def stats(self):
    hits, self.hits = self.hits, {}
    return hits

  def draw(self, key, state, draw, pending=False):
    if not self.enabled or self.document is None or key not in INTERVAL:
      draw()
      return
    if self.camera_view != state.appearance.camera_view:
      self.camera_view = state.appearance.camera_view
      self.cache.clear()
    placed = self.document['widgets'].get(key)
    if pending or not placed or not placed['enabled'] or state.alert.size != 'none' or state.reverse_driver_camera:
      self.cache.pop(key, None)
      draw()
      return
    bounds = self._bounds(key, placed, state)
    if bounds is None:
      self.cache.pop(key, None)
      draw()
      return
    now = self.clock()
    interval = INTERVAL[key]
    if key == 'birds_eye' and not self.busy:
      interval = .045
    self._layer(key, bounds, now, interval, draw)

  def _bounds(self, key, placed, state):
    view = self.layout.onroad
    if key == 'birds_eye' and self.layout.birds_eye_display() != 'overlay':
      return None
    if key == 'nav_card':
      if state.navigation is None or state.navigation.waiting:
        return None
      card = view.navigation.bounds(state)
      if card is None:
        return None
      return card.x, card.y, card.width, card.height
    if key == 'now_playing':
      from openpilot.starpilot.ui.onroad_now_playing import card_layout
      music = view.now_playing
      if music._press or music._pending or not music.track:
        return None
      shape = card_layout(placed, music.track, state.viewport_width)
      if shape is None:
        return None
      card = shape[0]
      return card.x, card.y, card.width, card.height
    if key in ('clock', 'weather'):
      from openpilot.starpilot.ui.onroad_customization import widget_size
      width, height = widget_size(state.customization, 'large', key)
      x = placed['x'] + ((state.viewport_width - 1860) / 2 if key == 'weather' else 0)
      return x, placed['y'], width, height
    return placed['x'], placed['y'], placed['width'], placed['height']

  def _layer(self, key, bounds, now, interval, draw):
    rl = self.rl
    screen = self.readback._screen
    h, w = screen.shape[:2]
    sx, sy, dx, dy = modelview_transform()
    x, y, width, height = bounds
    left, top = max(0, math.floor(x * sx + dx) - 6), max(0, math.floor(y * sy + dy) - 6)
    right, bottom = min(w, math.ceil((x + width) * sx + dx) + 6), min(h, math.ceil((y + height) * sy + dy) + 6)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
      draw()
      return
    position = (left, top, width, height)
    cached = self.cache.get(key)
    if cached is not None and cached[0] == position and now < cached[1]:
      pixels = cached[2]
      self.hits[key] = self.hits.get(key, 0) + 1
    else:
      rl.rl_draw_render_batch_active()
      region = screen[h - bottom:h - top, left:right]
      under = region.copy()
      region[:] = 0
      try:
        draw()
        rl.rl_draw_render_batch_active()
        pixels = region[::-1].copy()
      finally:
        region[:] = under
      self.cache[key] = position, now + interval, pixels
    rl.rl_push_matrix()
    try:
      load_identity()
      rl.cpu.target_raylib()
      rl.cpu.blit(pixels, width, height, 4 * width, False, rl.Rectangle(0, 0, width, height),
                  rl.Rectangle(*position), rl.Vector2(0, 0), 0., rl.WHITE, False)
    finally:
      rl.rl_pop_matrix()
