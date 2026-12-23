"""The comma 3/3X Big layout used while a phone screen fills one half of the screen behind it.

Saved beside the phone screen settings, in pixels of the whole 2160 x 1080 screen; widgets may sit over the phone.
"""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path

from openpilot.starpilot.system.phone_projection import settings as projection_settings
from openpilot.starpilot.ui.narrow_layout import arrange_narrow
from openpilot.starpilot.ui.onroad_customization import (
  PROFILES, ROAD_BASE_WIDTH, TOUCH_WIDGETS, customization_metadata, default_document, validate_document, widget_anchor_shift, widget_bounds, widget_size,
)

WIDTH, HEIGHT = 2160, 1080
HALF = WIDTH // 2
MAX_BYTES = 12288
DOCUMENT_KEY = 'comma_layout'
FILE_NAME = 'layout.json'
SOURCE_KEYS = ('speedSources', 'speedSourcesCard', 'driveRender')


class LayoutSource:
  """Path adapter for read_saved/commit_exact."""
  def __init__(self, root: Path = projection_settings.ROOT):
    self.path = Path(root) / FILE_NAME

  def get_param_path(self, key):
    if key != DOCUMENT_KEY:
      raise ValueError('Unknown phone screen layout')
    return str(self.path)

  def prepare(self):
    self.path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)


def comma_x(side: str) -> int:
  """Left edge of the comma half for the phone on side."""
  return HALF if side == 'left' else 0


def phone_rect(side: str) -> dict:
  return {'x': HALF - comma_x(side), 'y': 0, 'width': HALF, 'height': HEIGHT}


def _shift(key: str, document: dict | None = None) -> float:
  # The speed cluster stays at the left edge unless it is centered, as the Big layout's checks place it.
  return widget_anchor_shift(document or {}, key) * (WIDTH - ROAD_BASE_WIDTH)


def _size(key: str, placed: dict) -> tuple[float, float]:
  return widget_size({'layouts': {'large': {key: placed}}}, 'large', key)


def anchored(layout: dict, direction: int = 1) -> dict:
  """Screen pixels to the Big layout's anchored positions (direction=-1 goes back)."""
  return {key: {**placed, 'x': placed['x'] - direction * _shift(key)} for key, placed in layout.items()}


def _placements(layout) -> bool:
  return type(layout) is dict and all(key in PROFILES['large']['widgets'] and type(placed) is dict and
                                      type(placed.get('x')) in (int, float) for key, placed in layout.items())


def defaults(side: str = 'right') -> dict:
  """The Big layout arranged inside the comma half for the phone on side."""
  document = default_document()
  layout = copy.deepcopy(document['layouts']['large'])
  for key, placed in layout.items():
    placed['x'] += widget_anchor_shift(document, key) * (HALF - ROAD_BASE_WIDTH)

  def boxed(key):
    box = PROFILES['large']['widgets'][key].get('box')
    return box and {**box, 'maxWidth': min(box['maxWidth'], HALF - 60), 'maxHeight': min(box['maxHeight'], HEIGHT - 60), 'aspect': 4 / 3}
  arrange_narrow(layout, _size, HALF, HEIGHT, boxed)
  torque = layout['torque_bar']
  torque['x'] = round((HALF - _size('torque_bar', torque)[0]) / 2)
  return shifted(layout, comma_x(side))


def shifted(layout: dict, dx) -> dict:
  """Every widget moved dx (or dx(key, width, placed)), kept inside its Big-layout bounds and the screen."""
  result = {}
  for key, placed in layout.items():
    width, bounds = _size(key, placed)[0], widget_bounds('large', key)
    low, high = max(0, bounds['x'] + _shift(key)), min(WIDTH, bounds['x'] + bounds['width'] + _shift(key)) - width
    step = dx(key, width, placed) if callable(dx) else dx
    result[key] = {**placed, 'x': min(max(placed['x'] + step, low), high)}
  return result


def moved(layout: dict, side: str) -> dict:
  """The layout for the phone moving to side: the halves swap, each widget staying over the half its center was on."""
  old = 'left' if side == 'right' else 'right'
  step = comma_x(side) - comma_x(old)

  def dx(_key, width, placed):
    over_comma = comma_x(old) <= placed['x'] + width / 2 < comma_x(old) + HALF
    return step if over_comma else -step
  return shifted(layout, dx)


def metadata(side: str = 'right') -> dict:
  """Editor metadata: the Big profile over the whole screen, with no anchoring and the phone half as a backdrop."""
  result = customization_metadata()
  profile = result['profiles']['large']
  placements = defaults(side)
  profile.update(label='Big UI over a phone', width=WIDTH, height=HEIGHT,
                 bounds={'x': 30, 'y': 30, 'width': WIDTH - 60, 'height': HEIGHT - 60})
  profile.pop('quickSelectShelves', None)
  for key, widget in profile['widgets'].items():
    for field in ('bounds', 'anchorShift', 'expandable'):
      widget.pop(field, None)
    if widget.get('box'):
      widget['box'] = {**widget['box'], 'maxWidth': min(widget['box']['maxWidth'], HALF - 60),
                       'maxHeight': min(widget['box']['maxHeight'], HEIGHT - 60)}
    widget['default'] = {**widget['default'], **{axis: placements[key][axis] for axis in ('x', 'y', 'width', 'height') if axis in placements[key]}}
  profile['widgets']['torque_bar']['bounds'] = {'x': 0, 'y': 30, 'width': WIDTH, 'height': HEIGHT - 60}
  result['profiles'] = {'large': profile}
  result['split'] = True
  return result


