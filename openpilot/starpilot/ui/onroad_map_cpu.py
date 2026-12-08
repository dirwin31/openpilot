"""The map widget on Raylib's software renderer, built from NumPy buffers instead of render textures.

The GPU map redraws its heading-up picture every frame from a big north-up canvas. Done the same way on the comma's
CPU, that redraw (and reading the textures back to mask them) took over 100 ms a frame while driving. Here the canvas
is rotated once into a picture a little larger than the widget, and while the heading and zoom hold, each frame only
shifts that picture by whole pixels as the car moves. The GPU shader's rounded, feathered, top-faded mask only
changes the pixels near the widget's edges, so only those bands are masked every frame; the middle is copied as is.
The route, the car and the compass are drawn on top, smoothed with OpenCV's antialiased lines.
"""

from __future__ import annotations

import math
from contextlib import contextmanager

import numpy as np

from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.render_target import load_identity, modelview_transform

MARGIN = 48               # output pixels of picture kept on each side, so the car can drift before it is rotated again
TURN_EPSILON_DEG = 0.15   # about a pixel at the widget's edge: smaller turns and zooms reuse the rotated picture
ZOOM_EPSILON = 0.0025
REFINE_AFTER_S = 0.4      # while the map turns or zooms it is resampled nearest; once it settles, smoothly again
SPRITE_SCALE = 4          # the car and compass are drawn this much larger and averaged down, for smooth edges
SUBPIXEL_BITS = 4


def straight(color) -> tuple[int, int, int, int]:
  """A premultiplied color as the straight-alpha color Raylib's CPU triangles blend with."""
  r, g, b, a = (color.r, color.g, color.b, color.a) if hasattr(color, 'r') else color
  if a in (0, 255):
    return r, g, b, a
  return min(255, round(r * 255 / a)), min(255, round(g * 255 / a)), min(255, round(b * 255 / a)), a


def packed(color: tuple[int, int, int, int]) -> int:
  r, g, b, a = color
  return (a << 24) | (b << 16) | (g << 8) | r


@contextmanager
def cpu_target(pixels: np.ndarray):
  """Point Raylib's CPU drawing at pixels (rows top-down) in pixel units, then back at Raylib's framebuffer.

  The CPU target keeps the matrix current when it is set, so it is set after the identity is loaded."""
  height, width = pixels.shape[:2]
  rl.rl_push_matrix()
  try:
    load_identity()
    rl.cpu.target(pixels, width, height, pixels.strides[0])
    yield
  finally:
    rl.cpu.target_raylib()
    rl.rl_pop_matrix()


def blit(pixels: np.ndarray, src: tuple[int, int, int, int], x: int, y: int) -> None:
  """Premultiplied-over copy of src (x, y, width, height in pixels) to x, y in the current CPU target."""
  height, width = pixels.shape[:2]
  sx, sy, sw, sh = src
  if sw <= 0 or sh <= 0:
    return
  rl.cpu.blit(pixels, width, height, pixels.strides[0], False, rl.Rectangle(sx, sy, sw, sh), rl.Rectangle(x, y, sw, sh),
              rl.Vector2(0, 0), 0., rl.WHITE, False)


def smoothstep(t: np.ndarray) -> np.ndarray:
  t = np.clip(t, 0, 1)
  return t * t * (3 - 2 * t)


