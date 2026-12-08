"""Draw the software car view's rectangle fills with Raylib's CPU span filler, many times faster than its rasterizer."""

import math

import numpy as np

SMALL_AREA = 1024  # px^2 in drawing units; smaller fills stay in Raylib's batch
PATCHED = ("draw_rectangle", "draw_rectangle_rec", "draw_rectangle_gradient_v", "draw_rectangle_gradient_h",
           "draw_rectangle_rounded", "draw_rectangle_lines_ex", "begin_blend_mode", "end_blend_mode")


def packed(color) -> int:
  return (color.a << 24) | (color.b << 16) | (color.g << 8) | color.r


def rounded_outline(x: float, y: float, width: float, height: float, roundness: float, segments: int) -> np.ndarray:
  """Raylib's rounded rectangle as polygon points, clockwise on screen."""
  radius = min(width, height) * min(roundness, 1.0) / 2
  if radius <= 0:
    return np.array([[x, y], [x + width, y], [x + width, y + height], [x, y + height]], np.float32)
  if segments < 4:
    segments = max(4, math.ceil(2 * math.pi / math.acos(max(-1.0, 1 - 0.5 / radius)) / 4))
  steps = np.linspace(0, math.pi / 2, segments + 1)
  corners = ((x + width - radius, y + radius, -math.pi / 2), (x + width - radius, y + height - radius, 0.0),
             (x + radius, y + height - radius, math.pi / 2), (x + radius, y + radius, math.pi))
  return np.concatenate([np.stack([cx + radius * np.cos(start + steps), cy + radius * np.sin(start + steps)], 1)
                         for cx, cy, start in corners]).astype(np.float32)


def install(rl) -> None:
  """Patch rl in this process. Raylib's own path stays for custom blend modes and small fills."""
  original = {name: getattr(rl, name) for name in PATCHED}
  blend: list = []

  def fast(width: float, height: float) -> bool:
    return not blend and width * height >= SMALL_AREA

  def rect(x, y, width, height, top_left, top_right, bottom_left, bottom_right) -> None:
    rl.cpu.target_raylib()
    rl.cpu.rect(x, y, x + width, y + height, top_left, top_right, bottom_left, bottom_right)

  def draw_rectangle(x, y, width, height, color):
    if not fast(width, height):
      return original["draw_rectangle"](x, y, width, height, color)
    rect(x, y, width, height, color, color, color, color)

  def draw_rectangle_rec(rec, color):
    if not fast(rec.width, rec.height):
      return original["draw_rectangle_rec"](rec, color)
    rect(rec.x, rec.y, rec.width, rec.height, color, color, color, color)

  def draw_rectangle_gradient_v(x, y, width, height, top, bottom):
    if not fast(width, height):
      return original["draw_rectangle_gradient_v"](x, y, width, height, top, bottom)
    rect(x, y, width, height, top, top, bottom, bottom)

  def draw_rectangle_gradient_h(x, y, width, height, left, right):
    if not fast(width, height):
      return original["draw_rectangle_gradient_h"](x, y, width, height, left, right)
    rect(x, y, width, height, left, right, left, right)

  def draw_rectangle_rounded(rec, roundness, segments, color):
    if not fast(rec.width, rec.height):
      return original["draw_rectangle_rounded"](rec, roundness, segments, color)
    points = rounded_outline(rec.x, rec.y, rec.width, rec.height, roundness, segments)
    rl.cpu.target_raylib()
    rl.cpu.polygon(points, np.full(len(points), packed(color), np.uint32))

  def draw_rectangle_lines_ex(rec, thickness, color):
    x, y, width, height = rec.x, rec.y, rec.width, rec.height
    thickness = min(thickness, width / 2, height / 2)
    if not fast(width, thickness):
      return original["draw_rectangle_lines_ex"](rec, thickness, color)
    for side in ((x, y, width, thickness), (x, y + height - thickness, width, thickness),
                 (x, y + thickness, thickness, height - 2 * thickness), (x + width - thickness, y + thickness, thickness, height - 2 * thickness)):
      if side[2] > 0 and side[3] > 0:
        rect(*side, color, color, color, color)

  def begin_blend_mode(mode):
    blend.append(mode)
    original["begin_blend_mode"](mode)

  def end_blend_mode():
    if blend:
      blend.pop()
    original["end_blend_mode"]()

  for function in (draw_rectangle, draw_rectangle_rec, draw_rectangle_gradient_v, draw_rectangle_gradient_h,
                   draw_rectangle_rounded, draw_rectangle_lines_ex, begin_blend_mode, end_blend_mode):
    setattr(rl, function.__name__, function)