def validate(layout, order=None, base: dict | None = None) -> tuple[dict, list | None]:
  """(layout, layer order) checked like the Big layout with base's speed-limit sources, and inside the screen."""
  document = default_document()
  document.update({key: base[key] for key in SOURCE_KEYS if base and key in base})
  document['layouts']['large'] = anchored(layout) if _placements(layout) else layout
  if order is not None:
    document['widgetOrder'] = {'large': order}
  result = validate_document(document)
  checked = anchored(result['layouts']['large'], -1)
  for key, placed in checked.items():
    w, h = widget_size(result, 'large', key)  # the cruise card's size already includes the sources
    if not (0 <= placed['x'] and placed['x'] + w <= WIDTH and 0 <= placed['y'] and placed['y'] + h <= HEIGHT):
      raise ValueError('Widget outside the screen')
  return checked, result.get('widgetOrder', {}).get('large')


def encode(layout: dict, order: list | None) -> bytes:
  return json.dumps({'version': 2, 'layout': layout, **({'widgetOrder': order} if order else {})},
                    separators=(',', ':'), allow_nan=False).encode()


def decode(raw, base: dict | None = None, side: str = 'right') -> tuple[dict, list | None]:
  value = json.loads(raw)
  if type(value) is not dict or value.get('version') not in (1, 2) or not set(value) <= {'version', 'layout', 'widgetOrder'}:
    raise ValueError('Invalid phone screen layout')
  layout = value.get('layout')
  if value['version'] == 1 and _placements(layout):
    layout = shifted(layout, comma_x(side))  # saved in pixels of the comma half
  return validate(layout, value.get('widgetOrder'), base)


def checked_defaults(base: dict | None = None, side: str = 'right') -> tuple[dict, list | None]:
  try:
    layout = defaults(side)
    if base and base.get('driveRender') is True:
      layout['road_camera']['display'] = 'birds_eye'
    return validate(layout, None, base)
  except ValueError:
    return defaults(side), None


def customization(document: dict, layout: dict, order: list | None, side: str = 'right') -> dict:
  """The full Big document with the split arrangement for the onroad view drawn in the comma half."""
  local = {key: {**placed, 'x': placed['x'] - comma_x(side) - widget_anchor_shift(document, key) * (HALF - ROAD_BASE_WIDTH)}
           for key, placed in layout.items()}
  result = {**document, 'layouts': {**document['layouts'], 'large': local}}
  if order:
    result['widgetOrder'] = {**document.get('widgetOrder', {}), 'large': order}
  return result


def gesture_at(layout: dict, x: float, y: float) -> bool:
  """A widget with a gesture handler is at screen point (x, y); it takes the touch before a phone under it."""
  for key in TOUCH_WIDGETS:
    placed = layout.get(key)
    if placed is not None and placed.get('enabled'):
      width, height = _size(key, placed)
      if placed['x'] <= x < placed['x'] + width and placed['y'] <= y < placed['y'] + height:
        return True
  return False


def move_saved(source: LayoutSource, base: dict | None, side: str) -> bool:
  """Move the saved layout with the phone to side; an unsaved, unreadable or unplaceable layout is left alone."""
  from openpilot.starpilot.saved_document import commit_exact
  from openpilot.starpilot.saved_source import read_saved
  raw, readable = read_saved(source, DOCUMENT_KEY, MAX_BYTES)
  if not readable or raw is None:
    return False
  try:
    layout, order = decode(raw, base, 'left' if side == 'right' else 'right')
    layout, order = validate(moved(layout, side), order, base)
  except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
    return False
  result = commit_exact(source, key=DOCUMENT_KEY, max_bytes=MAX_BYTES, raw=encode(layout, order), expected=raw,
                        authorized=lambda: True, temp_prefix='.phone-layout-')
  return bool(result.committed and result.verified)


class LayoutCache:
  """Rereads the saved split layout at most once a second, only when the file or the sources setting changed."""
  CHECK_SECONDS = 1.0

  def __init__(self, root: Path = projection_settings.ROOT):
    self.path = Path(root) / FILE_NAME
    self._checked = 0.0
    self._stamp = None
    self._value: tuple[dict, list | None] | None = None
    self._sources: tuple | None = None
    self._base: dict | None = None
    self._side = 'right'

  def get(self, base: dict | None = None, side: str = 'right') -> tuple[dict, list | None]:
    now = time.monotonic()
    sources = (side, *(base.get(key) for key in SOURCE_KEYS)) if base else (side,)
    if sources != self._sources:
      self._sources, self._base, self._side, self._value = sources, base, side, None
    if self._value is None or now - self._checked >= self.CHECK_SECONDS:
      self._checked = now
      try:
        info = os.stat(self.path)
        stamp = info.st_ino, info.st_size, info.st_mtime_ns
      except OSError:
        stamp = None
      if stamp != self._stamp or self._value is None:
        self._stamp = stamp
        self._value = self._read() if stamp is not None else checked_defaults(self._base, self._side)
    return self._value

  @property
  def layout(self) -> dict | None:
    """The arrangement from the last get(), without rereading."""
    return self._value[0] if self._value is not None else None

  def _read(self) -> tuple[dict, list | None]:
    try:
      if self.path.stat().st_size > MAX_BYTES:
        raise ValueError('Phone screen layout too large')
      return decode(self.path.read_bytes(), self._base, self._side)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
      return checked_defaults(self._base, self._side)