class Mask:
  """The GPU shader's rounded, feathered, top-faded mask at output size, split into the copied middle and the edge bands.

  Drawn in output pixels; the shape is in widget units, as the shader measures it."""

  def __init__(self, width: int, height: int, units_wide: float, units_high: float):
    self.size = width, height
    y, x = np.ogrid[:height, :width]
    ux, uy = (x + .5) * units_wide / width, (y + .5) * units_high / height
    radius = min(units_wide, units_high) * .09
    feather = max(10., min(units_wide, units_high) * .07)
    dx = np.abs(ux - units_wide / 2) - units_wide / 2 + radius
    dy = np.abs(uy - units_high / 2) - units_high / 2 + radius
    outside = np.hypot(np.maximum(dx, 0), np.maximum(dy, 0)) + np.minimum(np.maximum(dx, dy), 0) - radius
    edge = smoothstep(-outside / feather)
    top = np.broadcast_to(smoothstep(uy / units_high / .22) * .35 + .65, (height, width))
    self.edge = np.rint(edge * 255).astype(np.uint8)
    self.shade = np.rint(top * edge * 255).astype(np.uint8)
    self.rim = (1 - smoothstep(np.abs(outside + feather) / 1.6)) * .14 * top
    # The middle: every pixel there is copied unchanged (shade 255, no rim).
    plain = (self.shade == 255) & (np.rint(self.rim * 255) == 0)
    rows = np.flatnonzero(plain[:, width // 2])
    columns = np.flatnonzero(plain[height // 2])
    top_row, bottom_row = (int(rows[0]), int(rows[-1]) + 1) if len(rows) else (height, height)
    left, right = (int(columns[0]), int(columns[-1]) + 1) if len(columns) else (width, width)
    while left < right and top_row < bottom_row and not plain[top_row:bottom_row, left:right].all():
      left, right, top_row, bottom_row = left + 1, right - 1, top_row + 1, bottom_row - 1
    self.middle = (left, top_row, max(0, right - left), max(0, bottom_row - top_row))
    self.bands = [band for band in ((0, 0, width, top_row), (0, bottom_row, width, height - bottom_row),
                                    (0, top_row, left, bottom_row - top_row), (right, top_row, width - right, bottom_row - top_row))
                  if band[2] > 0 and band[3] > 0]
    self._shade4 = {band: np.ascontiguousarray(np.repeat(self.shade[band[1]:band[1] + band[3], band[0]:band[0] + band[2], None], 4, 2))
                    for band in self.bands}
    self._rims: tuple[int, dict] | None = None

  def rims(self, amount: int) -> dict:
    if self._rims is None or self._rims[0] != amount:
      rims = {}
      for x, y, w, h in self.bands:
        rim = np.rint(self.rim[y:y + h, x:x + w] * amount).astype(np.uint8)
        rims[(x, y, w, h)] = np.ascontiguousarray(np.repeat(rim[..., None], 4, 2))
      self._rims = amount, rims
    return self._rims[1]

  def band(self, picture: np.ndarray, band: tuple[int, int, int, int], amount: int) -> np.ndarray:
    """picture's pixels in band (picture is the widget-sized view), masked as the shader masks the map."""
    import cv2
    x, y, w, h = band
    out = cv2.multiply(np.ascontiguousarray(picture[y:y + h, x:x + w]), self._shade4[band], scale=1 / 255)
    return cv2.add(out, self.rims(amount)[band])

  def fade_edges(self, pixels: np.ndarray, x: int, y: int) -> None:
    """Feather pixels (placed at x, y in the widget) at the widget's soft edge, as the shader feathers the route."""
    import cv2
    height, width = pixels.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(self.size[0], x + width), min(self.size[1], y + height)
    if x0 >= x1 or y0 >= y1:
      pixels[:] = 0
      return
    region = pixels[y0 - y:y1 - y, x0 - x:x1 - x]
    edge = self.edge[y0:y1, x0:x1]
    if edge.min() < 255:
      region[:] = cv2.multiply(region, np.repeat(edge[..., None], 4, 2), scale=1 / 255)
    if (y0, x0, y1, x1) != (y, x, y + height, x + width):
      keep = region.copy()
      pixels[:] = 0
      pixels[y0 - y:y1 - y, x0 - x:x1 - x] = keep


def draw_canvas(side: int, layers, background: tuple[int, int, int, int]) -> np.ndarray:
  """The north-up road canvas over the glass color, rows top-down and premultiplied."""
  canvas = np.empty((side, side, 4), np.uint8)
  canvas[:] = background
  with cpu_target(canvas):
    for color, strip in layers:
      points = np.ascontiguousarray(strip, np.float32).reshape(-1, 2)
      if len(points) >= 3:
        rl.cpu.triangles(points, np.full(len(points), packed(straight(color)), np.uint32), rl.cpu.TRIANGLE_STRIP)
  return canvas


def paste_tile(canvas: np.ndarray, tile: np.ndarray, x: float, y: float, size: float) -> None:
  """A premultiplied Google tile scaled to size canvas pixels at x, y (a pixel of overlap hides the seams)."""
  import cv2
  side = round(size)
  if side <= 0:
    return
  left, top = round(x), round(y)
  height, width = canvas.shape[:2]
  if left >= width or top >= height or left + side <= 0 or top + side <= 0:
    return
  interpolation = cv2.INTER_AREA if side < tile.shape[1] else cv2.INTER_LINEAR
  scaled = cv2.resize(tile, (side, side), interpolation=interpolation)
  with cpu_target(canvas):
    blit(scaled, (0, 0, side, side), left, top)


def circle_points(cx: float, cy: float, radius: float) -> np.ndarray:
  segments = max(36, math.ceil(2 * math.pi * radius / 4))
  angles = np.linspace(0, 2 * math.pi, segments, endpoint=False)
  return np.stack([cx + radius * np.cos(angles), cy + radius * np.sin(angles)], 1)


def over(dst: np.ndarray, src: np.ndarray) -> None:
  """Premultiplied src over dst, in place (small sprites only)."""
  alpha = src[..., 3:4].astype(np.uint16)
  dst[:] = np.minimum(src + (dst.astype(np.uint16) * (255 - alpha) + 127) // 255, 255).astype(np.uint8)


def sprite(size: int, shapes) -> np.ndarray:
  """Premultiplied shapes [(color rgba premultiplied, polygon points in sprite pixels)], drawn large and averaged down."""
  import cv2
  big = size * SPRITE_SCALE
  out = np.zeros((big, big, 4), np.uint8)
  for color, points in shapes:
    layer = np.zeros((big, big), np.uint8)
    cv2.fillPoly(layer, [np.rint(np.asarray(points) * SPRITE_SCALE * (1 << SUBPIXEL_BITS)).astype(np.int32)], 255,
                 cv2.LINE_AA, SUBPIXEL_BITS)
    shape = (layer[..., None].astype(np.uint16) * np.array(color, np.uint16) + 127) // 255
    over(out, shape.astype(np.uint8))
  return np.ascontiguousarray(cv2.resize(out, (size, size), interpolation=cv2.INTER_AREA))


class CpuMap:
  """Composes the map widget straight into the frame from the overlay's canvas and pose."""

  def __init__(self, glass: tuple[int, int, int, int]):
    self.glass = glass
    self.canvas: np.ndarray | None = None
    self.version = 0
    self.pasted: dict = {}
    self._scaled: tuple[tuple, np.ndarray] | None = None
    self._picture: np.ndarray | None = None
    self._picture_key: tuple | None = None
    self._picture_pose: tuple | None = None
    self._serial = 0
    self._smooth = True
    self._changed_at = -math.inf
    self._mask: tuple[tuple, Mask] | None = None
    self._bands: tuple[tuple, list] | None = None
    self._plain: tuple[tuple, np.ndarray] | None = None
    self._route: np.ndarray | None = None
    self._route_drawn: tuple[int, int, int, int] | None = None
    self._route_key: tuple | None = None
    self._puck: tuple[tuple, np.ndarray] | None = None
    self._compass: tuple[tuple, np.ndarray] | None = None

  # ---- canvas

  def build(self, side: int, layers) -> None:
    self.canvas = draw_canvas(side, layers, self.glass)
    self.pasted = {}
    self.version += 1

  def paste(self, request, textures, px_per_unit: float, data_zoom: int) -> int:
    """Paste Google tiles not yet on this canvas; the count of tiles it shows."""
    if self.canvas is None:
      return 0
    changed = False
    for key, tile in textures.items():
      if self.pasted.get(key) is tile:
        continue
      scale = 2.0 ** (data_zoom - key.z)
      x = (key.x * scale - request.center[0]) * px_per_unit + request.side / 2
      y = (key.y * scale - request.center[1]) * px_per_unit + request.side / 2
      paste_tile(self.canvas, tile, x, y, scale * px_per_unit + 1.0)
      self.pasted[key] = tile
      changed = True
    if changed:
      self.version += 1
    return len(textures)

  def close(self) -> None:
    self.canvas = self._picture = self._scaled = self._route = None
    self.pasted = {}

  # ---- frame

  def _faded_canvas(self, amount: int) -> np.ndarray:
    """The canvas with the map opacity applied (the route and car are not faded)."""
    import cv2
    assert self.canvas is not None
    key = (self.version, amount)
    if self._scaled is None or self._scaled[0] != key:
      canvas = self.canvas if amount == 255 else cv2.convertScaleAbs(self.canvas, alpha=amount / 255)
      self._scaled = key, canvas
    return self._scaled[1]

  def _place(self, transform: np.ndarray, size: tuple[int, int], amount: int, now: float, steady: bool) -> None:
    """Rotate the canvas into the picture (the widget plus MARGIN on each side) for this transform."""
    import cv2
    width, height = size
    canvas = self._faded_canvas(amount)
    matrix = transform.copy()
    matrix[:, 2] += MARGIN
    glass = tuple(round(channel * amount / 255) for channel in self.glass)
    flags = cv2.INTER_LINEAR if steady else cv2.INTER_NEAREST
    self._picture = cv2.warpAffine(canvas, matrix, (width + 2 * MARGIN, height + 2 * MARGIN), flags=flags,
                                   borderMode=cv2.BORDER_CONSTANT, borderValue=glass)
    self._smooth = steady
    self._serial += 1

  def draw(self, overlay, rect, opacity: float, now: float) -> None:
    from openpilot.starpilot.navigation.road_tiles import meters_per_tile
    scale_x, scale_y, offset_x, offset_y = modelview_transform()
    if scale_x <= 0 or scale_y <= 0:
      return
    left, top = math.floor(rect.x * scale_x + offset_x), math.floor(rect.y * scale_y + offset_y)
    width, height = round(rect.width * scale_x), round(rect.height * scale_y)
    if width < 4 or height < 4:
      return
    if overlay._widget_size is None:
      return
    units_wide, units_high = overlay._widget_size
    amount = round(max(0., min(1., opacity)) * 255)
    mask_key = (width, height, units_wide, units_high)
    if self._mask is None or self._mask[0] != mask_key:
      self._mask = mask_key, Mask(width, height, units_wide, units_high)
      self._bands = None
    mask = self._mask[1]
    sx, sy = width / units_wide, height / units_high
    request = overlay._canvas_request
    visible = self.canvas is not None and request is not None and overlay._world is not None and self.canvas.shape[0] == request.side

    if visible:
      side = request.side
      px_per_unit = meters_per_tile(overlay._latitude) / request.m_per_px
      zoom = request.m_per_px / overlay._m_per_px / request.supersample
      car = np.array(((overlay._world[0] - request.center[0]) * px_per_unit * request.supersample + side / 2,
                      (overlay._world[1] - request.center[1]) * px_per_unit * request.supersample + side / 2))
      angle = math.radians(-overlay._bearing)
      rotation = np.array(((math.cos(angle), -math.sin(angle)), (math.sin(angle), math.cos(angle))))
      linear = np.diag((sx, sy)) @ rotation * zoom
      anchor = np.array((units_wide / 2 * sx, units_high * overlay_anchor() * sy))
      transform = np.hstack((linear, (anchor - linear @ car)[:, None]))

      key = (self.version, width, height, amount)
      pose = self._picture_pose
      turned = pose is None or abs((overlay._bearing - pose[0] + 180) % 360 - 180) > TURN_EPSILON_DEG or \
        abs(zoom / pose[1] - 1) > ZOOM_EPSILON
      if turned:
        self._changed_at = now
      steady = now - self._changed_at >= REFINE_AFTER_S
      shift = None
      if not turned and self._picture_key == key and pose is not None:
        moved = pose[3] @ (car - pose[2])
        shift = (round(MARGIN + moved[0]), round(MARGIN + moved[1]))
        if not (0 <= shift[0] <= 2 * MARGIN and 0 <= shift[1] <= 2 * MARGIN) or (steady and not self._smooth):
          shift = None
      if shift is None:
        self._place(transform, (width, height), amount, now, steady)
        self._picture_key, self._picture_pose = key, (overlay._bearing, zoom, car, linear)
        shift = (MARGIN, MARGIN)
      picture = self._picture
      assert picture is not None
      x0, y0 = shift
      view = picture[y0:y0 + height, x0:x0 + width]
      source, origin = picture, (x0, y0)
      bands_key = ('picture', self._serial, x0, y0, amount, mask_key)
    else:
      plain_key = (width, height, amount)
      if self._plain is None or self._plain[0] != plain_key:
        plain = np.empty((height, width, 4), np.uint8)
        plain[:] = tuple(round(channel * amount / 255) for channel in self.glass)
        self._plain = plain_key, plain
      view = source = self._plain[1]
      origin = (0, 0)
      bands_key = ('plain', plain_key, mask_key)

    if self._bands is None or self._bands[0] != bands_key:
      self._bands = bands_key, [(band, mask.band(view, band, amount)) for band in mask.bands]
    rl.rl_push_matrix()
    try:
      load_identity()
      rl.cpu.target_raylib()  # after the identity: Raylib's CPU target takes the matrix current when it is set
      mx, my, mw, mh = mask.middle
      blit(source, (origin[0] + mx, origin[1] + my, mw, mh), left + mx, top + my)
      for (bx, by, _, _), pixels in self._bands[1]:
        blit(pixels, (0, 0, pixels.shape[1], pixels.shape[0]), left + bx, top + by)
      if visible:
        self._draw_route(overlay, transform, mask, (width, height), (left, top), (sx, sy, zoom))
        if overlay.status == "live":
          puck = self._puck_sprite(sx)
          size = puck.shape[0]
          blit(puck, (0, 0, size, size), left + round(anchor[0] - size / 2), top + round(anchor[1] - size / 2))
        self._draw_compass(overlay, mask, (left, top), (units_wide, units_high), (sx, sy))
    finally:
      rl.rl_pop_matrix()

  # ---- guidance

  def _draw_route(self, overlay, transform, mask: Mask, size, origin, scales) -> None:
    import cv2
    route = overlay._software_route()
    if route is None:
      return
    points, offsets, width_scale = route
    width, height = size
    sx, sy, zoom = scales
    key = (id(points), transform.tobytes(), width, height)
    if self._route is None or self._route.shape[:2] != (height, width):
      self._route, self._route_drawn, self._route_key = np.zeros((height, width, 4), np.uint8), None, None
    buffer = self._route
    if key != self._route_key:
      if self._route_drawn is not None:
        x, y, w, h = self._route_drawn
        buffer[y:y + h, x:x + w] = 0
      self._route_drawn = None
      placed = points @ transform[:, :2].T + transform[:, 2]
      runs = [placed[offsets[i]:offsets[i + 1]] for i in range(len(offsets) - 1) if offsets[i + 1] - offsets[i] >= 2]
      scale = (1 << SUBPIXEL_BITS)
      lines = [np.rint(run * scale).astype(np.int32) for run in runs]
      unit = zoom * (sx + sy) / 2
      glow = max(1, round(17.0 * width_scale * unit))
      if lines:
        for color, thickness in (((150, 110, 255, 90), glow), ((178, 150, 255, 255), max(1, round(7.0 * width_scale * unit)))):
          premultiplied = tuple(round(c * color[3] / 255) for c in color[:3]) + (color[3],)
          cv2.polylines(buffer, lines, False, premultiplied, thickness, cv2.LINE_AA, SUBPIXEL_BITS)
        allpoints = np.concatenate(runs)
        pad = glow
        x0 = max(0, math.floor(allpoints[:, 0].min()) - pad)
        y0 = max(0, math.floor(allpoints[:, 1].min()) - pad)
        x1 = min(width, math.ceil(allpoints[:, 0].max()) + pad + 1)
        y1 = min(height, math.ceil(allpoints[:, 1].max()) + pad + 1)
        if x0 < x1 and y0 < y1:
          self._route_drawn = (x0, y0, x1 - x0, y1 - y0)
          region = buffer[y0:y1, x0:x1]
          mask.fade_edges(region, x0, y0)
      self._route_key = key
    if self._route_drawn is not None:
      x, y, w, h = self._route_drawn
      blit(buffer, (x, y, w, h), origin[0] + x, origin[1] + y)

  def _puck_sprite(self, scale: float) -> np.ndarray:
    key = (round(scale, 4),)
    if self._puck is None or self._puck[0] != key:
      size = math.ceil(54 * scale) | 1
      c = size / 2
      points = np.array([(0, -19), (-14, 15), (0, 7), (14, 15)], float)
      outline, body = points * 1.25 * scale + c, points * scale + c
      shapes = [((round(150 * 70 / 255), round(110 * 70 / 255), round(255 * 70 / 255), 70), circle_points(c, c, 26 * scale)),
                ((96, 70, 210, 255), outline[[0, 1, 2]]), ((96, 70, 210, 255), outline[[0, 2, 3]]),
                ((255, 255, 255, 255), body[[0, 1, 2]]), ((255, 255, 255, 255), body[[0, 2, 3]])]
      self._puck = key, sprite(size, shapes)
    return self._puck[1]

  def _draw_compass(self, overlay, mask: Mask, origin, units, scales) -> None:
    units_wide, units_high = units
    sx, sy = scales
    inset = max(22.0, min(units_wide, units_high) * 0.09)
    cx, cy = (units_wide - inset) * sx, inset * sy
    scale = (sx + sy) / 2
    size = math.ceil(30 * scale) | 1
    x, y = round(cx - size / 2), round(cy - size / 2)
    key = (round(overlay._bearing, 1), round(scale, 4), x, y, mask.size)
    if self._compass is None or self._compass[0] != key:
      c = size / 2
      angle = math.radians(-overlay._bearing)

      def point(r, a):
        return (c + r * scale * math.sin(angle + a), c - r * scale * math.cos(angle + a))
      shapes = [((round(8 * 170 / 255), round(12 * 170 / 255), round(20 * 170 / 255), 170), circle_points(c, c, 13 * scale)),
                ((255, 110, 96, 255), [point(10, 0), point(5, -2.3), point(5, 2.3)]),
                ((round(210 * 200 / 255), round(214 * 200 / 255), round(224 * 200 / 255), 200),
                 [point(10, math.pi), point(5, math.pi + 2.3), point(5, math.pi - 2.3)])]
      pixels = sprite(size, shapes)
      mask.fade_edges(pixels, x, y)
      self._compass = key, pixels
    pixels = self._compass[1]
    blit(pixels, (0, 0, size, size), origin[0] + x, origin[1] + y)


def overlay_anchor() -> float:
  from openpilot.starpilot.ui.onroad_map import CAR_ANCHOR
  return CAR_ANCHOR
