"""Drag the car screen's widgets into place on the car itself, then save the layout through Galaxy."""

from __future__ import annotations

import copy

from openpilot.starpilot.system.starport.projection_layout import layout_metadata_for_viewport, placement_size

PANEL_WIDTH, PANEL_HEIGHT = 820, 110  # the controls sit over the open road in the middle, clear of the widgets
BUTTON_WIDTH = 200


class LayoutArranger:
  def __init__(self, width: int, height: int):
    self.width, self.height = width, height
    self.document: dict | None = None
    self.revision = ""
    self._original: dict | None = None
    self._metadata: dict = {}
    self._bounds = (0, 0, width, height)
    self._drag: tuple[str, float, float] | None = None  # widget, offset from its corner
    self._press: str | None = None

  @property
  def active(self) -> bool:
    return self.document is not None

  def start(self, status: dict | None) -> bool:
    document = (status or {}).get("document")
    if not isinstance(document, dict) or not isinstance(document.get("widgets"), dict) or not status.get("editable"):
      return False
    canvas = document.get("canvas") or {}
    metadata = layout_metadata_for_viewport((canvas.get("width", self.width), canvas.get("height", self.height)))
    bounds = metadata.get("bounds") or {}
    self._metadata = metadata.get("widgets") or {}
    self._bounds = (bounds.get("x", 0), bounds.get("y", 0), bounds.get("width", self.width), bounds.get("height", self.height))
    self._original, self.document, self.revision = document, copy.deepcopy(document), str(status.get("revision") or "")
    self._drag = self._press = None
    return True

  def stop(self) -> dict | None:
    """End arranging; the document as it was before, to show again."""
    original = self._original
    self.document = self._original = None
    self._drag = self._press = None
    return original

  def rects(self) -> list[tuple[str, float, float, float, float]]:
    """Enabled widgets as (key, x, y, width, height), bottom layer first."""
    widgets = self.document["widgets"] if self.document else {}
    order = [key for key in (self.document or {}).get("widgetOrder") or [] if key in widgets]
    order += [key for key in widgets if key not in order]
    result = []
    for key in order:
      placed, meta = widgets[key], self._metadata.get(key)
      if meta is None or not placed.get("enabled") or "x" not in placed or "y" not in placed:
        continue
      width, height = placement_size(key, meta, placed)
      result.append((key, float(placed["x"]), float(placed["y"]), float(width), float(height)))
    return result

  def label(self, key: str) -> str:
    return str((self._metadata.get(key) or {}).get("label") or key)

  def panel(self) -> tuple[float, float, float, float]:
    return (self.width - PANEL_WIDTH) / 2, (self.height - PANEL_HEIGHT) / 2, PANEL_WIDTH, PANEL_HEIGHT

  def buttons(self) -> dict[str, tuple[float, float, float, float]]:
    px, py, pw, ph = self.panel()
    top = py + (ph - 76) / 2
    return {"save": (px + pw - BUTTON_WIDTH - 17, top, BUTTON_WIDTH, 76),
            "cancel": (px + pw - 2 * BUTTON_WIDTH - 32, top, BUTTON_WIDTH, 76)}

  def touch(self, kind: str, x: float, y: float) -> str | None:
    """Move widgets; returns "save" or "cancel" when that button is tapped."""
    if not self.active:
      return None
    if kind == "down":
      self._press = next((name for name, (bx, by, bw, bh) in self.buttons().items() if bx <= x < bx + bw and by <= y < by + bh), None)
      px, py, pw, ph = self.panel()
      if self._press is None and not (px <= x < px + pw and py <= y < py + ph):
        hit = next((r for r in reversed(self.rects()) if r[1] <= x < r[1] + r[3] and r[2] <= y < r[2] + r[4]), None)
        self._drag = (hit[0], x - hit[1], y - hit[2]) if hit else None
      return None
    if kind == "move" and self._drag is not None:
      key, dx, dy = self._drag
      placed = self.document["widgets"][key]
      width, height = placement_size(key, self._metadata[key], placed)
      left, top, room_w, room_h = self._bounds
      placed["x"] = int(round(min(max(x - dx, left), left + room_w - width)))
      placed["y"] = int(round(min(max(y - dy, top), top + room_h - height)))
      return None
    pressed, self._press, self._drag = self._press, None, None
    if kind == "up" and pressed is not None:
      bx, by, bw, bh = self.buttons()[pressed]
      if bx <= x < bx + bw and by <= y < by + bh:
        return pressed
    return None

  def draw(self, rl, fonts, role) -> None:
    if not self.active:
      return
    dragging = self._drag[0] if self._drag else None
    for key, x, y, width, height in self.rects():
      color = rl.Color(255, 214, 102, 255) if key == dragging else rl.Color(188, 132, 255, 230)
      rl.draw_rectangle_rec(rl.Rectangle(x, y, width, height), rl.Color(157, 114, 255, 40))
      rl.draw_rectangle_lines_ex(rl.Rectangle(x, y, width, height), 4, color)
      fonts.draw(self.label(key), role.MEDIUM, 26, x + 10, y + 8, rl.Color(255, 255, 255, 235))
    px, py, pw, ph = self.panel()
    rl.draw_rectangle_rounded(rl.Rectangle(px, py, pw, ph), 0.5, 16, rl.Color(20, 18, 30, 240))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(px, py, pw, ph), 0.5, 16, 3, rl.Color(188, 132, 255, 200))
    fonts.draw("Drag widgets", role.MEDIUM, 40, px + 32, py + ph / 2 - 22, rl.Color(243, 242, 248, 255))
    for name, (bx, by, bw, bh) in self.buttons().items():
      fill = rl.Color(157, 114, 255, 220) if name == "save" else rl.Color(255, 255, 255, 34)
      rl.draw_rectangle_rounded(rl.Rectangle(bx, by, bw, bh), 1.0, 16, fill)
      text = "Save" if name == "save" else "Cancel"
      size = fonts.measure(text, role.MEDIUM, 34)
      fonts.draw(text, role.MEDIUM, 34, bx + (bw - size.width) / 2, by + (bh - 34) / 2, rl.Color(255, 255, 255, 255))
