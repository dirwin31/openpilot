"""Widgets the software car view draws once per state and then blits, one CPU call instead of dozens of shapes.

A widget whose key, place and scale held for STABLE_FRAMES frames in a row is redrawn in the next prepare(), before
the frame starts, into the region of the screen buffer it will be blitted to: drawn the same way at the same
place, the cache matches the live drawing pixel for pixel (a separate render texture rasterizes slightly
differently). Until then, and whenever its key changes, the widget draws itself as usual, so an animating widget
never pays for caches it cannot reuse. Only the StarPort car view enables this, and only while it draws straight
into the screen buffer, which every frame clears and which holds nothing between frames.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Hashable

import numpy as np

from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.render_target import bind_software_framebuffer, load_identity, modelview_transform

ENABLED: bool = False
STABLE_FRAMES = 2
MAX_PIXELS = 250_000  # a cache's blit costs about as much per pixel as drawing big shapes; keep to small widgets
# Straight-alpha color over the region, while alpha accumulates as coverage (render_target.load_transparent_render).
_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _FUNC_ADD = 0x0302, 0x0303, 1, 0x8006

_pending: list[tuple[Retained, tuple, Callable[[], None]]] = []


class Retained:
  def __init__(self):
    self._seen: tuple[tuple, int] | None = None
    self._cache: tuple[tuple, np.ndarray] | None = None

  def draw(self, key: Hashable, bounds: tuple[float, float, float, float], draw: Callable[[], None]) -> None:
    """Show draw()'s output for key inside bounds (x, y, width, height in drawing units).

    draw must depend only on what key holds: it may run again in the next frame's prepare().
    """
    if not ENABLED:
      draw()
      return
    scale_x, scale_y, offset_x, offset_y = modelview_transform()
    x, y, width, height = bounds
    left, top = math.floor(x * scale_x + offset_x), math.floor(y * scale_y + offset_y)
    pixels_wide = math.ceil((x + width) * scale_x + offset_x) - left
    pixels_high = math.ceil((y + height) * scale_y + offset_y) - top
    full_key = (key, left, top, pixels_wide, pixels_high, scale_x, scale_y, offset_x, offset_y)
    if self._cache is not None and self._cache[0] == full_key:
      # In output pixels: mapped back through the float matrix, the edges land a hair off and the copy gets resampled.
      rl.rl_push_matrix()
      try:
        load_identity()
        rl.cpu.target_raylib()
        rl.cpu.blit(self._cache[1], pixels_wide, pixels_high, 4 * pixels_wide, False, rl.Rectangle(0, 0, pixels_wide, pixels_high),
                    rl.Rectangle(left, top, pixels_wide, pixels_high), rl.Vector2(0, 0), 0., rl.WHITE, False)
      finally:
        rl.rl_pop_matrix()
      return
    draw()
    count = self._seen[1] + 1 if self._seen is not None and self._seen[0] == full_key else 1
    self._seen = full_key, count
    if count == STABLE_FRAMES and scale_x > 0 and scale_y > 0 and 0 < pixels_wide * pixels_high <= MAX_PIXELS:
      _pending.append((self, full_key, draw))

  def _build(self, target, full_key: tuple, draw: Callable[[], None]) -> None:
    _, left, top, width, height, scale_x, scale_y, offset_x, offset_y = full_key
    screen = rl.cpu.screen()
    screen_height, screen_width = screen.shape[:2]
    if left < 0 or top < 0 or left + width > screen_width or top + height > screen_height:
      return  # partly off screen: keeps drawing itself
    rows, columns = slice(screen_height - top - height, screen_height - top), slice(left, left + width)  # bottom row first

    def render(background: int) -> np.ndarray:
      rl.begin_texture_mode(target)
      try:
        bind_software_framebuffer(0)
        screen[rows, columns] = background
        rl.rl_set_blend_factors_separate(_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _ONE_MINUS_SRC_ALPHA, _FUNC_ADD, _FUNC_ADD)
        rl.begin_blend_mode(rl.BlendMode.BLEND_CUSTOM_SEPARATE)
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(offset_x, offset_y, 0)
          rl.rl_scalef(scale_x, scale_y, 1)
          draw()
        finally:
          rl.rl_pop_matrix()
          rl.end_blend_mode()
        rl.rl_draw_render_batch_active()
        return screen[rows, columns][::-1].copy()
      finally:
        rl.end_texture_mode()

    # The same drawing over clear and over white: what white shows through is what the drawing leaves uncovered.
    premultiplied = render(0)
    shown = render(255)[..., :3].astype(np.int16)
    coverage = 255 - (shown - premultiplied[..., :3]).max(axis=2)
    premultiplied[..., 3] = np.clip(coverage, premultiplied[..., :3].max(axis=2), 255)
    self._cache = full_key, premultiplied  # premultiplied, rows top-down: what rl.cpu.blit takes


def prepare(target) -> None:
  """Build the caches asked for last frame. Call between frames, outside any texture mode; target is the frame's
  content target, whose size sets the same projection the frame draws with."""
  while _pending:
    retained, full_key, draw = _pending.pop()
    try:
      retained._build(target, full_key, draw)
    except Exception as error:  # a widget that cannot be cached keeps drawing itself
      retained._seen = None
      print(f"car view could not cache a widget: {error!r}", flush=True)
