"""StarPort Galaxy settings drawer: rendering and touch handling."""

from __future__ import annotations

import math

from openpilot.starpilot.system.starport.projection_settings_client import (
  ProjectionSettingsClient,
  SettingsSnapshot,
)
from openpilot.starpilot.system.starport.projection_tools import SECTION as TOOLS_SECTION
from openpilot.starpilot.system.starport.projection_settings_layout import (
  CardLayout,
  ChipLayout,
  DrawerLayout,
  Rect,
  action_button_label,
  breakpoint_for,
  choice_modal_layout,
  confirm_modal_layout,
  display_value_text,
  drawer_layout,
  editor_modal_layout,
  gear_rect,
  is_hidden_row,
  layout_cards,
  layout_chips,
  numeric_bounds,
  page_visible,
  presented_row,
  row_control,
  row_visible,
  show_default_button,
  snap_numeric,
  step_numeric,
  to_raw_slider_value,
)

TOOLS_ID = TOOLS_SECTION["id"]
TAP_SLOP = 24.0
LOGO_SIZE = 68
CARD_OUTLINE_PAD = 4


class ProjectionSettings:
  """Standby Settings button and floating Galaxy settings drawer."""

  def __init__(
    self,
    rl,
    fonts,
    font_role,
    viewport: tuple[int, int],
    *,
    client: ProjectionSettingsClient | None = None,
    logo_loader=None,
  ):
    self.rl = rl
    self.fonts = fonts
    self.font_role = font_role
    self.width, self.height = viewport
    self.client = client if client is not None else ProjectionSettingsClient()
    self._owns_client = client is None
    self.local_actions: dict = {}  # a tool row's localAction -> callback(tool status), run on the car screen itself
    self._logo_loader = logo_loader
    self._logo_texture = None
    self._logo_tried = False

    self.is_open = False
    self._snapshot = SettingsSnapshot()
    self._section_id = ""
    self._page_id = ""
    self._last_page = {"toggles": "", "tools": ""}  # where each header tab was left
    self._parent_stack: list[str] = []
    self._open_headings: set[str] = set()

    self._scroll_y = 0.0
    self._max_scroll_y = 0.0
    self._section_scroll_x = 0.0
    self._max_section_scroll_x = 0.0
    self._subpage_scroll_x = 0.0
    self._max_subpage_scroll_x = 0.0
    self._choice_scroll_y = 0.0
    self._max_choice_scroll_y = 0.0

    self._editor_row_index: int | None = None
    self._editor_draft = None

    self._gear_press: tuple[float, float] | None = None
    self._drag: dict | None = None
    self._retry_btn: Rect | None = None


  def prepare(self) -> None:
    if not self.is_open:
      return
    snap = self.client.snapshot()
    self._snapshot = snap
    self._sync_selection(snap)

  def open_drawer(self) -> None:
    self.is_open = True
    self._editor_row_index = None
    self._editor_draft = None
    self._gear_press = None
    self._drag = None
    self.client.activate()
    self._snapshot = self.client.snapshot()
    self._sync_selection(self._snapshot)

  def close_drawer(self) -> None:
    self.is_open = False
    self._editor_row_index = None
    self._editor_draft = None
    self._drag = None
    self.client.deactivate()

  def dismiss_onroad(self) -> None:
    if self.is_open or self._gear_press is not None or self._drag is not None:
      self._gear_press = None
      self.close_drawer()

  def cancel(self) -> None:
    self._gear_press = None
    self._drag = None

  def close(self) -> None:
    if self._logo_texture is not None:
      self.rl.unload_texture(self._logo_texture)
      self._logo_texture = None
    if self._owns_client:
      self.client.close()


  def _sections(self, snap: SettingsSnapshot) -> list[dict]:
    manifest = snap.manifest or {}
    advanced = snap.settings_mode == "advanced"
    visible = []
    for sec in manifest.get("sections", []):
      pages = [p for p in sec.get("pages", []) if page_visible(p.get("levels"), advanced)]
      if pages:
        visible.append({**sec, "pages": pages})
    return visible

  def _sync_selection(self, snap: SettingsSnapshot) -> None:
    sections = self._sections(snap)
    if not sections:
      return
    page_id = snap.page_id or self._page_id
    owner = next((s for s in sections if any(p["id"] == page_id for p in s["pages"])), None)
    if owner is not None:
      self._section_id = owner["id"]
      self._page_id = page_id
      return
    # Nested sub-pages stay in their parent section.
    if self._parent_stack and self._section_id and any(s["id"] == self._section_id for s in sections):
      self._page_id = page_id
      return
    sec = next((s for s in sections if s["id"] == self._section_id), None) or sections[0]
    self._section_id = sec["id"]
    first_page = sec["pages"][0]["id"]
    if first_page != self._page_id:
      self._page_id = first_page
      self._parent_stack.clear()
      self._scroll_y = 0.0
      self._editor_row_index = None
      self.client.load_page(first_page)

  def _active_section(self, sections: list[dict]) -> dict | None:
    return next((s for s in sections if s["id"] == self._section_id), sections[0] if sections else None)

  def _visible_entries(self, snap: SettingsSnapshot) -> list[tuple[int, dict]]:
    page_data = snap.page_data
    if not page_data:
      return []
    rows = page_data.get("rows") or []
    advanced = snap.settings_mode == "advanced"
    page_id = str(page_data.get("page") or self._page_id)
    visible: list[tuple[int, dict]] = []
    current_heading_open = True

    for idx, row in enumerate(rows):
      prev_row = rows[idx - 1] if idx > 0 else None
      if is_hidden_row(row, snap.manifest, prev_row, page_id):
        continue
      if row.get("heading"):
        heading_key = str(row.get("id") or row.get("key") or row.get("label") or idx)
        is_collapsed = bool(row.get("collapsed"))
        is_open = (heading_key in self._open_headings) if is_collapsed else True
        current_heading_open = is_open
        has_visible_child = False
        for look_idx in range(idx + 1, len(rows)):
          cand = rows[look_idx]
          if cand.get("heading"):
            break
          if not is_hidden_row(cand, snap.manifest, rows[look_idx - 1], page_id) and row_visible(cand, advanced):
            has_visible_child = True
            break
        if has_visible_child:
          visible.append((idx, {**row, "_heading_key": heading_key, "_open": is_open}))
        continue
      if not current_heading_open:
        continue
      if row_visible(row, advanced):
        visible.append((idx, row))
    return visible


  def _role(self, name: str):
    return getattr(self.font_role, name, getattr(self.font_role, "MEDIUM", "medium"))

  def _measure(self, text: str, role, size: float) -> tuple[float, float]:
    measure = getattr(self.fonts, "measure", None)
    if measure is not None:
      measured = measure(text, role, size)
      return float(measured.width), float(measured.height)
    return float(len(text) * size * 0.52), float(size)

  def _vink(self, text: str, role, size: float) -> tuple[float, float]:
    fn = getattr(self.fonts, "vertical_ink", None)
    if fn is not None:
      return fn(text, role, size)
    return 0.0, size * 0.78

  def _elide(self, text: str, role, size: float, max_width: float) -> str:
    if max_width <= 0:
      return ""
    if self._measure(text, role, size)[0] <= max_width:
      return text
    suffix = "..."
    lo, hi = 0, len(text)
    while lo < hi:
      mid = (lo + hi + 1) // 2
      if self._measure(text[:mid] + suffix, role, size)[0] <= max_width:
        lo = mid
      else:
        hi = mid - 1
    return text[:lo] + suffix

  def _wrap_text(self, text: str, role, size: float, max_width: float, max_lines: int = 3) -> list[str]:
    if not text or max_width <= 0:
      return []
    words = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
      cand = f"{cur} {word}".strip()
      if self._measure(cand, role, size)[0] <= max_width or not cur:
        cur = cand
      else:
        lines.append(cur)
        cur = word
        if len(lines) >= max_lines:
          break
    if cur and len(lines) < max_lines:
      lines.append(cur)
    if len(lines) == max_lines:
      lines[-1] = self._elide(lines[-1], role, size, max_width)
    return lines

  def _draw_text_centered(self, text: str, role, size: float, rect: Rect, color) -> None:
    text = self._elide(text, role, size, max(16.0, rect.width - 16.0))
    w, _ = self._measure(text, role, size)
    # Center the capital height, not this text's ink, so labels with and without descenders share a baseline.
    top, bottom = self._vink("H", role, size)
    x = rect.x + (rect.width - w) / 2.0
    y = rect.y + rect.height / 2.0 - (top + bottom) / 2.0
    self.fonts.draw(text, role, size, x, y, color)

  def _roundness(self, rect: Rect, radius: float) -> float:
    return max(0.0, min(1.0, radius / max(1.0, min(rect.width, rect.height) / 2.0)))

  def _draw_box(self, rect: Rect, fill, border=None, *, radius: float = 20.0, thick: float = 2.0) -> None:
    rl = self.rl
    rl_rect = rl.Rectangle(rect.x, rect.y, rect.width, rect.height)
    rnd = self._roundness(rect, radius)
    rl.draw_rectangle_rounded(rl_rect, rnd, 14, fill)
    if border is not None:
      rl.draw_rectangle_rounded_lines_ex(rl_rect, rnd, 14, thick, border)

  def _begin_clip(self, rect: Rect) -> bool:
    fn = getattr(self.rl, "begin_scissor_mode", None)
    if fn is not None:
      fn(int(rect.x), int(rect.y), int(rect.width), int(rect.height))
      return True
    return False

  def _end_clip(self, active: bool) -> None:
    if active:
      fn = getattr(self.rl, "end_scissor_mode", None)
      if fn is not None:
        fn()

  def _galaxy_logo(self):
    if not self._logo_tried:
      self._logo_tried = True
      if self._logo_loader is not None:
        self._logo_texture = self._logo_loader(LOGO_SIZE)
    return self._logo_texture


  def _draw_icon(self, kind: str, cx: float, cy: float, size: float, color) -> None:
    rl = self.rl
    line = getattr(rl, "draw_line_ex", None)
    circle_lines = getattr(rl, "draw_circle_lines", None)
    circle = getattr(rl, "draw_circle", None)
    vec = getattr(rl, "Vector2", None)
    r = size * 0.42
    t = max(2.2, size * 0.11)

    if kind == "gear":
      if circle_lines is not None:
        circle_lines(int(cx), int(cy), r * 0.45, color)
        circle_lines(int(cx), int(cy), r * 0.78, color)
      if line is not None and vec is not None:
        for i in range(8):
          angle = i * math.pi / 4.0
          line(
            vec(cx + math.cos(angle) * r * 0.72, cy + math.sin(angle) * r * 0.72),
            vec(cx + math.cos(angle) * r * 1.05, cy + math.sin(angle) * r * 1.05),
            t,
            color,
          )
    elif kind == "steering":
      if circle_lines is not None:
        circle_lines(int(cx), int(cy), r, color)
      if circle is not None:
        circle(int(cx), int(cy), max(2, int(r * 0.22)), color)
      if line is not None and vec is not None:
        line(vec(cx - r, cy), vec(cx + r, cy), t, color)
        line(vec(cx, cy), vec(cx, cy + r), t, color)
    elif kind == "speed":
      if circle_lines is not None:
        circle_lines(int(cx), int(cy), r, color)
      if line is not None and vec is not None:
        line(vec(cx, cy), vec(cx + r * 0.6, cy - r * 0.55), t, color)
    elif kind == "wheel":
      self._draw_box(Rect(cx - r, cy - r * 0.65, r * 2, r * 1.3), rl.Color(0, 0, 0, 0), color, radius=8, thick=t)
      if line is not None and vec is not None:
        line(vec(cx - r * 0.65, cy), vec(cx - r * 0.25, cy), t, color)
        line(vec(cx - r * 0.45, cy - r * 0.22), vec(cx - r * 0.45, cy + r * 0.22), t, color)
    elif kind == "eye":
      if circle_lines is not None:
        circle_lines(int(cx), int(cy), r * 0.46, color)
      if line is not None and vec is not None:
        line(vec(cx - r, cy), vec(cx, cy - r * 0.65), t, color)
        line(vec(cx, cy - r * 0.65), vec(cx + r, cy), t, color)
        line(vec(cx - r, cy), vec(cx, cy + r * 0.65), t, color)
        line(vec(cx, cy + r * 0.65), vec(cx + r, cy), t, color)
    elif kind == "sound":
      if line is not None and vec is not None:
        line(vec(cx - r * 0.8, cy - r * 0.35), vec(cx - r * 0.2, cy - r * 0.35), t, color)
        line(vec(cx - r * 0.2, cy - r * 0.35), vec(cx + r * 0.2, cy - r * 0.75), t, color)
        line(vec(cx + r * 0.2, cy - r * 0.75), vec(cx + r * 0.2, cy + r * 0.75), t, color)
        line(vec(cx + r * 0.2, cy + r * 0.75), vec(cx - r * 0.2, cy + r * 0.35), t, color)
        line(vec(cx - r * 0.2, cy + r * 0.35), vec(cx - r * 0.8, cy + r * 0.35), t, color)
        line(vec(cx - r * 0.8, cy + r * 0.35), vec(cx - r * 0.8, cy - r * 0.35), t, color)
        line(vec(cx + r * 0.6, cy - r * 0.45), vec(cx + r * 0.85, cy), t, color)
        line(vec(cx + r * 0.85, cy), vec(cx + r * 0.6, cy + r * 0.45), t, color)
    elif kind == "car":
      self._draw_box(Rect(cx - r * 0.9, cy - r * 0.35, r * 1.8, r * 0.85), rl.Color(0, 0, 0, 0), color, radius=6, thick=t)
      if circle is not None:
        circle(int(cx - r * 0.5), int(cy + r * 0.62), max(2, int(r * 0.2)), color)
        circle(int(cx + r * 0.5), int(cy + r * 0.62), max(2, int(r * 0.2)), color)
    elif kind == "tools":
      side = r * 0.78
      for dx in (-1, 1):
        for dy in (-1, 1):
          self._draw_box(Rect(cx + dx * side * 0.6 - side / 2.0, cy + dy * side * 0.6 - side / 2.0, side * 0.9, side * 0.9),
                         rl.Color(0, 0, 0, 0), color, radius=4, thick=t * 0.8)
    elif kind == "close":
      if line is not None and vec is not None:
        line(vec(cx - r * 0.65, cy - r * 0.65), vec(cx + r * 0.65, cy + r * 0.65), t, color)
        line(vec(cx + r * 0.65, cy - r * 0.65), vec(cx - r * 0.65, cy + r * 0.65), t, color)
    elif kind == "back":
      if line is not None and vec is not None:
        line(vec(cx + r * 0.35, cy - r * 0.7), vec(cx - r * 0.45, cy), t, color)
        line(vec(cx - r * 0.45, cy), vec(cx + r * 0.35, cy + r * 0.7), t, color)
    elif kind == "chevron":
      if line is not None and vec is not None:
        line(vec(cx - r * 0.35, cy - r * 0.65), vec(cx + r * 0.4, cy), t, color)
        line(vec(cx + r * 0.4, cy), vec(cx - r * 0.35, cy + r * 0.65), t, color)


  def draw_gear(self) -> None:
    rl = self.rl
    rect = gear_rect(self.width)
    fill = rl.Color(157, 114, 255, 62)
    border = rl.Color(199, 174, 247, 200)
    self._draw_box(rect, fill, border, radius=24.0, thick=3.0)
    self._draw_icon("gear", rect.x + 52.0, rect.cy, 44.0, rl.Color(237, 228, 255, 255))
    text_box = Rect(rect.x + 86.0, rect.y, rect.width - 102.0, rect.height)
    self._draw_text_centered("Settings", self._role("MEDIUM"), 36.0, text_box, rl.Color(243, 242, 248, 255))

  def touch_gear(self, kind: str, x: float, y: float) -> bool:
    rect = gear_rect(self.width)
    if kind == "cancel":
      claimed = self._gear_press is not None
      self._gear_press = None
      return claimed
    if kind == "down":
      self._gear_press = (x, y) if rect.contains(x, y) else None
      return self._gear_press is not None
    if self._gear_press is None:
      return False
    px, py = self._gear_press
    if abs(x - px) > TAP_SLOP or abs(y - py) > TAP_SLOP or not rect.contains(x, y):
      self._gear_press = None
      return True
    if kind == "up":
      self._gear_press = None
      self.open_drawer()
    return True


  def _layout_for_snapshot(self, snap: SettingsSnapshot) -> tuple[DrawerLayout, list[dict], dict | None, list[ChipLayout], list[ChipLayout]]:
    sections = self._sections(snap)
    active_sec = self._active_section(sections)
    tools = self._in_tools()
    # Toggles: the sections, then a section's pages below. Tools: the tools themselves take the second row.
    subpages = active_sec["pages"] if active_sec is not None and not tools else []
    has_subpages = len(subpages) > 1
    has_back = bool(self._parent_stack)
    layout = drawer_layout(self.width, self.height, has_subpages=has_subpages, has_back=has_back)

    role = self._role("MEDIUM")
    if tools:
      sec_items = [(p["id"], p["title"], "") for p in (active_sec or {}).get("pages", [])]
    else:
      sec_items = [(s["id"], s.get("shortLabel") or s["label"], s.get("icon", "")) for s in sections if s["id"] != TOOLS_ID]
    sec_chips, sec_total = layout_chips(
      sec_items,
      layout.section_bar,
      chip_height=78.0,
      has_icons=not tools,
      scroll_x=self._section_scroll_x,
      measure_fn=lambda lbl: self._measure(lbl, role, 30.0)[0],
    )
    self._max_section_scroll_x = max(0.0, sec_total - layout.section_bar.width)

    sub_items = [(p["id"], p["title"], "") for p in subpages]
    sub_chips, sub_total = layout_chips(
      sub_items,
      layout.subpage_bar,
      chip_height=66.0,
      has_icons=False,
      scroll_x=self._subpage_scroll_x,
      measure_fn=lambda lbl: self._measure(lbl, role, 28.0)[0],
    )
    self._max_subpage_scroll_x = max(0.0, sub_total - layout.subpage_bar.width)
    return layout, sections, active_sec, sec_chips, sub_chips

  def render(self) -> None:
    if not self.is_open:
      return
    rl = self.rl
    snap = self._snapshot
    layout, sections, active_sec, sec_chips, sub_chips = self._layout_for_snapshot(snap)
    self._retry_btn = None

    rl.draw_rectangle(0, 0, int(self.width), int(self.height), rl.Color(7, 7, 18, 210))

    self._draw_box(
      layout.drawer,
      rl.Color(16, 13, 30, 245),
      rl.Color(188, 132, 255, 118),
      radius=28.0,
      thick=2.5,
    )

    self._render_header(layout, snap)
    tools = self._in_tools()
    self._render_chip_bar(layout.section_bar, sec_chips, self._page_id if tools else self._section_id, has_icons=not tools,
                          font_size=30.0)
    if layout.subpage_bar.height > 0:
      self._render_chip_bar(layout.subpage_bar, sub_chips, self._page_id, has_icons=False, font_size=28.0)

    self._render_body(layout, snap)

    if snap.pending_confirm is not None:
      self._render_confirm_modal(layout.breakpoint, snap.pending_confirm)
    elif self._editor_row_index is not None and snap.page_data is not None:
      rows = snap.page_data.get("rows") or []
      if 0 <= self._editor_row_index < len(rows):
        row = rows[self._editor_row_index]
        ctrl = row_control(row)
        if ctrl == "slider":
          self._render_slider_modal(layout.breakpoint, row)
        elif ctrl == "select":
          self._render_choice_modal(layout.breakpoint, row)

    if snap.toast is not None:
      self._render_toast(snap.toast)

  def _render_header(self, layout: DrawerLayout, snap: SettingsSnapshot) -> None:
    rl = self.rl
    if layout.back_btn is not None:
      self._draw_box(layout.back_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 44), radius=18.0)
      self._draw_icon("back", layout.back_btn.x + 36.0, layout.back_btn.cy, 28.0, rl.Color(243, 242, 248, 255))
      self._draw_text_centered(
        "Back",
        self._role("MEDIUM"),
        28.0,
        Rect(layout.back_btn.x + 48.0, layout.back_btn.y, layout.back_btn.width - 56.0, layout.back_btn.height),
        rl.Color(243, 242, 248, 255),
      )

    logo = self._galaxy_logo()
    if logo is not None:
      rl.draw_texture(logo, int(layout.logo_rect.x), int(layout.logo_rect.y), rl.WHITE)
    else:
      self._draw_box(layout.logo_rect, rl.Color(111, 66, 166, 255), rl.Color(199, 174, 247, 180), radius=18.0)
      self._draw_icon("gear", layout.logo_rect.cx, layout.logo_rect.cy, 38.0, rl.Color(255, 255, 255, 255))

    self._render_tabs(layout)

    page_title = (snap.page_data or {}).get("title") or "Galaxy Settings"
    role_bold = self._role("BOLD")
    elided = self._elide(page_title, role_bold, 34.0, layout.title_rect.width) if layout.title_rect.width > 0 else ""
    if elided:
      top, bottom = self._vink(elided, role_bold, 34.0)
      self.fonts.draw(
        elided,
        role_bold,
        34.0,
        layout.title_rect.x,
        layout.title_rect.cy - (top + bottom) / 2.0,
        rl.Color(243, 242, 248, 255),
      )

    if layout.status_pill is not None:
      parked = snap.parked
      bg = rl.Color(77, 232, 232, 36) if parked else rl.Color(255, 184, 101, 38)
      bd = rl.Color(77, 232, 232, 125) if parked else rl.Color(255, 184, 101, 130)
      fg = rl.Color(77, 232, 232, 255) if parked else rl.Color(255, 184, 101, 255)
      self._draw_box(layout.status_pill, bg, bd, radius=32.0)
      self._draw_text_centered("Offroad" if parked else "Onroad", self._role("MEDIUM"), 26.0, layout.status_pill, fg)

    advanced = snap.settings_mode == "advanced"
    self._draw_box(
      layout.mode_btn,
      rl.Color(157, 114, 255, 58) if advanced else rl.Color(255, 255, 255, 22),
      rl.Color(188, 132, 255, 165) if advanced else rl.Color(255, 255, 255, 46),
      radius=36.0,
    )
    self._draw_text_centered(
      "Advanced" if advanced else "Simple",
      self._role("MEDIUM"),
      28.0,
      layout.mode_btn,
      rl.Color(243, 242, 248, 255),
    )

    self._draw_box(layout.close_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 48), radius=20.0)
    self._draw_icon("close", layout.close_btn.x + 36.0, layout.close_btn.cy, 24.0, rl.Color(243, 242, 248, 255))
    self._draw_text_centered(
      "Close",
      self._role("MEDIUM"),
      28.0,
      Rect(layout.close_btn.x + 48.0, layout.close_btn.y, layout.close_btn.width - 56.0, layout.close_btn.height),
      rl.Color(243, 242, 248, 255),
    )

    rl.draw_line_ex(
      rl.Vector2(layout.header.x, layout.header.bottom),
      rl.Vector2(layout.header.right, layout.header.bottom),
      1.5,
      rl.Color(255, 255, 255, 28),
    )

  def _render_tabs(self, layout: DrawerLayout) -> None:
    rl = self.rl
    left, right = layout.toggles_tab, layout.tools_tab
    whole = Rect(left.x, left.y, right.right - left.x, left.height)
    self._draw_box(whole, rl.Color(255, 255, 255, 14), rl.Color(255, 255, 255, 46), radius=whole.height / 2.0)
    tools = self._in_tools()
    for rect, label, active in ((left, "Toggles", not tools), (right, "Tools", tools)):
      if active:
        inset = Rect(rect.x + 5.0, rect.y + 5.0, rect.width - 10.0, rect.height - 10.0)
        self._draw_box(inset, rl.Color(157, 114, 255, 92), rl.Color(188, 132, 255, 190), radius=inset.height / 2.0)
      fg = rl.Color(255, 255, 255, 255) if active else rl.Color(186, 182, 212, 255)
      self._draw_text_centered(label, self._role("MEDIUM"), 28.0, rect, fg)

  def _in_tools(self) -> bool:
    return self._section_id == TOOLS_ID

  def _switch_tab(self, tools: bool, sections: list[dict]) -> None:
    if tools == self._in_tools():
      return
    self._last_page["tools" if self._in_tools() else "toggles"] = self._page_id
    wanted = [s for s in sections if (s["id"] == TOOLS_ID) == tools]
    if not wanted:
      return
    remembered = self._last_page["tools" if tools else "toggles"]
    sec = next((s for s in wanted if any(p["id"] == remembered for p in s["pages"])), wanted[0])
    page = remembered if any(p["id"] == remembered for p in sec["pages"]) else sec["pages"][0]["id"]
    self._section_id, self._page_id = sec["id"], page
    self._parent_stack.clear()
    self._scroll_y = self._section_scroll_x = self._subpage_scroll_x = 0.0
    self._editor_row_index = None
    self.client.load_page(page)

  def _render_chip_bar(
    self,
    bar: Rect,
    chips: list[ChipLayout],
    active_id: str,
    *,
    has_icons: bool,
    font_size: float,
  ) -> None:
    rl = self.rl
    rl.draw_rectangle(int(bar.x + 2), int(bar.y), int(bar.width - 4), int(bar.height), rl.Color(255, 255, 255, 6))
    clipped = self._begin_clip(bar)
    try:
      role = self._role("MEDIUM")
      for chip in chips:
        if chip.rect.right < bar.x or chip.rect.x > bar.right:
          continue
        active = chip.item_id == active_id
        fill = rl.Color(157, 114, 255, 68) if active else rl.Color(255, 255, 255, 20)
        border = rl.Color(188, 132, 255, 175) if active else rl.Color(255, 255, 255, 40)
        fg = rl.Color(255, 255, 255, 255) if active else rl.Color(186, 182, 212, 255)
        self._draw_box(chip.rect, fill, border, radius=20.0)
        if has_icons and chip.icon:
          self._draw_icon(chip.icon, chip.rect.x + 36.0, chip.rect.cy, 30.0, fg)
          label_box = Rect(chip.rect.x + 56.0, chip.rect.y, chip.rect.width - 68.0, chip.rect.height)
        else:
          label_box = chip.rect
        self._draw_text_centered(chip.label, role, font_size, label_box, fg)
    finally:
      self._end_clip(clipped)
    rl.draw_line_ex(
      rl.Vector2(bar.x, bar.bottom),
      rl.Vector2(bar.right, bar.bottom),
      1.5,
      rl.Color(255, 255, 255, 24),
    )

  def _render_body(self, layout: DrawerLayout, snap: SettingsSnapshot) -> None:
    rl = self.rl
    body = layout.body
    if snap.status == "error" and snap.page_data is None:
      self._draw_box(body, rl.Color(24, 20, 44, 200), rl.Color(255, 82, 119, 120), radius=24.0)
      self._draw_text_centered(
        snap.error or "Galaxy is unavailable.",
        self._role("MEDIUM"),
        34.0,
        Rect(body.x + 40.0, body.y + 40.0, body.width - 80.0, 120.0),
        rl.Color(243, 242, 248, 255),
      )
      retry = Rect(body.cx - 160.0, body.cy + 20.0, 320.0, 84.0)
      self._retry_btn = retry
      self._draw_box(retry, rl.Color(157, 114, 255, 72), rl.Color(188, 132, 255, 170), radius=22.0)
      self._draw_text_centered("Retry", self._role("BOLD"), 32.0, retry, rl.Color(255, 255, 255, 255))
      return

    if snap.page_data is None:
      self._draw_text_centered(
        "Loading Galaxy settings…",
        self._role("MEDIUM"),
        34.0,
        body,
        rl.Color(157, 155, 184, 255),
      )
      return

    entries = self._visible_entries(snap)
    if not entries:
      self._draw_text_centered(
        "No matching settings for this mode.",
        self._role("MEDIUM"),
        32.0,
        body,
        rl.Color(157, 155, 184, 255),
      )
      return

    cards, total_h = layout_cards(
      entries,
      body,
      columns=layout.columns,
      compact=layout.breakpoint == "compact",
      scroll_y=self._scroll_y,
    )
    self._max_scroll_y = max(0.0, total_h - body.height)
    if self._scroll_y > self._max_scroll_y:
      self._scroll_y = self._max_scroll_y
      cards, _ = layout_cards(
        entries,
        body,
        columns=layout.columns,
        compact=layout.breakpoint == "compact",
        scroll_y=self._scroll_y,
      )

    # Room for the cards' outlines, which sit on the body's left and right edges.
    clipped = self._begin_clip(Rect(body.x - CARD_OUTLINE_PAD, body.y, body.width + 2 * CARD_OUTLINE_PAD, body.height))
    try:
      for card in cards:
        if card.rect.bottom < body.y or card.rect.y > body.bottom:
          continue
        self._render_card(card)
    finally:
      self._end_clip(clipped)

  def _render_card(self, card: CardLayout) -> None:
    rl = self.rl
    row = card.row
    ctrl = card.control
    avail = bool(row.get("available"))
    role_med = self._role("MEDIUM")
    role_norm = self._role("NORMAL")

    if ctrl == "heading":
      self._draw_box(card.rect, rl.Color(30, 24, 54, 200), rl.Color(157, 114, 255, 90), radius=18.0)
      label = str(row.get("label") or "")
      self._draw_text_centered(
        label,
        role_med,
        30.0,
        Rect(card.rect.x + 24.0, card.rect.y, card.rect.width - 120.0, card.rect.height),
        rl.Color(215, 194, 255, 255),
      )
      if row.get("collapsed") is not None:
        state_lbl = "Hide" if row.get("_open", True) else "Show"
        self._draw_text_centered(
          state_lbl,
          role_norm,
          26.0,
          Rect(card.rect.right - 120.0, card.rect.y, 100.0, card.rect.height),
          rl.Color(157, 155, 184, 255),
        )
      return

    alpha = 255 if avail or row.get("status") else 135
    fill = rl.Color(24, 20, 44, 228)
    border = rl.Color(255, 255, 255, 42 if avail else 24)
    self._draw_box(card.rect, fill, border, radius=24.0)

    right_bound = card.rect.right - 24.0
    if not card.stacked:
      if card.default_btn is not None:
        right_bound = card.default_btn.x - 16.0
      elif ctrl == "switch":
        right_bound = card.rect.right - 24.0 - 116.0 - 96.0
      elif card.minus_btn is not None:
        right_bound = card.minus_btn.x - 16.0
      elif card.choice_btns:
        right_bound = card.choice_btns[0][1].x - 16.0
      elif card.action_btn is not None and card.action_btn is not card.rect:
        right_bound = card.action_btn.x - 16.0
      elif ctrl == "select":
        right_bound = card.rect.right - 24.0 - 220.0
      elif ctrl == "readout":
        right_bound = card.rect.right - 24.0 - 220.0

    text_x = card.rect.x + 24.0
    text_w = max(120.0, right_bound - text_x)
    text_top = card.rect.y + (20.0 if card.stacked else 24.0)
    label = self._elide(str(row.get("label") or ""), role_med, 30.0, text_w)
    self.fonts.draw(label, role_med, 30.0, text_x, text_top, rl.Color(243, 242, 248, alpha))

    reason = str(presented_row(row).get("reason") or "")
    if not avail and not row.get("status"):
      reason = reason or "Parked or offroad required"
    desc = self._elide(reason, role_norm, 23.0, text_w)
    if desc:
      self.fonts.draw(desc, role_norm, 23.0, text_x, text_top + 48.0, rl.Color(157, 155, 184, alpha))

    if ctrl == "switch":
      on = row.get("value") == "On"
      if card.default_btn is not None:
        self._draw_box(card.default_btn, rl.Color(255, 255, 255, 20), rl.Color(255, 255, 255, 44), radius=16.0)
        self._draw_text_centered("Default", role_med, 24.0, card.default_btn, rl.Color(225, 222, 242, alpha))
      state_rect = Rect(card.rect.right - 24.0 - 116.0 - 80.0, card.rect.cy - 24.0, 68.0, 48.0)
      self._draw_text_centered(
        "ON" if on else "OFF",
        role_med,
        24.0,
        state_rect,
        rl.Color(215, 194, 255, alpha) if on else rl.Color(157, 155, 184, alpha),
      )
      track = Rect(card.rect.right - 24.0 - 116.0, card.rect.cy - 32.0, 116.0, 64.0)
      t_fill = rl.Color(157, 114, 255, 195 if avail else 85) if on else rl.Color(255, 255, 255, 34)
      t_bd = rl.Color(215, 194, 255, 220 if avail else 90) if on else rl.Color(255, 255, 255, 58)
      self._draw_box(track, t_fill, t_bd, radius=32.0)
      knob_x = track.x + (track.width - 54.0 if on else 6.0)
      self._draw_box(Rect(knob_x, track.y + 8.0, 48.0, 48.0), rl.Color(248, 246, 255, alpha), None, radius=24.0)

    elif ctrl == "slider":
      if card.minus_btn is not None:
        self._draw_box(card.minus_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 46), radius=18.0)
        self._draw_text_centered("-", role_med, 38.0, card.minus_btn, rl.Color(243, 242, 248, alpha))
      if card.value_btn is not None:
        self._draw_box(card.value_btn, rl.Color(157, 114, 255, 62), rl.Color(188, 132, 255, 155), radius=18.0)
        self._draw_text_centered(display_value_text(row), role_med, 28.0, card.value_btn, rl.Color(255, 255, 255, alpha))
      if card.plus_btn is not None:
        self._draw_box(card.plus_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 46), radius=18.0)
        self._draw_text_centered("+", role_med, 38.0, card.plus_btn, rl.Color(243, 242, 248, alpha))

    elif ctrl == "select":
      p_val = str(presented_row(row).get("value") or "")
      if card.choice_btns:
        for choice, c_rect in card.choice_btns:
          active = choice == p_val
          self._draw_box(
            c_rect,
            rl.Color(157, 114, 255, 70) if active else rl.Color(255, 255, 255, 20),
            rl.Color(188, 132, 255, 175) if active else rl.Color(255, 255, 255, 44),
            radius=18.0,
          )
          self._draw_text_centered(choice, role_med, 24.0, c_rect, rl.Color(255, 255, 255, alpha))
      else:
        pill = Rect(card.rect.right - 24.0 - 210.0, card.rect.cy - 36.0, 210.0, 72.0)
        self._draw_box(pill, rl.Color(157, 114, 255, 48), rl.Color(188, 132, 255, 130), radius=18.0)
        self._draw_text_centered(p_val, role_med, 25.0, Rect(pill.x, pill.y, pill.width - 36.0, pill.height), rl.Color(243, 242, 248, alpha))
        self._draw_icon("chevron", pill.right - 26.0, pill.cy, 22.0, rl.Color(215, 194, 255, alpha))

    elif ctrl in ("group", "action") and card.action_btn is not None:
      is_confirm = bool(row.get("confirm"))
      btn_fill = rl.Color(255, 82, 119, 48) if is_confirm else rl.Color(255, 255, 255, 22)
      btn_bd = rl.Color(255, 82, 119, 145) if is_confirm else rl.Color(255, 255, 255, 48)
      btn_fg = rl.Color(255, 154, 176, alpha) if is_confirm else rl.Color(243, 242, 248, alpha)
      lbl = "Open >" if ctrl == "group" else action_button_label(row)
      self._draw_box(card.action_btn, btn_fill, btn_bd, radius=18.0)
      self._draw_text_centered(lbl, role_med, 27.0, card.action_btn, btn_fg)

    elif ctrl == "readout":
      ro_rect = Rect(card.rect.right - 24.0 - 210.0, card.rect.cy - 32.0, 210.0, 64.0)
      self._draw_text_centered(display_value_text(row), role_med, 27.0, ro_rect, rl.Color(215, 194, 255, 255))


  def _render_slider_modal(self, bp: str, row: dict) -> None:
    rl = self.rl
    rl.draw_rectangle(0, 0, int(self.width), int(self.height), rl.Color(5, 4, 12, 195))
    ml = editor_modal_layout(self.width, self.height, row, bp)
    self._draw_box(ml.modal, rl.Color(22, 18, 40, 252), rl.Color(188, 132, 255, 165), radius=28.0, thick=2.5)

    role_bold = self._role("BOLD")
    role_med = self._role("MEDIUM")
    role_norm = self._role("NORMAL")

    title = self._elide(str(row.get("label") or ""), role_bold, 34.0, ml.modal.width - 140.0)
    self.fonts.draw(title, role_bold, 34.0, ml.modal.x + 32.0, ml.modal.y + 34.0, rl.Color(243, 242, 248, 255))
    desc = self._elide(str(presented_row(row).get("reason") or ""), role_norm, 24.0, ml.modal.width - 140.0)
    if desc:
      self.fonts.draw(desc, role_norm, 24.0, ml.modal.x + 32.0, ml.modal.y + 84.0, rl.Color(157, 155, 184, 255))

    self._draw_box(ml.close_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 48), radius=20.0)
    self._draw_icon("close", ml.close_btn.cx, ml.close_btn.cy, 28.0, rl.Color(243, 242, 248, 255))

    draft_row = {**row, "value": self._editor_draft} if self._editor_draft is not None else row
    if ml.minus_btn is not None:
      self._draw_box(ml.minus_btn, rl.Color(255, 255, 255, 24), rl.Color(255, 255, 255, 52), radius=22.0)
      self._draw_text_centered("-", role_bold, 48.0, ml.minus_btn, rl.Color(243, 242, 248, 255))
    if ml.plus_btn is not None:
      self._draw_box(ml.plus_btn, rl.Color(255, 255, 255, 24), rl.Color(255, 255, 255, 52), radius=22.0)
      self._draw_text_centered("+", role_bold, 48.0, ml.plus_btn, rl.Color(243, 242, 248, 255))

    if ml.minus_btn is not None and ml.plus_btn is not None:
      val_box = Rect(ml.minus_btn.right + 16.0, ml.minus_btn.y, ml.plus_btn.x - ml.minus_btn.right - 32.0, ml.minus_btn.height)
      self._draw_text_centered(display_value_text(draft_row), role_bold, 56.0, val_box, rl.Color(215, 194, 255, 255))

    if ml.slider_rect is not None:
      p_row = presented_row(draft_row)
      bounds = numeric_bounds(p_row)
      ratio = 0.5
      if bounds:
        val_num = bounds["max"] if p_row.get("value") == "Auto" and bounds["auto"] else (snap_numeric(p_row.get("value"), bounds) or bounds["min"])
        ratio = max(0.0, min(1.0, (val_num - bounds["min"]) / max(1e-6, bounds["max"] - bounds["min"])))
      track = Rect(ml.slider_rect.x + 12.0, ml.slider_rect.cy - 8.0, ml.slider_rect.width - 24.0, 16.0)
      self._draw_box(track, rl.Color(255, 255, 255, 42), None, radius=8.0)
      if ratio > 0:
        self._draw_box(Rect(track.x, track.y, max(16.0, track.width * ratio), track.height), rl.Color(157, 114, 255, 220), None, radius=8.0)
      knob_x = track.x + track.width * ratio
      rl.draw_circle(int(knob_x), int(track.cy), 24, rl.Color(215, 194, 255, 255))

    for raw_val, lbl, rect in ml.preset_btns:
      active = str(draft_row.get("value")) == str(raw_val)
      self._draw_box(
        rect,
        rl.Color(157, 114, 255, 76) if active else rl.Color(255, 255, 255, 22),
        rl.Color(188, 132, 255, 175) if active else rl.Color(255, 255, 255, 44),
        radius=18.0,
      )
      self._draw_text_centered(lbl, role_med, 28.0, rect, rl.Color(255, 255, 255, 255))

    if ml.test_sound_btn is not None:
      self._draw_box(ml.test_sound_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 48), radius=20.0)
      self._draw_text_centered("Test Alert on Comma", role_med, 28.0, ml.test_sound_btn, rl.Color(243, 242, 248, 255))

    if ml.default_btn is not None:
      self._draw_box(ml.default_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 48), radius=20.0)
      self._draw_text_centered("Reset Default", role_med, 28.0, ml.default_btn, rl.Color(243, 242, 248, 255))

    self._draw_box(ml.done_btn, rl.Color(157, 114, 255, 92), rl.Color(188, 132, 255, 185), radius=20.0)
    self._draw_text_centered("Done", role_bold, 30.0, ml.done_btn, rl.Color(255, 255, 255, 255))

  def _render_choice_modal(self, bp: str, row: dict) -> None:
    rl = self.rl
    rl.draw_rectangle(0, 0, int(self.width), int(self.height), rl.Color(5, 4, 12, 195))
    p = presented_row(row)
    choices = [str(c) for c in (p.get("choices") or ())]
    ml = choice_modal_layout(self.width, self.height, choices, bp, self._choice_scroll_y, has_default=show_default_button(row))
    self._max_choice_scroll_y = max(0.0, ml.content_height - ml.list_rect.height)
    self._draw_box(ml.modal, rl.Color(22, 18, 40, 252), rl.Color(188, 132, 255, 165), radius=28.0, thick=2.5)

    role_bold = self._role("BOLD")
    role_med = self._role("MEDIUM")
    title = self._elide(str(row.get("label") or ""), role_bold, 34.0, ml.modal.width - 140.0)
    self.fonts.draw(title, role_bold, 34.0, ml.modal.x + 32.0, ml.modal.y + 38.0, rl.Color(243, 242, 248, 255))
    self._draw_box(ml.close_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 48), radius=20.0)
    self._draw_icon("close", ml.close_btn.cx, ml.close_btn.cy, 28.0, rl.Color(243, 242, 248, 255))

    clipped = self._begin_clip(ml.list_rect)
    try:
      cur_val = str(p.get("value") or "")
      for choice, rect in ml.choice_btns:
        if rect.bottom < ml.list_rect.y or rect.y > ml.list_rect.bottom:
          continue
        active = choice == cur_val
        self._draw_box(
          rect,
          rl.Color(157, 114, 255, 76) if active else rl.Color(255, 255, 255, 20),
          rl.Color(188, 132, 255, 175) if active else rl.Color(255, 255, 255, 44),
          radius=20.0,
        )
        self._draw_text_centered(choice, role_med, 30.0, rect, rl.Color(255, 255, 255, 255))
    finally:
      self._end_clip(clipped)

    if ml.default_btn is not None:
      self._draw_box(ml.default_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 48), radius=20.0)
      self._draw_text_centered("Reset Default", role_med, 28.0, ml.default_btn, rl.Color(243, 242, 248, 255))
    self._draw_box(ml.done_btn, rl.Color(157, 114, 255, 92), rl.Color(188, 132, 255, 185), radius=20.0)
    self._draw_text_centered("Done", role_bold, 30.0, ml.done_btn, rl.Color(255, 255, 255, 255))

  def _render_confirm_modal(self, bp: str, pending: dict) -> None:
    rl = self.rl
    rl.draw_rectangle(0, 0, int(self.width), int(self.height), rl.Color(5, 4, 12, 205))
    cm = confirm_modal_layout(self.width, self.height, bp)
    self._draw_box(cm.modal, rl.Color(24, 19, 44, 252), rl.Color(255, 82, 119, 150), radius=28.0, thick=2.5)

    role_bold = self._role("BOLD")
    role_norm = self._role("NORMAL")
    self.fonts.draw("Confirm Saved Preference", role_bold, 34.0, cm.modal.x + 32.0, cm.modal.y + 34.0, rl.Color(243, 242, 248, 255))
    lines = self._wrap_text(str(pending.get("question") or ""), role_norm, 28.0, cm.modal.width - 64.0, max_lines=4)
    for i, line in enumerate(lines):
      self.fonts.draw(line, role_norm, 28.0, cm.modal.x + 32.0, cm.modal.y + 104.0 + i * 40.0, rl.Color(212, 208, 232, 255))

    self._draw_box(cm.cancel_btn, rl.Color(255, 255, 255, 22), rl.Color(255, 255, 255, 52), radius=20.0)
    self._draw_text_centered("Cancel", role_bold, 30.0, cm.cancel_btn, rl.Color(243, 242, 248, 255))
    self._draw_box(cm.confirm_btn, rl.Color(157, 114, 255, 195), rl.Color(215, 194, 255, 210), radius=20.0)
    self._draw_text_centered("Confirm", role_bold, 30.0, cm.confirm_btn, rl.Color(255, 255, 255, 255))

  def _render_toast(self, toast: tuple[str, str, float]) -> None:
    rl = self.rl
    msg, tone, _ = toast
    w = min(self.width - 80.0, max(320.0, self._measure(msg, self._role("MEDIUM"), 28.0)[0] + 72.0))
    rect = Rect((self.width - w) / 2.0, self.height - 96.0, w, 64.0)
    border = rl.Color(255, 82, 119, 185) if tone == "error" else rl.Color(77, 232, 232, 175)
    fg = rl.Color(255, 154, 176, 255) if tone == "error" else rl.Color(77, 232, 232, 255)
    self._draw_box(rect, rl.Color(16, 13, 30, 246), border, radius=32.0)
    self._draw_text_centered(msg, self._role("MEDIUM"), 28.0, rect, fg)


  def touch(self, kind: str, x: float, y: float) -> bool:
    if not self.is_open:
      return False
    if kind == "cancel":
      self._drag = None
      self._editor_draft = None
      return True

    snap = self._snapshot
    bp = breakpoint_for(self.width, self.height)

    if kind == "down":
      drag_mode = self._classify_drag(x, y, snap, bp)
      self._drag = {"x0": x, "y0": y, "lx": x, "ly": y, "moved": False, "mode": drag_mode}
      if drag_mode == "slider":
        self._update_slider_draft(x, snap, bp)
      return True

    if self._drag is None:
      return True

    drag = self._drag
    dx = x - drag["lx"]
    dy = y - drag["ly"]
    drag["lx"], drag["ly"] = x, y

    if drag["mode"] == "slider":
      if kind in ("move", "up"):
        self._update_slider_draft(x, snap, bp)
      if kind == "up":
        self._commit_slider_draft(snap)
        self._drag = None
      return True

    if not drag["moved"] and (abs(x - drag["x0"]) > TAP_SLOP or abs(y - drag["y0"]) > TAP_SLOP):
      drag["moved"] = True

    if drag["moved"] and kind in ("move", "up"):
      mode = drag["mode"]
      if mode == "body":
        self._scroll_y = max(0.0, min(self._max_scroll_y, self._scroll_y - dy))
      elif mode == "section":
        self._section_scroll_x = max(0.0, min(self._max_section_scroll_x, self._section_scroll_x - dx))
      elif mode == "subpage":
        self._subpage_scroll_x = max(0.0, min(self._max_subpage_scroll_x, self._subpage_scroll_x - dx))
      elif mode == "choice":
        self._choice_scroll_y = max(0.0, min(self._max_choice_scroll_y, self._choice_scroll_y - dy))

    if kind == "up":
      moved = drag["moved"]
      self._drag = None
      if not moved:
        self._handle_tap(x, y, snap, bp)
    return True

  def _classify_drag(self, x: float, y: float, snap: SettingsSnapshot, bp: str) -> str:
    if snap.pending_confirm is not None:
      return "modal"
    if self._editor_row_index is not None and snap.page_data is not None:
      rows = snap.page_data.get("rows") or []
      if 0 <= self._editor_row_index < len(rows):
        row = rows[self._editor_row_index]
        ctrl = row_control(row)
        if ctrl == "slider":
          ml = editor_modal_layout(self.width, self.height, row, bp)
          if ml.slider_rect is not None and ml.slider_rect.contains(x, y):
            return "slider"
          return "modal"
        if ctrl == "select":
          choices = [str(c) for c in (presented_row(row).get("choices") or ())]
          cl = choice_modal_layout(self.width, self.height, choices, bp, self._choice_scroll_y)
          if cl.list_rect.contains(x, y):
            return "choice"
          return "modal"
    layout, _, _, _, _ = self._layout_for_snapshot(snap)
    if layout.section_bar.contains(x, y):
      return "section"
    if layout.subpage_bar.height > 0 and layout.subpage_bar.contains(x, y):
      return "subpage"
    if layout.body.contains(x, y):
      return "body"
    return "tap"

  def _update_slider_draft(self, x: float, snap: SettingsSnapshot, bp: str) -> None:
    if self._editor_row_index is None or snap.page_data is None:
      return
    rows = snap.page_data.get("rows") or []
    if not (0 <= self._editor_row_index < len(rows)):
      return
    row = rows[self._editor_row_index]
    if not row.get("available"):
      return
    ml = editor_modal_layout(self.width, self.height, row, bp)
    if ml.slider_rect is None:
      return
    p_row = presented_row(row)
    bounds = numeric_bounds(p_row)
    if not bounds:
      return
    track_x = ml.slider_rect.x + 12.0
    track_w = max(1.0, ml.slider_rect.width - 24.0)
    ratio = max(0.0, min(1.0, (x - track_x) / track_w))
    raw_disp = bounds["min"] + ratio * (bounds["max"] - bounds["min"])
    snapped = snap_numeric(raw_disp, bounds)
    if snapped is not None:
      self._editor_draft = to_raw_slider_value(row, snapped)

  def _commit_slider_draft(self, snap: SettingsSnapshot) -> None:
    if self._editor_draft is None or self._editor_row_index is None or snap.page_data is None:
      self._editor_draft = None
      return
    rows = snap.page_data.get("rows") or []
    if 0 <= self._editor_row_index < len(rows):
      row = rows[self._editor_row_index]
      draft, self._editor_draft = self._editor_draft, None
      if str(draft) != str(row.get("value")) and row.get("available"):
        self.client.commit_value(
          str(snap.page_data.get("page") or self._page_id),
          str(snap.page_data.get("view") or ""),
          self._editor_row_index,
          draft,
          str(row.get("label") or ""),
        )
    else:
      self._editor_draft = None

  def _handle_tap(self, x: float, y: float, snap: SettingsSnapshot, bp: str) -> None:
    if snap.pending_confirm is not None:
      cm = confirm_modal_layout(self.width, self.height, bp)
      if cm.cancel_btn.contains(x, y) or not cm.modal.contains(x, y):
        self.client.cancel_pending()
      elif cm.confirm_btn.contains(x, y):
        self.client.confirm_pending()
      return

    if self._editor_row_index is not None and snap.page_data is not None:
      rows = snap.page_data.get("rows") or []
      if 0 <= self._editor_row_index < len(rows):
        row = rows[self._editor_row_index]
        ctrl = row_control(row)
        page_id = str(snap.page_data.get("page") or self._page_id)
        view_id = str(snap.page_data.get("view") or "")
        avail = bool(row.get("available"))
        if ctrl == "slider":
          ml = editor_modal_layout(self.width, self.height, row, bp)
          if ml.close_btn.contains(x, y) or ml.done_btn.contains(x, y) or not ml.modal.contains(x, y):
            self._editor_row_index = None
            self._editor_draft = None
            return
          if avail and ml.minus_btn is not None and ml.minus_btn.contains(x, y):
            nxt = step_numeric(row, -1)
            if nxt is not None:
              self.client.commit_value(page_id, view_id, self._editor_row_index, nxt, str(row.get("label") or ""))
            return
          if avail and ml.plus_btn is not None and ml.plus_btn.contains(x, y):
            nxt = step_numeric(row, 1)
            if nxt is not None:
              self.client.commit_value(page_id, view_id, self._editor_row_index, nxt, str(row.get("label") or ""))
            return
          for raw_val, _, rect in ml.preset_btns:
            if avail and rect.contains(x, y):
              self.client.commit_value(page_id, view_id, self._editor_row_index, raw_val, str(row.get("label") or ""))
              return
          if ml.test_sound_btn is not None and ml.test_sound_btn.contains(x, y) and row.get("previewSound"):
            self.client.preview_sound(str(row["previewSound"]))
            return
          if avail and ml.default_btn is not None and ml.default_btn.contains(x, y):
            self.client.reset_default(page_id, view_id, self._editor_row_index, str(row.get("label") or ""))
            return
          return
        if ctrl == "select":
          choices = [str(c) for c in (presented_row(row).get("choices") or ())]
          cl = choice_modal_layout(self.width, self.height, choices, bp, self._choice_scroll_y, has_default=show_default_button(row))
          if cl.close_btn.contains(x, y) or cl.done_btn.contains(x, y) or not cl.modal.contains(x, y):
            self._editor_row_index = None
            return
          if avail and cl.default_btn is not None and cl.default_btn.contains(x, y):
            self.client.reset_default(page_id, view_id, self._editor_row_index, str(row.get("label") or ""))
            self._editor_row_index = None
            return
          if avail and cl.list_rect.contains(x, y):
            for choice, rect in cl.choice_btns:
              if rect.contains(x, y):
                self.client.commit_value(page_id, view_id, self._editor_row_index, choice, str(row.get("label") or ""))
                self._editor_row_index = None
                return
          return

    layout, sections, _, sec_chips, sub_chips = self._layout_for_snapshot(snap)
    if not layout.drawer.contains(x, y) or layout.close_btn.contains(x, y):
      self.close_drawer()
      return

    if layout.back_btn is not None and layout.back_btn.contains(x, y) and self._parent_stack:
      parent = self._parent_stack.pop()
      self._page_id = parent
      self._scroll_y = 0.0
      self.client.load_page(parent)
      return

    if layout.mode_btn.contains(x, y):
      nxt_mode = "simple" if snap.settings_mode == "advanced" else "advanced"
      self.client.set_mode(nxt_mode)
      return

    for rect, tools in ((layout.toggles_tab, False), (layout.tools_tab, True)):
      if rect.contains(x, y):
        self._switch_tab(tools, sections)
        return

    if layout.section_bar.contains(x, y) and self._in_tools():
      for chip in sec_chips:
        if chip.rect.contains(x, y):
          self._page_id = chip.item_id
          self._parent_stack.clear()
          self._scroll_y = 0.0
          self.client.load_page(chip.item_id)
          return
      return

    if layout.section_bar.contains(x, y):
      for chip in sec_chips:
        if chip.rect.contains(x, y):
          sec = next((s for s in sections if s["id"] == chip.item_id), None)
          if sec is not None:
            self._section_id = sec["id"]
            first_page = sec["pages"][0]["id"]
            self._page_id = first_page
            self._parent_stack.clear()
            self._scroll_y = 0.0
            self._subpage_scroll_x = 0.0
            self.client.load_page(first_page)
          return
      return

    if layout.subpage_bar.height > 0 and layout.subpage_bar.contains(x, y):
      for chip in sub_chips:
        if chip.rect.contains(x, y):
          self._page_id = chip.item_id
          self._parent_stack.clear()
          self._scroll_y = 0.0
          self.client.load_page(chip.item_id)
          return
      return

    if self._retry_btn is not None and self._retry_btn.contains(x, y):
      self.client.retry()
      return

    if not layout.body.contains(x, y) or snap.page_data is None:
      return

    entries = self._visible_entries(snap)
    cards, _ = layout_cards(
      entries,
      layout.body,
      columns=layout.columns,
      compact=layout.breakpoint == "compact",
      scroll_y=self._scroll_y,
    )
    page_id = str(snap.page_data.get("page") or self._page_id)
    view_id = str(snap.page_data.get("view") or "")
    for card in cards:
      if not card.rect.contains(x, y):
        continue
      row = card.row
      avail = bool(row.get("available"))
      if card.heading_btn is not None and card.heading_btn.contains(x, y):
        h_key = str(row.get("_heading_key") or "")
        if h_key in self._open_headings:
          self._open_headings.remove(h_key)
        else:
          self._open_headings.add(h_key)
        return
      if avail and card.default_btn is not None and card.default_btn.contains(x, y):
        self.client.reset_default(page_id, view_id, card.row_index, str(row.get("label") or ""))
        return
      if avail and card.control == "switch" and card.toggle_hit is not None and card.toggle_hit.contains(x, y):
        nxt = "Off" if row.get("value") == "On" else "On"
        self.client.commit_value(page_id, view_id, card.row_index, nxt, str(row.get("label") or ""))
        return
      if avail and card.control == "slider":
        if card.minus_btn is not None and card.minus_btn.contains(x, y):
          nxt = step_numeric(row, -1)
          if nxt is not None:
            self.client.commit_value(page_id, view_id, card.row_index, nxt, str(row.get("label") or ""))
          return
        if card.plus_btn is not None and card.plus_btn.contains(x, y):
          nxt = step_numeric(row, 1)
          if nxt is not None:
            self.client.commit_value(page_id, view_id, card.row_index, nxt, str(row.get("label") or ""))
          return
        if card.value_btn is not None and card.value_btn.contains(x, y):
          self._editor_row_index = card.row_index
          self._editor_draft = None
          return
      if avail and card.control == "select":
        if card.choice_btns:
          for choice, rect in card.choice_btns:
            if rect.contains(x, y):
              self.client.commit_value(page_id, view_id, card.row_index, choice, str(row.get("label") or ""))
              return
        elif card.action_btn is not None and card.action_btn.contains(x, y):
          self._editor_row_index = card.row_index
          self._choice_scroll_y = 0.0
          return
      if card.control == "group" and card.action_btn is not None and card.action_btn.contains(x, y) and row.get("page"):
        self._parent_stack.append(page_id)
        self._page_id = str(row["page"])
        self._scroll_y = 0.0
        self.client.load_page(self._page_id)
        return
      if avail and card.control == "action" and card.action_btn is not None and card.action_btn.contains(x, y):
        if (local := self.local_actions.get(row.get("localAction"))) is not None:
          status = (snap.page_data or {}).get("toolStatus")
          self.close_drawer()
          local(status)
        elif row.get("confirm"):
          self.client.preview_confirm(page_id, view_id, card.row_index, 0, str(row.get("label") or ""))
        elif row.get("repairValue"):
          self.client.commit_value(page_id, view_id, card.row_index, row["repairValue"], str(row.get("label") or ""))
        return
      return

