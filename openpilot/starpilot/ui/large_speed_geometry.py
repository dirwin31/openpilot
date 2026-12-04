"""Speed group geometry shared by rendering, input and layout metadata."""

import math

WIDTH = 488
CARD_HEIGHT = 276
CARD_HEIGHT_LEGACY = 252
HORIZONTAL_MAX_WIDTH = 216
HORIZONTAL_LIMIT_WIDTH = 272
HORIZONTAL_DIVIDER_X = 216
VERTICAL_WIDTH = 256
VERTICAL_CARD_HEIGHT = 456
VERTICAL_MAX_HEIGHT = 204
VERTICAL_LIMIT_HEIGHT = 276
VERTICAL_DIVIDER_Y = 196
CRUISE_SIZES = {'horizontal': (WIDTH, CARD_HEIGHT), 'vertical': (VERTICAL_WIDTH, VERTICAL_CARD_HEIGHT)}
CRUISE_SCALE_RANGE = (50, 150, 100)
CRUISE_OPACITY_RANGE = (0, 100, 0)
# The compact display's physical size at 402.5 PPI, enlarged 1.3x: the windshield-mounted screen is
# read at arm's length, and this puts the numbers near 27 arcmin at 70 cm (ISO 15008 recommends 20).
PHYSICAL_SCALE = math.hypot(2160, 1080) / 6 / 300
LARGE_SIGN_SCALE = PHYSICAL_SCALE * 1.3
SIGN_WIDTH, SIGN_HEIGHT = 128, 144
GAP = 8
SOURCE_ROW_HEIGHT = 76
PADDING = 24

LIMIT_RECTS = {'large': (88 + HORIZONTAL_DIVIDER_X, 75, HORIZONTAL_LIMIT_WIDTH, CARD_HEIGHT),
               'compact': (314, 10, SIGN_WIDTH, SIGN_HEIGHT)}
# The Horizon speed group draws the sign beside the current speed at its pre-card size.
HORIZON_LIMIT_RECT = (318, 75, math.ceil(SIGN_WIDTH * LARGE_SIGN_SCALE), math.ceil(SIGN_HEIGHT * LARGE_SIGN_SCALE))

CONFIRMATION_SCALE = {'large': LARGE_SIGN_SCALE, 'compact': 1.0}
# Open-prompt buttons are sized for fingers, which do not change with viewing distance.
PROMPT_SCALE = {'large': PHYSICAL_SCALE, 'compact': 1.0}
CONFIRMATION_HEIGHT = {'large': 168, 'compact': 152}
CONFIRMATION_HEADER = 40
CONFIRMATION_BUTTON = {'large': 180, 'compact': 150}
CONFIRMATION_GAP = 12
CONFIRMATION_PADDING = 8
COMPACT_PADDING = 3


def scaled_dim(value: float, scale: float) -> int:
  """Round half up so Python bounds match Galaxy's Math.round."""
  return math.floor(value * scale + .5)


def valid_cruise_scale(placement: dict) -> bool:
  return type(placement.get('scale')) is int and CRUISE_SCALE_RANGE[0] <= placement['scale'] <= CRUISE_SCALE_RANGE[1]


def horizon_confirmation_bounds(x, y, *, opened=False):
  """The Horizon group's notice and open prompt, which keep the sign's pre-card proportions."""
  scale = CONFIRMATION_SCALE['large']
  width = 2 * CONFIRMATION_PADDING + 2 * CONFIRMATION_BUTTON['large'] + CONFIRMATION_GAP if opened else 240
  # Starts where the sign's tap area does, clear of a three-digit SET.
  left, top = x + 218, y - 12
  # The notice keeps its original spacing below a number on SET's row; its box is transparent.
  height = CONFIRMATION_HEIGHT['large'] if opened else 184
  return left, top, left + width * (PROMPT_SCALE if opened else CONFIRMATION_SCALE)['large'], top + height * scale


def horizon_confirmation_buttons(bounds):
  left, top, _, bottom = bounds
  scale = PROMPT_SCALE['large']
  return tuple((left + (CONFIRMATION_PADDING + x) * scale, top + CONFIRMATION_HEADER * CONFIRMATION_SCALE['large'],
                left + (CONFIRMATION_PADDING + x + CONFIRMATION_BUTTON['large']) * scale, bottom)
               for x in (0, CONFIRMATION_BUTTON['large'] + CONFIRMATION_GAP))


def cruise_style(placement: dict | None) -> str:
  return 'vertical' if (placement or {}).get('size') == 'vertical' else 'horizontal'


def cruise_scale(placement: dict | None) -> float:
  return placement['scale'] / 100 if placement and valid_cruise_scale(placement) else 1.


def cruise_opacity(placement: dict | None) -> int:
  opacity = (placement or {}).get('opacity')
  return opacity if type(opacity) is int and 0 <= opacity <= 100 else CRUISE_OPACITY_RANGE[2]


def sources_extent(document: dict) -> int:
  """Unscaled extra height the cruise widget takes for speed-limit sources."""
  if document.get('speedSources') is not True:
    return 0
  return SOURCE_ROW_HEIGHT + (GAP if document.get('speedSourcesCard') is True else 0)


