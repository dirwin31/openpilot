"""Layout geometry and Galaxy row presentation helpers for the StarPort settings drawer."""

from __future__ import annotations

from dataclasses import dataclass
import math

from openpilot.starpilot.galaxy.settings_manifest import HIDDEN_PIP_ROW_LABELS, HIDDEN_PIP_ROW_PREFIXES


@dataclass(frozen=True)
class Rect:
  x: float
  y: float
  width: float
  height: float

  @property
  def right(self) -> float:
    return self.x + self.width

  @property
  def bottom(self) -> float:
    return self.y + self.height

  @property
  def cx(self) -> float:
    return self.x + self.width / 2

  @property
  def cy(self) -> float:
    return self.y + self.height / 2

  def contains(self, px: float, py: float) -> bool:
    return self.x <= px < self.right and self.y <= py < self.bottom


@dataclass(frozen=True)
class DrawerLayout:
  breakpoint: str
  columns: int
  drawer: Rect
  header: Rect
  back_btn: Rect | None
  logo_rect: Rect
  title_rect: Rect
  status_pill: Rect | None
  mode_btn: Rect
  close_btn: Rect
  section_bar: Rect
  subpage_bar: Rect
  body: Rect
  toggles_tab: Rect = Rect(0.0, 0.0, 0.0, 0.0)  # the Toggles | Tools switch in the header
  tools_tab: Rect = Rect(0.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class ChipLayout:
  item_id: str
  label: str
  icon: str
  rect: Rect


@dataclass(frozen=True)
class CardLayout:
  row_index: int
  row: dict
  control: str
  rect: Rect
  stacked: bool = False
  heading_btn: Rect | None = None
  toggle_hit: Rect | None = None
  minus_btn: Rect | None = None
  value_btn: Rect | None = None
  plus_btn: Rect | None = None
  default_btn: Rect | None = None
  action_btn: Rect | None = None
  choice_btns: tuple[tuple[str, Rect], ...] = ()


@dataclass(frozen=True)
class EditorModalLayout:
  modal: Rect
  close_btn: Rect
  minus_btn: Rect | None
  plus_btn: Rect | None
  slider_rect: Rect | None
  preset_btns: tuple[tuple[object, str, Rect], ...]
  test_sound_btn: Rect | None
  default_btn: Rect | None
  done_btn: Rect


@dataclass(frozen=True)
class ChoiceModalLayout:
  modal: Rect
  close_btn: Rect
  list_rect: Rect
  choice_btns: tuple[tuple[str, Rect], ...]
  content_height: float
  default_btn: Rect | None
  done_btn: Rect


@dataclass(frozen=True)
class ConfirmModalLayout:
  modal: Rect
  cancel_btn: Rect
  confirm_btn: Rect


TAB_WIDTH = 164.0


def breakpoint_for(width: int, height: int) -> str:
  aspect = width / max(1, height)
  if aspect >= 2.15:
    return "wide"
  if aspect >= 1.25:
    return "standard"
  return "compact"


def gear_rect(width: int) -> Rect:
  """Top-right Settings pill above Standby's panel."""
  pill_w, pill_h = 268.0, 96.0
  return Rect(max(30.0, width - 30.0 - pill_w), 22.0, pill_w, pill_h)


def drawer_layout(width: int, height: int, *, has_subpages: bool, has_back: bool) -> DrawerLayout:
  bp = breakpoint_for(width, height)
  if bp == "wide":
    dw = min(width - 120.0, 2480.0)
    dh = height - 80.0
    cols = 2
  elif bp == "standard":
    dw = width - 96.0
    dh = height - 80.0
    cols = 1
  else:
    dw = width - 64.0
    dh = height - 96.0
    cols = 1

  dx = (width - dw) / 2.0
  dy = (height - dh) / 2.0
  drawer = Rect(dx, dy, dw, dh)
  header = Rect(dx, dy, dw, 112.0)

  pad_x = 28.0
  btn_y = header.y + 19.0
  btn_h = 74.0

  close_w = 186.0
  close_btn = Rect(header.right - pad_x - close_w, btn_y, close_w, btn_h)
  mode_w = 214.0
  mode_btn = Rect(close_btn.x - 16.0 - mode_w, btn_y, mode_w, btn_h)

  status_pill: Rect | None = None
  right_edge = mode_btn.x
  if bp != "compact":
    status_w = 220.0
    status_pill = Rect(mode_btn.x - 16.0 - status_w, header.y + 24.0, status_w, 64.0)
    right_edge = status_pill.x

  cursor_x = header.x + pad_x
  back_btn: Rect | None = None
  if has_back:
    back_btn = Rect(cursor_x, btn_y, 156.0, btn_h)
    cursor_x = back_btn.right + 16.0

  logo_size = 68.0
  logo_rect = Rect(cursor_x, header.y + (header.height - logo_size) / 2.0, logo_size, logo_size)
  cursor_x = logo_rect.right + 20.0
  # Toggles | Tools: one rounded switch; each half is a full-height touch target.
  tab_w = TAB_WIDTH
  toggles_tab = Rect(cursor_x, btn_y, tab_w, btn_h)
  tools_tab = Rect(toggles_tab.right, btn_y, tab_w, btn_h)
  cursor_x = tools_tab.right + 24.0
  title_w = right_edge - cursor_x - 20.0
  # The page title only shows where it has room; the tabs and the row below already say where you are.
  title_rect = Rect(cursor_x, header.y + 12.0, title_w if title_w >= 160.0 else 0.0, header.height - 24.0)

  section_bar = Rect(dx, header.bottom, dw, 104.0)
  subpage_h = 88.0 if has_subpages else 0.0
  subpage_bar = Rect(dx, section_bar.bottom, dw, subpage_h)
  body_top = subpage_bar.bottom + 16.0
  body = Rect(dx + 24.0, body_top, dw - 48.0, max(120.0, drawer.bottom - body_top - 20.0))

  return DrawerLayout(
    breakpoint=bp,
    columns=cols,
    drawer=drawer,
    header=header,
    back_btn=back_btn,
    logo_rect=logo_rect,
    title_rect=title_rect,
    status_pill=status_pill,
    mode_btn=mode_btn,
    close_btn=close_btn,
    section_bar=section_bar,
    subpage_bar=subpage_bar,
    body=body,
    toggles_tab=toggles_tab,
    tools_tab=tools_tab,
  )


def layout_chips(
  items: list[tuple[str, str, str]],
  bar: Rect,
  *,
  chip_height: float,
  has_icons: bool,
  scroll_x: float = 0.0,
  measure_fn=None,
) -> tuple[list[ChipLayout], float]:
  """Position horizontally scrollable pill tabs inside `bar`."""
  if bar.height <= 0 or not items:
    return [], 0.0
  pad_x = 24.0
  gap = 16.0
  cy = bar.y + (bar.height - chip_height) / 2.0
  x = bar.x + pad_x - scroll_x
  total = pad_x * 2.0
  chips: list[ChipLayout] = []
  for idx, (item_id, label, icon) in enumerate(items):
    text_w = float(measure_fn(label)) if measure_fn is not None else len(label) * 19.0
    extra = (36.0 + 14.0) if (has_icons and icon) else 0.0
    chip_w = max(144.0, text_w + 56.0 + extra)
    chips.append(ChipLayout(item_id=item_id, label=label, icon=icon, rect=Rect(x, cy, chip_w, chip_height)))
    x += chip_w + gap
    total += chip_w + (gap if idx + 1 < len(items) else 0.0)
  return chips, total


def _finite_number(value) -> float | None:
  if value in ("", None) or isinstance(value, bool):
    return None
  try:
    num = float(value)
  except (TypeError, ValueError):
    return None
  return num if math.isfinite(num) else None


def numeric_bounds(row: dict) -> dict | None:
  lo = _finite_number(row.get("minimum"))
  hi = _finite_number(row.get("maximum"))
  step = _finite_number(row.get("step"))
  if lo is None or hi is None or step is None or hi <= lo or step <= 0:
    return None
  choices = row.get("choices") or ()
  auto = "Auto" in choices
  bounds = {"min": lo, "max": hi, "step": step, "auto": auto, "numeric_max": hi}
  if auto:
    numeric_max = snap_numeric(hi, bounds)
    if numeric_max is None:
      return None
    bounds["numeric_max"] = numeric_max
    bounds["max"] = round(numeric_max + step, 8)
  return bounds


def snap_numeric(value, bounds: dict | None) -> float | None:
  if not bounds:
    return None
  num = _finite_number(value)
  if num is None:
    return None
  lo, hi, step = bounds["min"], bounds["max"], bounds["step"]
  last_step = math.floor((hi - lo) / step + 1e-9)
  if round(lo + last_step * step, 8) > hi:
    last_step -= 1
  idx = max(0, min(last_step, math.floor((num - lo) / step + 0.5)))
  return round(lo + idx * step, 8)


def lane_strength_display(value, row: dict):
  raw = _finite_number(value)
  lo = _finite_number(row.get("minimum"))
  hi = _finite_number(row.get("maximum"))
  if raw is None or lo is None or hi is None or lo >= 100 or hi <= 100:
    return value
  scaled = 1.0 + (raw - lo) * 4.0 / (100.0 - lo) if raw <= 100.0 else 5.0 + (raw - 100.0) * 5.0 / (hi - 100.0)
  return round(scaled, 2)


def lane_strength_saved(value, row: dict) -> int | None:
  display = _finite_number(value)
  lo = _finite_number(row.get("minimum"))
  hi = _finite_number(row.get("maximum"))
  if display is None or lo is None or hi is None or not 1.0 <= display <= 10.0:
    return None
  raw = lo + (display - 1.0) * (100.0 - lo) / 4.0 if display <= 5.0 else 100.0 + (display - 5.0) * (hi - 100.0) / 5.0
  return math.floor(raw + 0.5)


def presented_row(row: dict) -> dict:
  scale = row.get("displayScale")
  if scale == "selected-profile":
    def disp(v):
      return "Normal" if v == "StarPilot Default" else v

    return {
      **row,
      "value": disp(row.get("value")),
      "defaultValue": disp(row.get("defaultValue")),
      "choices": [c for c in (row.get("choices") or ()) if c != "StarPilot Default"],
    }
  if scale == "lane-strength":
    default_val = row.get("defaultValue")
    step = _finite_number(row.get("step")) or 0.0
    return {
      **row,
      "value": lane_strength_display(row.get("value"), row),
      "defaultValue": None if default_val is None else lane_strength_display(default_val, row),
      "minimum": 1,
      "maximum": 10,
      "step": 1 if step > 0 else 0,
      "unit": "",
      "reason": "1–10; 5 is normal. Lower reduces centering; higher strengthens it" if row.get("available") else row.get("reason", ""),
    }
  return row


def row_control(row: dict) -> str:
  if row.get("heading"):
    return "heading"
  if row.get("page"):
    return "group"
  if row.get("confirm") or row.get("repairValue"):
    return "action"
  choices = row.get("choices") or ()
  val = row.get("value")
  if len(choices) == 2 and set(choices) == {"Off", "On"} and val in choices:
    return "switch"
  if numeric_bounds(row) is not None and (_finite_number(val) is not None or (val == "Auto" and "Auto" in choices)):
    return "slider"
  if choices and val in choices:
    return "select"
  return "readout"


def is_hidden_row(row: dict, manifest: dict | None, prev_row: dict | None, page_id: str) -> bool:
  label = str(row.get("label") or "")
  labels = (manifest or {}).get("hiddenRowLabels") or HIDDEN_PIP_ROW_LABELS
  prefixes = (manifest or {}).get("hiddenRowPrefixes") or HIDDEN_PIP_ROW_PREFIXES
  if label in labels or any(label.startswith(prefix) for prefix in prefixes):
    return True
  if page_id in ("sounds", "display") and row.get("repairValue") == "Auto" and prev_row is not None:
    if "Auto" in (prev_row.get("choices") or ()) and row_control(prev_row) == "slider" and label == f"Use Auto {prev_row.get('label')}":
      return True
  return False


def row_visible(row: dict, advanced: bool) -> bool:
  levels = row.get("levels")
  if isinstance(levels, list) and levels:
    return advanced or "simple" in levels
  return row.get("level", "simple") == "simple" or advanced


def page_visible(levels: list[str] | None, advanced: bool) -> bool:
  if not levels:
    return True
  return advanced or "simple" in levels


def display_value_text(row: dict) -> str:
  p = presented_row(row)
  val = p.get("value")
  bounds = numeric_bounds(p)
  if val == "Auto" or (bounds and bounds["auto"] and _finite_number(val) == bounds["max"]):
    return "Auto"
  num = _finite_number(val)
  if num is not None:
    val_str = f"{num:g}"
  else:
    val_str = str(val if val is not None else "")
  unit = str(p.get("unit") or "")
  if not unit or val_str == "Auto":
    return val_str
  return f"{val_str}%" if unit == "%" else f"{val_str} {unit}"


def step_numeric(row: dict, direction: int):
  """Return next valid raw value when stepping by -1 or +1, or None if at limit."""
  p = presented_row(row)
  bounds = numeric_bounds(p)
  if bounds is None or direction not in (-1, 1):
    return None
  cur = bounds["max"] if p.get("value") == "Auto" and bounds["auto"] else _finite_number(p.get("value"))
  if cur is None:
    return None
  next_val = snap_numeric(cur + direction * bounds["step"], bounds)
  if next_val is None:
    return None
  if bounds["auto"] and next_val == bounds["max"]:
    return "Auto"
  if row.get("displayScale") == "lane-strength":
    return lane_strength_saved(next_val, row)
  return int(next_val) if float(next_val).is_integer() and float(bounds["step"]).is_integer() else next_val


def to_raw_slider_value(row: dict, display_val):
  if display_val == "Auto":
    return "Auto"
  p = presented_row(row)
  bounds = numeric_bounds(p)
  if bounds and bounds["auto"] and _finite_number(display_val) == bounds["max"]:
    return "Auto"
  if row.get("displayScale") == "lane-strength":
    return lane_strength_saved(display_val, row)
  num = _finite_number(display_val)
  if num is None:
    return display_val
  if bounds and float(num).is_integer() and float(bounds["step"]).is_integer():
    return int(num)
  return num


def slider_presets(row: dict) -> list[tuple[object, str]]:
  """Return (raw_saved_value, button_label) presets for the Value Editor."""
  p = presented_row(row)
  bounds = numeric_bounds(p)
  if bounds is None:
    return []
  lo, num_max = bounds["min"], bounds["numeric_max"]
  unit = str(p.get("unit") or "")
  if unit == "%" and lo <= 0 and num_max >= 100:
    candidates = [v for v in (0, 25, 50, 75, 100) if lo <= v <= num_max]
  else:
    raw_set = {lo, num_max}
    default_num = _finite_number(p.get("defaultValue"))
    if default_num is not None and lo <= default_num <= num_max:
      raw_set.add(default_num)
    mid = snap_numeric((lo + num_max) / 2.0, bounds)
    if mid is not None and lo <= mid <= num_max:
      raw_set.add(mid)
    if len(raw_set) < 4:
      q1 = snap_numeric(lo + (num_max - lo) * 0.25, bounds)
      if q1 is not None and lo <= q1 <= num_max:
        raw_set.add(q1)
    candidates = sorted(raw_set)[:4]

  result: list[tuple[object, str]] = []
  for c in candidates:
    snapped = snap_numeric(c, bounds)
    if snapped is None:
      continue
    raw_val = to_raw_slider_value(row, snapped)
    lbl = f"{snapped:g}%" if unit == "%" else f"{snapped:g}"
    result.append((raw_val, lbl))
  if bounds["auto"]:
    result.append(("Auto", "Auto"))
  return result


def inline_choices(row: dict) -> bool:
  """Up to three short choices sit in the row as buttons; others open a picker."""
  return len(row.get("choices") or ()) <= 3 and not row.get("picker")


def show_default_button(row: dict) -> bool:
  if not row.get("resetAvailable") or row.get("page"):
    return False
  p = presented_row(row)
  val, default = p.get("value"), p.get("defaultValue")
  if default is None:
    return False
  n_val, n_def = _finite_number(val), _finite_number(default)
  if n_val is not None and n_def is not None:
    return n_val != n_def
  return str(val) != str(default)


def action_button_label(row: dict) -> str:
  if row.get("button"):
    return str(row["button"])
  repair = row.get("repairValue")
  label = str(row.get("label") or "")
  if repair == "Reset":
    return "Reset…"
  if repair:
    return f"Set {repair}"
  if "reset" in label.lower() or "default" in label.lower():
    return "Reset…"
  return "Run…"


def layout_cards(
  entries: list[tuple[int, dict]],
  body: Rect,
  *,
  columns: int,
  compact: bool,
  scroll_y: float = 0.0,
) -> tuple[list[CardLayout], float]:
  """Position cards inside `body`; `entries` is [(server_row_index, row), ...]."""
  if not entries:
    return [], 0.0

  col_gap = 20.0
  row_gap = 18.0
  col_w = (body.width - (columns - 1) * col_gap) / columns
  cards: list[CardLayout] = []
  y = body.y - scroll_y
  content_start_y = body.y - scroll_y

  idx = 0
  while idx < len(entries):
    row_index, row = entries[idx]
    ctrl = row_control(row)
    if ctrl == "heading":
      h_rect = Rect(body.x, y, body.width, 76.0)
      cards.append(CardLayout(
        row_index=row_index,
        row=row,
        control="heading",
        rect=h_rect,
        heading_btn=h_rect if row.get("collapsed") is not None else None,
      ))
      y += 76.0 + row_gap
      idx += 1
      continue

    batch = []
    while idx < len(entries) and len(batch) < columns and row_control(entries[idx][1]) != "heading":
      batch.append(entries[idx])
      idx += 1

    def stacked(row: dict) -> bool:
      ctrl = row_control(row)
      return compact and (ctrl == "slider" or (ctrl == "select" and inline_choices(row)))

    row_h = max(216.0 if stacked(b_row) else 144.0 for _, b_row in batch)

    for col_i, (b_idx, b_row) in enumerate(batch):
      b_ctrl = row_control(b_row)
      b_choices = b_row.get("choices") or ()
      is_stacked = stacked(b_row)
      cx = body.x + col_i * (col_w + col_gap)
      c_rect = Rect(cx, y, col_w, row_h)

      toggle_hit: Rect | None = None
      minus_btn: Rect | None = None
      value_btn: Rect | None = None
      plus_btn: Rect | None = None
      default_btn: Rect | None = None
      action_btn: Rect | None = None
      choice_btns: list[tuple[str, Rect]] = []

      pad_r = 24.0
      ctrl_cy = c_rect.bottom - 52.0 if is_stacked else c_rect.cy
      btn_h = 74.0
      btn_y = ctrl_cy - btn_h / 2.0

      if b_ctrl == "switch":
        toggle_hit = c_rect
        if show_default_button(b_row):
          default_btn = Rect(c_rect.right - pad_r - 116.0 - 22.0 - 80.0 - 16.0 - 134.0, c_rect.cy - 36.0, 134.0, 72.0)
      elif b_ctrl == "slider":
        if is_stacked:
          step_w = 104.0
          val_x = c_rect.x + 24.0 + step_w + 14.0
          val_w = max(120.0, c_rect.width - 48.0 - 2.0 * step_w - 28.0)
          minus_btn = Rect(c_rect.x + 24.0, btn_y, step_w, btn_h)
          value_btn = Rect(val_x, btn_y, val_w, btn_h)
          plus_btn = Rect(value_btn.right + 14.0, btn_y, step_w, btn_h)
        else:
          step_w = 84.0
          val_w = 158.0
          plus_btn = Rect(c_rect.right - pad_r - step_w, btn_y, step_w, btn_h)
          value_btn = Rect(plus_btn.x - 12.0 - val_w, btn_y, val_w, btn_h)
          minus_btn = Rect(value_btn.x - 12.0 - step_w, btn_y, step_w, btn_h)
      elif b_ctrl == "select":
        if inline_choices(b_row):
          gaps = (len(b_choices) - 1) * 12.0
          if is_stacked:
            pill_w = (c_rect.width - 48.0 - gaps) / len(b_choices)
            start_x = c_rect.x + 24.0
          else:
            pill_w = 128.0
            start_x = c_rect.right - pad_r - len(b_choices) * pill_w - gaps
          for ci, choice in enumerate(b_choices):
            choice_btns.append((str(choice), Rect(start_x + ci * (pill_w + 12.0), btn_y, pill_w, btn_h)))
        else:
          action_btn = c_rect
      elif b_ctrl in ("group", "action"):
        action_btn = Rect(c_rect.right - pad_r - 196.0, c_rect.cy - 37.0, 196.0, 74.0)

      cards.append(CardLayout(
        row_index=b_idx,
        row=b_row,
        control=b_ctrl,
        rect=c_rect,
        stacked=is_stacked,
        toggle_hit=toggle_hit,
        minus_btn=minus_btn,
        value_btn=value_btn,
        plus_btn=plus_btn,
        default_btn=default_btn,
        action_btn=action_btn,
        choice_btns=tuple(choice_btns),
      ))
    y += row_h + row_gap

  total_height = max(0.0, (y - row_gap) - content_start_y)
  return cards, total_height


def editor_modal_layout(width: int, height: int, row: dict, bp: str) -> EditorModalLayout:
  mw = min(width - 48.0, 960.0) if bp != "compact" else width - 44.0
  presets = slider_presets(row)
  has_sound = bool(row.get("previewSound"))
  mh = 560.0 + (104.0 if presets else 0.0) + (96.0 if has_sound else 0.0)
  mh = min(mh, height - 60.0)
  mx = (width - mw) / 2.0
  my = (height - mh - 24.0) if bp == "compact" else (height - mh) / 2.0
  modal = Rect(mx, my, mw, mh)

  close_btn = Rect(modal.right - 28.0 - 76.0, modal.y + 24.0, 76.0, 76.0)
  pad = 32.0
  inner_w = mw - pad * 2.0

  step_y = modal.y + 150.0
  step_w, step_h = 148.0, 110.0
  minus_btn = Rect(modal.x + pad, step_y, step_w, step_h)
  plus_btn = Rect(modal.right - pad - step_w, step_y, step_w, step_h)

  slider_rect = Rect(modal.x + pad, step_y + step_h + 26.0, inner_w, 64.0)
  cursor_y = slider_rect.bottom + 22.0

  preset_btns: list[tuple[object, str, Rect]] = []
  if presets:
    gap = 14.0
    pw = (inner_w - (len(presets) - 1) * gap) / len(presets)
    for idx, (raw_val, lbl) in enumerate(presets):
      preset_btns.append((raw_val, lbl, Rect(modal.x + pad + idx * (pw + gap), cursor_y, pw, 82.0)))
    cursor_y += 82.0 + 18.0

  test_sound_btn: Rect | None = None
  if has_sound:
    test_sound_btn = Rect(modal.x + pad, cursor_y, inner_w, 80.0)
    cursor_y += 80.0 + 18.0

  footer_y = modal.bottom - 24.0 - 84.0
  done_w = 220.0
  done_btn = Rect(modal.right - pad - done_w, footer_y, done_w, 84.0)
  default_btn = Rect(modal.x + pad, footer_y, 260.0, 84.0) if show_default_button(row) else None

  return EditorModalLayout(
    modal=modal,
    close_btn=close_btn,
    minus_btn=minus_btn,
    plus_btn=plus_btn,
    slider_rect=slider_rect,
    preset_btns=tuple(preset_btns),
    test_sound_btn=test_sound_btn,
    default_btn=default_btn,
    done_btn=done_btn,
  )


def choice_modal_layout(
  width: int,
  height: int,
  choices: list[str],
  bp: str,
  scroll_y: float = 0.0,
  *,
  has_default: bool = False,
) -> ChoiceModalLayout:
  mw = min(width - 48.0, 920.0) if bp != "compact" else width - 44.0
  mh = min(height - 64.0, 260.0 + len(choices) * 104.0)
  mx = (width - mw) / 2.0
  my = (height - mh - 24.0) if bp == "compact" else (height - mh) / 2.0
  modal = Rect(mx, my, mw, mh)
  pad = 32.0
  close_btn = Rect(modal.right - 28.0 - 76.0, modal.y + 24.0, 76.0, 76.0)
  footer_y = modal.bottom - 24.0 - 84.0
  done_btn = Rect(modal.right - pad - 220.0, footer_y, 220.0, 84.0)
  default_btn = Rect(modal.x + pad, footer_y, 260.0, 84.0) if has_default else None

  list_top = modal.y + 122.0
  list_rect = Rect(modal.x + pad, list_top, mw - pad * 2.0, max(100.0, footer_y - 18.0 - list_top))
  btns: list[tuple[str, Rect]] = []
  row_h = 90.0
  gap = 14.0
  y = list_rect.y - scroll_y
  for choice in choices:
    btns.append((str(choice), Rect(list_rect.x, y, list_rect.width, row_h)))
    y += row_h + gap
  content_height = max(0.0, len(choices) * row_h + max(0, len(choices) - 1) * gap)
  return ChoiceModalLayout(
    modal=modal,
    close_btn=close_btn,
    list_rect=list_rect,
    choice_btns=tuple(btns),
    content_height=content_height,
    default_btn=default_btn,
    done_btn=done_btn,
  )


def confirm_modal_layout(width: int, height: int, bp: str) -> ConfirmModalLayout:
  mw = min(width - 64.0, 880.0) if bp != "compact" else width - 56.0
  mh = 420.0
  modal = Rect((width - mw) / 2.0, (height - mh) / 2.0, mw, mh)
  pad = 32.0
  btn_w = (mw - pad * 2.0 - 20.0) / 2.0
  btn_y = modal.bottom - 28.0 - 88.0
  cancel_btn = Rect(modal.x + pad, btn_y, btn_w, 88.0)
  confirm_btn = Rect(cancel_btn.right + 20.0, btn_y, btn_w, 88.0)
  return ConfirmModalLayout(modal=modal, cancel_btn=cancel_btn, confirm_btn=confirm_btn)

