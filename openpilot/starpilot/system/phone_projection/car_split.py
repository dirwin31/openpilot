"""The StarPort car screen split: the phone fills one half of the car canvas behind the layout, the comma view the other."""
from __future__ import annotations

import math
from dataclasses import dataclass

from openpilot.starpilot.system.phone_projection import ipc, settings as projection_settings
from openpilot.starpilot.system.phone_projection.layout import Rect


RELOAD_PHONE_LAYOUT = 4  # Renderer exit status for a user-requested layout change.


@dataclass(frozen=True)
class CarSplit:
  comma: Rect   # logical canvas units, the comma view's viewport
  phone: Rect   # output pixels in the visible-size target, on even pixels of the car frame
  width: float  # logical canvas
  height: float
  scale: float = 1.0
  left: float = 0.0
  top: float = 0.0
  side: str = 'right'

  @property
  def viewport(self) -> tuple[int, int]:
    return int(round(self.comma.width)), int(round(self.comma.height))

  @property
  def target(self) -> tuple[int, int]:
    return int(self.phone.width), int(self.phone.height)

  def route(self, events, phone, claims=lambda x, y: False) -> list:
    """Touches normalized over the car canvas, renormalized for the comma view.

    claims(x, y) in comma view units is a gesture widget there: it takes a touch before the phone under it. The phone
    keeps every touch it was given at down; the comma view gets the rest that start in its part or on such a widget.
    """
    routed = []
    for event in events:
      x, y = event.x * self.width, event.y * self.height
      local_x, local_y = x - self.comma.x, y - self.comma.y
      claimed = event.kind == "down" and claims(local_x, local_y)
      if not claimed and phone.touch(event.kind, 0, self.left + x * self.scale, self.top + y * self.scale):
        continue
      if event.kind == "cancel":
        routed.append(event)
        continue
      if event.kind == "down" and not claimed and not self.comma.contains(x, y):
        continue
      routed.append(type(event)(event.kind, local_x / self.comma.width, local_y / self.comma.height))
    return routed


def car_layout(geometry, side: str, origin: tuple[int, int] = (0, 0)) -> CarSplit:
  """Phone half in exact output pixels (even in the car frame, same size for either side); the comma gets the rest."""
  scale = geometry.scale
  width, height = geometry.logical_width * scale, geometry.logical_height * scale
  left, top = (geometry.width - width) / 2, (geometry.height - height) / 2
  ox, oy = origin

  def up(v: float, o: int) -> int:
    return math.ceil((v + o) / 2 - 1e-6) * 2 - o

  def down(v: float, o: int) -> int:
    return math.floor((v + o) / 2 + 1e-6) * 2 - o

  y0, y1 = up(top, oy), down(top + height, oy)
  phone_w = int(width / 2) // 2 * 2
  if side == "left":
    x0 = up(left, ox)
    comma_x = (x0 + phone_w - left) / scale
    comma = Rect(comma_x, 0, geometry.logical_width - comma_x, geometry.logical_height)
  else:
    x0 = down(left + width, ox) - phone_w
    comma = Rect(0, 0, (x0 - left) / scale, geometry.logical_height)
  return CarSplit(comma, Rect(x0, y0, phone_w, y1 - y0), geometry.logical_width, geometry.logical_height, scale, left, top, side)


def _connected_split(geometry, origin: tuple[int, int], settings: projection_settings.Settings) -> CarSplit | None:
  if not settings.enabled or projection_settings.session_paused():
    return None
  return car_layout(geometry, settings.side, origin)


def car_split(geometry, origin: tuple[int, int] = (0, 0), settings: projection_settings.Settings | None = None) -> CarSplit | None:
  """The split for this car geometry, or None while phone projection is off or its picture is hidden."""
  settings = settings or projection_settings.load()
  return _connected_split(geometry, origin, settings) if settings.show_screen else None


def publish_target(geometry, origin: tuple[int, int] = (0, 0), settings: projection_settings.Settings | None = None,
                   path=ipc.TARGET_PATH) -> None:
  """Keep the phone's size fresh for projectiond, hidden or not: a size that expires restarts it and drops the phone."""
  split = _connected_split(geometry, origin, settings or projection_settings.load())
  if split is None:
    return
  if ipc.read_target(path) == split.target:
    ipc.touch_target(path)
  else:
    ipc.write_target(split.target, path)