def migrate_legacy_cruise(placement: dict, bounds: dict, *, lift: bool) -> None:
  """Fill style, scale and opacity on an older cruise placement; lift moves a card at the old bottom edge up to fit."""
  placement.setdefault('size', 'horizontal')
  placement.setdefault('scale', CRUISE_SCALE_RANGE[2])
  placement.setdefault('opacity', CRUISE_OPACITY_RANGE[2])
  y, bottom = placement.get('y'), bounds['y'] + bounds['height']
  if lift and type(y) in (int, float) and math.isfinite(y) and bottom - CARD_HEIGHT < y <= bottom - CARD_HEIGHT_LEGACY:
    placement['y'] = bottom - CARD_HEIGHT


def cruise_size(placement: dict | None = None, document: dict | None = None) -> tuple[int, int]:
  """Scaled (width, height) of the large cruise widget, including sources if shown."""
  base_w, base_h = CRUISE_SIZES[cruise_style(placement)]
  extra = sources_extent(document) if document is not None else 0
  s = cruise_scale(placement)
  return scaled_dim(base_w, s), scaled_dim(base_h + extra, s)


def card_dimensions(mode: str, placement: dict | None = None) -> tuple[float, float]:
  """Scaled (width, height) for the active cruise/limit display mode."""
  style = cruise_style(placement)
  s = cruise_scale(placement)
  if style == 'vertical':
    w = VERTICAL_WIDTH
    h = VERTICAL_CARD_HEIGHT if mode == 'split' else VERTICAL_LIMIT_HEIGHT if mode == 'limit_only' else VERTICAL_MAX_HEIGHT
  else:
    w = WIDTH if mode == 'split' else HORIZONTAL_LIMIT_WIDTH if mode == 'limit_only' else HORIZONTAL_MAX_WIDTH
    h = CARD_HEIGHT
  return w * s, h * s


def large_sign_rect(x: float, y: float, *, placement: dict | None = None, show_max: bool = True) -> tuple[float, float, float, float]:
  """Bounds of the sign or closed confirmation notice inside the large cruise card."""
  s = cruise_scale(placement)
  if cruise_style(placement) == 'vertical':
    if show_max:
      return x, y + VERTICAL_DIVIDER_Y * s, x + VERTICAL_WIDTH * s, y + VERTICAL_CARD_HEIGHT * s
    return x, y, x + VERTICAL_WIDTH * s, y + VERTICAL_LIMIT_HEIGHT * s
  if show_max:
    return x + HORIZONTAL_DIVIDER_X * s, y, x + WIDTH * s, y + CARD_HEIGHT * s
  return x, y, x + HORIZONTAL_LIMIT_WIDTH * s, y + CARD_HEIGHT * s


def confirmation_bounds(profile, x, y, *, opened=False, placement=None, show_max=True):
  if str(profile) == 'compact':
    # Compact anchors the notice and open prompt to its sign.
    scale = CONFIRMATION_SCALE[profile]
    width = 2 * COMPACT_PADDING + 2 * CONFIRMATION_BUTTON[profile] + CONFIRMATION_GAP if opened else 240
    left = x - 162 if opened else x - 100
    top = y - 8
    height = CONFIRMATION_HEIGHT[profile] if opened else 159
    return left, top, left + width * (PROMPT_SCALE if opened else CONFIRMATION_SCALE)[profile], top + height * scale
  if not opened:
    return large_sign_rect(x, y, placement=placement, show_max=show_max)
  s = cruise_scale(placement)
  if cruise_style(placement) == 'horizontal' and show_max:
    return x, y, x + WIDTH * s, y + CARD_HEIGHT * s
  return large_sign_rect(x, y, placement=placement, show_max=show_max)


def confirmation_buttons(profile, bounds, *, placement=None, show_max=True):
  left, top, _, bottom = bounds
  if str(profile) == 'compact':
    scale = PROMPT_SCALE[profile]
    return tuple((left + (COMPACT_PADDING + x) * scale, top + CONFIRMATION_HEADER * CONFIRMATION_SCALE[profile],
                  left + (COMPACT_PADDING + x + CONFIRMATION_BUTTON[profile]) * scale, bottom)
                 for x in (0, CONFIRMATION_BUTTON[profile] + CONFIRMATION_GAP))
  s = cruise_scale(placement)
  if cruise_style(placement) == 'vertical':
    if show_max:
      return ((left + 18 * s, top + 44 * s, left + 238 * s, top + 138 * s),
              (left + 18 * s, top + 150 * s, left + 238 * s, top + 244 * s))
    return ((left + 16 * s, top + 56 * s, left + 240 * s, top + 150 * s),
            (left + 16 * s, top + 162 * s, left + 240 * s, top + 256 * s))
  if show_max:
    return ((left + 18 * s, top + 74 * s, left + 236 * s, top + 254 * s),
            (left + 252 * s, top + 74 * s, left + 470 * s, top + 254 * s))
  return ((left + 16 * s, top + 56 * s, left + 256 * s, top + 150 * s),
          (left + 16 * s, top + 162 * s, left + 256 * s, top + 256 * s))


def confirmation_footprint(profile, placement=None):
  if str(profile) == 'compact':
    left, top, right, bottom = confirmation_bounds(profile, 0, 0, opened=True)
    # The notice is taller than the open buttons on Compact.
    bottom = max(bottom, confirmation_bounds(profile, 0, 0)[3])
    return {'x': left, 'y': top, 'width': right - left, 'height': bottom - top}
  width, height = cruise_size(placement)
  return {'x': 0, 'y': 0, 'width': width, 'height': height}
