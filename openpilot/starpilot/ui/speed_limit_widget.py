"""The latest limit, its attention animation and override speed on both screens."""

import math
import time
from typing import cast

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.ui.large_speed_geometry import (CONFIRMATION_SCALE, LARGE_SIGN_SCALE, PHYSICAL_SCALE, PROMPT_SCALE,
                                                         SIGN_HEIGHT, SIGN_WIDTH, cruise_opacity, cruise_scale, cruise_style)
from openpilot.starpilot.ui.onroad_customization import placement
from openpilot.starpilot.ui.onroad_state import (SIGN_PADDING, OnroadState, large_set_speed_shown, manual_slc_confirmation,
                                                 speed_limit_bounds, slc_controls, slc_accept_available)
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
from openpilot.starpilot.ui.speed_limit_pulse import SpeedLimitPulse
from openpilot.starpilot.ui.speed_limit_shapes import SpeedLimitShapes
from openpilot.starpilot.ui.unified_speed_presentation import displayed_adjusted_limit_mps, positive, resolve_unified_speed


INK = rl.Color(241, 246, 243, 255)
MUTED = rl.Color(190, 208, 202, 255)
IN_USE = rl.Color(128, 216, 166, 255)
OVERRIDE = rl.Color(214, 188, 240, 255)
REJECT = rl.Color(242, 139, 139, 255)
SOURCE_LABELS = {'dashboard': 'DASH', 'map': 'OSM', 'vision': 'VISION', 'mapbox': 'NAV'}
NUMBER_SIZE, HEADING_SIZE = 70, 26
# Large UI labels (SET, source, offset, status) are read from further away than their numbers need.
LABEL_SCALE = {Profile.LARGE: 36 / 26, Profile.COMPACT: 1.}
# The large Vienna ring fills more of its tap area; text inside keeps its proportions to the ring.
VIENNA_SCALE = 1.15
# Ink-centered rows, shared by the portrait sign and the confirmation notice.
HEADING_ROW, NUMBER_ROW = 16.75, 61
# SET, the sign and the large new-limit notice put their number on this row below the card top,
# so the numbers line up in every state and SET never moves.
SHARED_NUMBER_ROW = 85
SET_HEADING_ROW, SET_NUMBER_ROW = SHARED_NUMBER_ROW - (NUMBER_ROW - HEADING_ROW), SHARED_NUMBER_ROW
SET_STATUS_ROW = SHARED_NUMBER_ROW + 40
# Large card rows at 100% scale, shared by SET, the US sign and the closed notice so they line up.
LARGE_HORIZ_ROWS = (52, 132, 212)
LARGE_VERT_SET_ROWS = (32, 108, 174)
LARGE_VERT_SIGN_ROWS = (50, 126, 206)
LARGE_VERT_NOTICE_ROWS = (36, 112, 188, 232)
LARGE_US_OUTLINE = (212, 244)
LARGE_VERT_US_OUTLINE = (212, 232)
LARGE_VIENNA_RING_SCALE = {'horizontal': 1.84, 'vertical': 1.72}


# A soft shade around large text keeps it readable over bright or busy camera views.
HALO = tuple((4 * math.cos(k * math.pi / 4), 4 * math.sin(k * math.pi / 4)) for k in range(8))


def draw_text(fonts, text, role, size, x, y, color=INK):
  if isinstance(color, (tuple, list)):
    color = rl.Color(*color)
  large = fonts.profile == Profile.LARGE
  if large:
    halo = rl.Color(6, 14, 10, round(color.a * .25))
    for dx, dy in HALO:
      fonts.draw(text, role, size, x + dx, y + dy, halo)
  radius = 1.15 if large else 1.
  contour = rl.Color(6, 14, 10, round(color.a * .95))
  for dx, dy in ((-radius, 0), (radius, 0), (0, -radius), (0, radius)):
    fonts.draw(text, role, size, x + dx, y + dy, contour)
  fonts.draw(text, role, size, x, y, color)


def draw_line(profile, start, end, stroke, color):
  radius = 1.4 if profile == Profile.LARGE else 1.
  rl.draw_line_ex(start, end, stroke + 2 * radius, rl.Color(6, 14, 10, round(color.a * .87)))
  rl.draw_line_ex(start, end, stroke, color)


def draw_ink(fonts, text, role, size, x, top, color=INK):
  ink_top, ink_bottom = fonts.vertical_ink(text, role, size)
  draw_text(fonts, text, role, size, x, top - ink_top, color)
  return fonts.measure(text, role, size).width, ink_bottom - ink_top


def draw_speed_row(fonts, text, role, size, center, row, color, reference, *, snap=False):
  # Shared glyph references keep SET and SLC on the same baseline as values change.
  left, right = fonts.horizontal_ink(text, role, size)
  top, bottom = fonts.vertical_ink(reference, role, size)
  x, y = center - (left + right) / 2, row - (top + bottom) / 2
  if snap:
    x, y = round(x), round(y)
  draw_text(fonts, text, role, size, x, y, color)


def sign_text_scale(profile, scale):
  """Sign text is sized for the compact screen and grows with the sign, so it keeps the compact font scale."""
  return scale * Profile.COMPACT.font_scale / profile.font_scale


def draw_set_speed(fonts, shown, center, top, color, *, scale=1.0, style='horizontal'):
  head_row, num_row, _ = LARGE_VERT_SET_ROWS if style == 'vertical' else LARGE_HORIZ_ROWS
  text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * scale)
  draw_speed_row(fonts, 'SET', FontRole.SEMI_BOLD, HEADING_SIZE * LABEL_SCALE[Profile.LARGE] * text_s, center,
                 top + head_row * scale, color, 'SET')
  if shown.max_text == '–':
    half_w = 20 * LARGE_SIGN_SCALE * scale
    draw_line(Profile.LARGE, rl.Vector2(center - half_w, top + num_row * scale),
              rl.Vector2(center + half_w, top + num_row * scale), 5 * LARGE_SIGN_SCALE * scale, color)
  else:
    draw_speed_row(fonts, shown.max_text, FontRole.SET_SPEED, NUMBER_SIZE * text_s, center,
                   top + num_row * scale, color, '0123456789')


def draw_set_status(fonts, label, center, top, color, *, scale=1.0, style='horizontal', row=None, max_width=None):
  _, _, sub_row = LARGE_VERT_SET_ROWS if style == 'vertical' else LARGE_HORIZ_ROWS
  text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * scale)
  size = 22 * LABEL_SCALE[Profile.LARGE] * text_s
  left, right = fonts.horizontal_ink(label, FontRole.MEDIUM, size)
  max_w = max_width or (228 if style == 'vertical' else 196) * scale
  size *= min(1, max_w / max(1, right - left))
  draw_speed_row(fonts, label, FontRole.MEDIUM, size, center, top + sub_row * scale if row is None else row, color, label)


def speed_status(shown):
  """The only status SET shows: the driver's chosen speed winning over the limit."""
  if shown.override_text is None:
    return None
  # SET shows the held speed right above; only a different one, such as a pedal override's, needs repeating.
  return 'OVERRIDE' if shown.override_text == shown.max_text else f'OVERRIDE {shown.override_text}'


def slc_prompt_active(state, profile):
  return state.slc_prompt_open and speed_limit_bounds(profile, state) is not None and manual_slc_confirmation(profile, state)

def set_speed_status(state, profile, shown):
  # An open prompt shows the status as its own context line instead.
  if slc_prompt_active(state, profile):
    return None
  return speed_status(shown)


def set_speed_visible(state, profile):
  return (large_set_speed_shown(state) if profile == Profile.LARGE else
          placement(state.customization, profile, 'max_speed')['enabled'])


class SpeedLimitWidget:
  def __init__(self, fonts: BitmapFonts, profile: Profile):
    self.fonts = fonts
    self.profile = profile
    self.scale = LARGE_SIGN_SCALE if profile == Profile.LARGE else 1
    self.text_scale = sign_text_scale(profile, self.scale)
    self.pulse = SpeedLimitPulse()
    self.shapes = SpeedLimitShapes(self.scale, headless_context=getattr(fonts, '_headless_context', False))

  def close(self):
    self.shapes.close()

  def render(self, state: OnroadState, *, defer_confirmation=False) -> None:
    from openpilot.starpilot.ui.stop_sign_widget import render_stop_sign

    render_stop_sign(self.fonts, state)
    bounds = speed_limit_bounds(self.profile, state)
    now = state.observed_ns / 1e9 if state.observed_ns else time.monotonic()
    self.pulse.update(state, now, visible=bounds is not None)
    if bounds is None:
      return
    if manual_slc_confirmation(self.profile, state):
      if not defer_confirmation:
        self.render_confirmation(state)
      return
    from openpilot.starpilot.ui.onroad_state import horizon_card, horizon_speed_group
    if horizon_speed_group(self.profile, state):
      scale = horizon_card(state).sign_scale
      rl.rl_push_matrix()
      try:
        rl.rl_translatef(bounds[0], bounds[1], 0)
        rl.rl_scalef(scale, scale, 1)
        self._sign(state, (0, 0, 0, 0), now)
      finally:
        rl.rl_pop_matrix()
    else:
      self._sign(state, bounds, now)

  def render_confirmation(self, state: OnroadState, pressed=None):
    bounds = speed_limit_bounds(self.profile, state)
    if bounds is None or not manual_slc_confirmation(self.profile, state):
      return
    now = state.observed_ns / 1e9 if state.observed_ns else time.monotonic()
    self.pulse.update(state, now)
    from openpilot.starpilot.ui.onroad_state import horizon_speed_group
    if self.profile == Profile.LARGE and not horizon_speed_group(self.profile, state):
      # Without the Horizon HUD (StarPort projection) the card draws its own notice.
      self._render_large_confirmation(state, bounds, now, pressed)
      return
    scale = (PROMPT_SCALE if state.slc_prompt_open else CONFIRMATION_SCALE)[self.profile]
    x, y, right, _ = bounds
    width = (right - x) / scale
    shown = resolve_unified_speed(state, confirmation=True)
    source = SOURCE_LABELS.get(shown.source, 'SPEED')
    current_status = (speed_status(resolve_unified_speed(state))
                      if state.slc_prompt_open or not set_speed_visible(state, self.profile) else None)
    white = rl.Color(242, 246, 244, 255)
    secondary = rl.Color(209, 222, 218, 255)

    def text_size(size):
      return size * sign_text_scale(self.profile, scale)

    def ink_width(text, size, role=FontRole.MEDIUM):
      left, right = self.fonts.horizontal_ink(text, role, text_size(size))
      return (right - left) / scale

    def ink_height(label, size, role=FontRole.MEDIUM):
      top, bottom = self.fonts.vertical_ink(label, role, text_size(size))
      return (bottom - top) / scale

    def text(label, size, cx, cy, color=white, role=FontRole.MEDIUM):
      size = text_size(size)
      left, right = self.fonts.horizontal_ink(label, role, size)
      top, bottom = self.fonts.vertical_ink(label, role, size)
      draw_text(self.fonts, label, role, size, x + cx * scale - (left + right) / 2,
                y + cy * scale - (top + bottom) / 2, color)

    if state.slc_prompt_open:
      context = f'Now: {current_status}' if current_status else 'NEW LIMIT'
      context_size = 26 if self.profile == Profile.LARGE else 24
      context_size *= min(1, (width - 24) / max(1, ink_width(context, context_size)))
      text(context, context_size, width / 2, 24, secondary)
      label_size, number_size, detail_size, gap = (30, 58, 26, 8) if self.profile == Profile.LARGE else (26, 50, 24, 6)
      # Reserve the full label height so capitalization does not shift either row.
      heading_height = max(ink_height(label, label_size, FontRole.SEMI_BOLD) for label in ('Accept', 'Reject'))
      number_height = ink_height(shown.proposal_text, number_size, FontRole.SET_SPEED)
      for control in slc_controls(self.profile, state):
        accent = (IN_USE if control.label == 'Accept' else REJECT) if control.enabled else MUTED
        selected = control.enabled and pressed == control.request
        ink = accent if selected or not control.enabled else white
        left = (control.bounds[0] - x) / scale
        top = (control.bounds[1] - y) / scale
        w, h = (control.bounds[2] - control.bounds[0]) / scale, (control.bounds[3] - control.bounds[1]) / scale
        self.shapes.button(x + (left + w / 2) * scale, y + (top + h / 2) * scale, accent,
                           profile=self.profile, scale=scale, pressed=selected)
        start = top + (h - heading_height - gap - number_height) / 2
        text(control.label.upper(), label_size, left + w / 2, start + heading_height / 2, ink, FontRole.SEMI_BOLD)
        detail_y = start + heading_height + gap + number_height / 2
        if control.label == 'Accept':
          # Bind the adjusted proposal to its action, not to the current override or source reading.
          text(shown.proposal_text, number_size, left + w / 2, detail_y, ink, FontRole.SET_SPEED)
        else:
          text('NEW LIMIT', detail_size, left + w / 2, detail_y, ink)
      return

    content_top = y + (12 if self.profile == Profile.LARGE else 8)
    row_origin = (content_top - y) / scale
    large = self.profile == Profile.LARGE
    heading_row, number_row = (SET_HEADING_ROW, SHARED_NUMBER_ROW) if large else (HEADING_ROW, NUMBER_ROW)
    caption_row, hint_row = (131, 161) if large else (110, 136.75)
    source_color = rl.Color(197, 212, 208, 255)
    if current_status:
      source += f' / {current_status}'
    heading = HEADING_SIZE * LABEL_SCALE[self.profile]
    label_size = heading * min(1, (width - 40) / max(1, ink_width(source, heading, FontRole.SEMI_BOLD)))
    label_width = ink_width(source, label_size, FontRole.SEMI_BOLD)
    target = state.speed_limit.pending_adjusted_limit_mps
    if not positive(target):
      target = displayed_adjusted_limit_mps(state.speed_limit)
    direction = (-1 if target > state.speed_mps else 1) if target is not None and state.speed_mps is not None and target != state.speed_mps else 0
    start = (width - label_width - (19.2 if direction else 0)) / 2
    draw_speed_row(self.fonts, source, FontRole.SEMI_BOLD, text_size(label_size),
                   x + (start + label_width / 2) * scale, content_top + heading_row * scale, source_color, source)
    if direction:
      self.shapes.arrow('compact', x + (start + label_width + 12.6) * scale, content_top + (heading_row + .5) * scale,
                        direction, source_color, scale=1.1 * scale)
    nw = ink_width(shown.posted_text, NUMBER_SIZE, FontRole.SET_SPEED)
    offset_size = 32 * LABEL_SCALE[self.profile]
    ow = ink_width(shown.offset_text, offset_size) if shown.offset_text else 0
    start = (width - nw - (10 + ow if ow else 0)) / 2
    draw_speed_row(self.fonts, shown.posted_text, FontRole.SET_SPEED, text_size(NUMBER_SIZE),
                   x + (start + nw / 2) * scale, content_top + number_row * scale, white, '0123456789')
    if ow:
      offset_text = cast(str, shown.offset_text)
      ref_top, ref_bottom = self.fonts.vertical_ink('0123456789', FontRole.SET_SPEED, text_size(NUMBER_SIZE))
      _, ink_bottom = self.fonts.vertical_ink(shown.posted_text, FontRole.SET_SPEED, text_size(NUMBER_SIZE))
      number_bottom = row_origin + number_row + (ink_bottom - (ref_top + ref_bottom) / 2) / scale
      top, bottom = self.fonts.vertical_ink(offset_text, FontRole.MEDIUM, text_size(offset_size))
      text(offset_text, offset_size, start + nw + 10 + ow / 2, number_bottom - (bottom - top) / scale / 2, secondary)
    label = 'NEW LIMIT' if slc_accept_available(state) else 'Unavailable'
    caption = ink_width(label, 30, FontRole.SEMI_BOLD)
    cx = (width - caption - 10) / 2
    strength = self.pulse.confirmation_strength(now)
    accent = rl.Color(214, round(188 + 35 * strength), 240, 255)
    text(label, 30, cx + caption / 2, row_origin + caption_row, accent, FontRole.SEMI_BOLD)
    ax, ay = x + (cx + caption + 8) * scale, content_top + caption_row * scale
    draw_line(self.profile, rl.Vector2(ax - 2 * scale, ay - 4 * scale), rl.Vector2(ax + 2 * scale, ay), 1.5 * scale, accent)
    draw_line(self.profile, rl.Vector2(ax + 2 * scale, ay), rl.Vector2(ax - 2 * scale, ay + 4 * scale), 1.5 * scale, accent)
    if state.slc_wheel_confirmation_available:
      hint_size = 23
      accept, reject = ink_width('ACCEPT', hint_size), ink_width('REJECT', hint_size)
      start = (width - 18 - 4 - accept - 10 - 18 - 4 - reject) / 2
      for left, plus in ((start, True), (start + 18 + 4 + accept + 10, False)):
        self.shapes.wheel_key(plus, x + (left + 9) * scale, content_top + hint_row * scale, scale=scale)
      hint_ink = rl.Color(210, 216, 216, 255)
      text('ACCEPT', hint_size, start + 22 + accept / 2, row_origin + hint_row, hint_ink if slc_accept_available(state) else MUTED)
      text('REJECT', hint_size, start + 18 + 4 + accept + 10 + 22 + reject / 2, row_origin + hint_row, hint_ink)
    else:
      text('Tap to review', 22, width / 2, row_origin + hint_row, secondary)

  def _render_large_confirmation(self, state: OnroadState, bounds, now: float, pressed=None) -> None:
    saved = placement(state.customization, Profile.LARGE, 'cruise_limits')
    s, style, opacity = cruise_scale(saved), cruise_style(saved), cruise_opacity(saved)
    show_max = set_speed_visible(state, Profile.LARGE)
    bx, by, br, _ = bounds
    bw = br - bx
    cx = (bx + br) / 2
    shown = resolve_unified_speed(state, confirmation=True)
    source = SOURCE_LABELS.get(shown.source, 'SPEED')
    current_status = speed_status(resolve_unified_speed(state)) if state.slc_prompt_open or not show_max else None
    white = rl.Color(242, 246, 244, 255)
    secondary = rl.Color(209, 222, 218, 255)
    phys_ts = sign_text_scale(Profile.LARGE, PHYSICAL_SCALE * s)
    text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * s)

    def ink_box(label, role, size):
      l, r = self.fonts.horizontal_ink(label, role, size)
      t, b = self.fonts.vertical_ink(label, role, size)
      return l, r, t, b

    def center_text(label, role, size, tx, ty, color=white):
      l, r, t, b = ink_box(label, role, size)
      draw_text(self.fonts, label, role, size, tx - (l + r) / 2, ty - (t + b) / 2, color)

    if state.slc_prompt_open:
      stacked = style == 'vertical' or not show_max
      if not stacked:
        prefix = f'SET {shown.max_text} / ' if shown.max_text != '–' else ''
        context = f'{prefix}{current_status}' if current_status else f'{prefix}NEW LIMIT' if prefix else 'NEW LIMIT'
        header_y = by + 38 * s
      else:
        context = f'Now: {current_status}' if current_status else 'NEW LIMIT'
        header_y = by + (22 if style == 'vertical' and show_max else 30) * s
      ctx_size = 24 * phys_ts
      cl, cr, _, _ = ink_box(context, FontRole.MEDIUM, ctx_size)
      ctx_size *= min(1, (bw - 24 * s) / max(1e-3, cr - cl))
      center_text(context, FontRole.MEDIUM, ctx_size, cx, header_y, secondary)

      if not stacked:
        label_base, num_base, detail_base, gap = 30, 62, 26, 12 * s
      else:
        label_base, num_base, detail_base, gap = 21, 38, 19, 5 * s
      label_size = label_base * phys_ts
      num_size = num_base * phys_ts
      detail_size = detail_base * phys_ts
      controls = slc_controls(Profile.LARGE, state)
      min_w = min(c.bounds[2] - c.bounds[0] for c in controls) - 24 * s
      min_h = min(c.bounds[3] - c.bounds[1] for c in controls) - 22 * s
      for text_candidate, role, base in (('ACCEPT', FontRole.SEMI_BOLD, 'label'), ('REJECT', FontRole.SEMI_BOLD, 'label'),
                                         (shown.proposal_text, FontRole.SET_SPEED, 'num'), ('NEW LIMIT', FontRole.MEDIUM, 'detail')):
        sz = label_size if base == 'label' else num_size if base == 'num' else detail_size
        l, r, _, _ = ink_box(text_candidate, role, sz)
        fit = min(1, min_w / max(1e-3, r - l))
        if base == 'label':
          label_size *= fit
        elif base == 'num':
          num_size *= fit
        else:
          detail_size *= fit
      h_top = max(tb[1] - tb[0] for lbl in ('ACCEPT', 'REJECT') for tb in [ink_box(lbl, FontRole.SEMI_BOLD, label_size)[2:]])
      nt, nb = ink_box(shown.proposal_text, FontRole.SET_SPEED, num_size)[2:]
      n_h = nb - nt
      if h_top + gap + n_h > min_h:
        shrink = min_h / max(1e-3, h_top + gap + n_h)
        label_size *= shrink
        num_size *= shrink
        detail_size *= shrink
        gap *= shrink
        h_top *= shrink
        n_h *= shrink
      for control in controls:
        accent = (IN_USE if control.label == 'Accept' else REJECT) if control.enabled else MUTED
        selected = control.enabled and pressed == control.request
        ink = accent if selected or not control.enabled else white
        left, top, right, bottom = control.bounds
        w, h = right - left, bottom - top
        bcx, bcy = (left + right) / 2, (top + bottom) / 2
        self.shapes.button(bcx, bcy, accent, profile=Profile.LARGE, scale=s, pressed=selected,
                           width=w, height=h, filled=opacity > 0)
        start = bcy - (h_top + gap + n_h) / 2
        center_text(control.label.upper(), FontRole.SEMI_BOLD, label_size, bcx, start + h_top / 2, ink)
        detail_y = start + h_top + gap + n_h / 2
        if control.label == 'Accept':
          center_text(shown.proposal_text, FontRole.SET_SPEED, num_size, bcx, detail_y, ink)
        else:
          center_text('NEW LIMIT', FontRole.MEDIUM, detail_size, bcx, detail_y, ink)
      return

    head_row, num_row, sub_row, hint_row = LARGE_VERT_NOTICE_ROWS if style == 'vertical' and show_max else (*LARGE_HORIZ_ROWS[:2], 204, 248)
    y_head, y_num, y_sub, y_hint = by + head_row * s, by + num_row * s, by + sub_row * s, by + hint_row * s
    source_color = rl.Color(197, 212, 208, 255)
    if current_status:
      source += f' / {current_status}'
    target = state.speed_limit.pending_adjusted_limit_mps
    if not positive(target):
      target = displayed_adjusted_limit_mps(state.speed_limit)
    direction = (-1 if target > state.speed_mps else 1) if target is not None and state.speed_mps is not None and target != state.speed_mps else 0
    arrow_scale = LARGE_SIGN_SCALE * s
    h_size = HEADING_SIZE * LABEL_SCALE[Profile.LARGE] * text_s
    hl, hr, _, _ = ink_box(source, FontRole.SEMI_BOLD, h_size)
    arrow_gap, arrow_w = (6 * arrow_scale, 12 * arrow_scale) if direction else (0., 0.)
    max_head_w = bw - 28 * s
    if hr - hl + arrow_gap + arrow_w > max_head_w:
      fit = max_head_w / max(1e-3, hr - hl + arrow_gap + arrow_w)
      h_size *= fit
      arrow_scale *= fit
      arrow_gap *= fit
      arrow_w *= fit
      hl, hr, _, _ = ink_box(source, FontRole.SEMI_BOLD, h_size)
    head_start = cx - (hr - hl + arrow_gap + arrow_w) / 2
    draw_speed_row(self.fonts, source, FontRole.SEMI_BOLD, h_size, head_start + (hr - hl) / 2, y_head, source_color, source)
    if direction:
      self.shapes.arrow('compact', head_start + (hr - hl) + arrow_gap + arrow_w / 2, y_head + .5 * s,
                        direction, source_color, scale=arrow_scale)

    num_size = NUMBER_SIZE * text_s
    pl, pr, _, p_bot = ink_box(shown.posted_text, FontRole.SET_SPEED, num_size)
    if pr - pl > bw - 28 * s:
      num_size *= (bw - 28 * s) / max(1e-3, pr - pl)
      pl, pr, _, p_bot = ink_box(shown.posted_text, FontRole.SET_SPEED, num_size)
    ref_top, ref_bot = self.fonts.vertical_ink('0123456789', FontRole.SET_SPEED, num_size)
    p_draw_x = cx - (pl + pr) / 2
    p_draw_y = y_num - (ref_top + ref_bot) / 2
    if shown.offset_text:
      offset_text = shown.offset_text
      offset_size = 22 * text_s
      gap_px = 5 * s
      max_right = br - 12 * s
      ol, or_, o_top, o_bot = ink_box(offset_text, FontRole.MEDIUM, offset_size)
      ow = or_ - ol
      avail = max_right - (p_draw_x + pr + gap_px)
      if ow > avail:
        min_off = 11 * text_s
        min_scale = min(1.0, min_off / max(1e-3, offset_size))
        if avail >= ow * min_scale and avail > 10 * s:
          offset_size *= avail / max(1e-3, ow)
        else:
          offset_size *= min_scale
        ol, or_, o_top, o_bot = ink_box(offset_text, FontRole.MEDIUM, offset_size)
        overflow = p_draw_x + pr + gap_px + (or_ - ol) - max_right
        if overflow > 0:
          p_draw_x = max(bx + 12 * s - pl, p_draw_x - overflow)
      draw_text(self.fonts, shown.posted_text, FontRole.SET_SPEED, num_size, p_draw_x, p_draw_y, white)
      draw_text(self.fonts, offset_text, FontRole.MEDIUM, offset_size,
                p_draw_x + pr + gap_px - ol, (p_draw_y + p_bot) - o_bot, secondary)
    else:
      draw_text(self.fonts, shown.posted_text, FontRole.SET_SPEED, num_size, p_draw_x, p_draw_y, white)

    label = 'NEW LIMIT' if slc_accept_available(state) else 'Unavailable'
    cap_size = 22 * LABEL_SCALE[Profile.LARGE] * text_s
    cl, cr, _, _ = ink_box(label, FontRole.SEMI_BOLD, cap_size)
    cap_w = cr - cl
    chev_gap, chev_w = 8 * s, 5 * s
    if cap_w + chev_gap + chev_w > bw - 28 * s:
      cap_size *= (bw - 28 * s - chev_gap - chev_w) / max(1e-3, cap_w)
      cl, cr, _, _ = ink_box(label, FontRole.SEMI_BOLD, cap_size)
      cap_w = cr - cl
    strength = self.pulse.confirmation_strength(now)
    accent = rl.Color(214, round(188 + 35 * strength), 240, 255)
    cap_start = cx - (cap_w + chev_gap + chev_w) / 2
    center_text(label, FontRole.SEMI_BOLD, cap_size, cap_start + cap_w / 2, y_sub, accent)
    ax = cap_start + cap_w + chev_gap + 2 * s
    draw_line(Profile.LARGE, rl.Vector2(ax - 2 * s, y_sub - 4.5 * s), rl.Vector2(ax + 2.5 * s, y_sub), 1.6 * s, accent)
    draw_line(Profile.LARGE, rl.Vector2(ax + 2.5 * s, y_sub), rl.Vector2(ax - 2 * s, y_sub + 4.5 * s), 1.6 * s, accent)

    if state.slc_wheel_confirmation_available:
      hint_size = 21 * text_s
      key_scale = 1.05 * s
      key_d = 18 * key_scale
      key_gap, pair_gap = 6 * s, 14 * s
      al, ar, _, _ = ink_box('ACCEPT', FontRole.MEDIUM, hint_size)
      rl_, rr, _, _ = ink_box('REJECT', FontRole.MEDIUM, hint_size)
      acc_w, rej_w = ar - al, rr - rl_
      total = 2 * (key_d + key_gap) + acc_w + pair_gap + rej_w
      max_hint_w = bw - 24 * s
      if total > max_hint_w:
        fit = max_hint_w / max(1e-3, total)
        hint_size *= fit
        key_scale *= fit
        key_d *= fit
        key_gap *= fit
        pair_gap *= fit
        al, ar, _, _ = ink_box('ACCEPT', FontRole.MEDIUM, hint_size)
        rl_, rr, _, _ = ink_box('REJECT', FontRole.MEDIUM, hint_size)
        acc_w, rej_w = ar - al, rr - rl_
        total = 2 * (key_d + key_gap) + acc_w + pair_gap + rej_w
      start = cx - total / 2
      acc_key_x = start + key_d / 2
      acc_txt_x = start + key_d + key_gap + acc_w / 2
      rej_key_x = start + key_d + key_gap + acc_w + pair_gap + key_d / 2
      rej_txt_x = rej_key_x + key_d / 2 + key_gap + rej_w / 2
      self.shapes.wheel_key(True, acc_key_x, y_hint, scale=key_scale)
      self.shapes.wheel_key(False, rej_key_x, y_hint, scale=key_scale)
      hint_ink = rl.Color(210, 216, 216, 255)
      center_text('ACCEPT', FontRole.MEDIUM, hint_size, acc_txt_x, y_hint, hint_ink if slc_accept_available(state) else MUTED)
      center_text('REJECT', FontRole.MEDIUM, hint_size, rej_txt_x, y_hint, hint_ink)
    else:
      tap_size = 21 * text_s
      tl, tr, _, _ = ink_box('Tap to review', FontRole.MEDIUM, tap_size)
      tap_size *= min(1, (bw - 24 * s) / max(1e-3, tr - tl))
      center_text('Tap to review', FontRole.MEDIUM, tap_size, cx, y_hint, secondary)

  def _sign(self, state: OnroadState, bounds, now: float) -> None:
    from openpilot.starpilot.ui.onroad_state import horizon_speed_group
    if self.profile == Profile.LARGE and not horizon_speed_group(self.profile, state):
      self._render_large_sign(state, bounds, now)
      return
    shown, obs = resolve_unified_speed(state), state.speed_limit
    heading = SOURCE_LABELS.get(shown.source, 'SPEED')
    x, top = bounds[0] + 12, bounds[1] + SIGN_PADDING[self.profile][0]
    card_top, large = top, self.profile == Profile.LARGE
    scale, text_scale = self.scale, self.text_scale
    center_x = SIGN_WIDTH / 2
    pending = shown.pending and not obs.automatic_adoption_pending
    target = displayed_adjusted_limit_mps(obs) if pending and not shown.posted_retained else None
    arrow_direction = 0
    if target is not None and state.speed_mps is not None and target != state.speed_mps:
      arrow_direction = -1 if target > state.speed_mps else 1
    white = self.pulse.color(rl.Color(244, 247, 245, 255), now)
    secondary = self.pulse.color(rl.Color(223, 232, 227, 255), now)

    def ink(text, role, size):
      return tuple(value / scale for value in (*self.fonts.horizontal_ink(text, role, size * text_scale),
                                               *self.fonts.vertical_ink(text, role, size * text_scale)))

    def centered(text, role, size, ink_top, color, cx=None):
      left, right, a, b = ink(text, role, size)
      # Snap only the final draw, after fitting the visible glyphs inside the sign.
      origin = round(x + ((center_x if cx is None else cx) - (left + right) / 2) * scale)
      y = round(top + (ink_top - a) * scale)
      if state.horizon_layout and large:
        self.fonts.draw(text, role, size * text_scale, origin, y, color)
      else:
        draw_text(self.fonts, text, role, size * text_scale, origin, y, color)
      return origin + left * scale, y + a * scale, origin + right * scale, y + b * scale

    vienna_center_y = 67

    def circle_fits(left, right, a, b):
      return all((px - 59) ** 2 + (py - vienna_center_y) ** 2 <= 46 ** 2
                 for px in (left, right) for py in (a, b))

    vienna = state.appearance.use_vienna_sign
    color = white
    # Clamping the controller target does not configure an offset for this sign.
    offset_text = shown.offset_text if vienna or shown.offset_configured else None
    # Lift the Vienna stack to keep the offset clear of the bottom rim.
    lift = (7 if offset_text else 2) if vienna else 0
    # Large signs share one set of rows with or without an offset; compact keeps its own taller-or-centered rows.
    header_y = 47 - lift if vienna else 21 if offset_text or large else 26
    number_center = (73 if offset_text else 80) - lift if vienna else 76 if offset_text or large else 90
    # The outline alone marks the limit being followed; it is drawn thicker so it reads at a glance.
    if vienna:
      if large:
        # A larger ring in the US sign's column, placed so its number sits on the shared row.
        scale, text_scale = scale * VIENNA_SCALE, text_scale * VIENNA_SCALE
        x = bounds[0] + 12 + SIGN_WIDTH / 2 * self.scale - 59 * scale
        top = card_top + SHARED_NUMBER_ROW * self.scale - number_center * scale
      else:
        x, top = x + 5 * scale, top + 5 * scale
      center_x = 59
      if shown.limit_in_use:
        self.shapes.in_use_ring(x + 59 * scale, top + vienna_center_y * scale, IN_USE, scale=scale)
      self.shapes.circle(x + 59 * scale, top + vienna_center_y * scale, self.pulse.color(rl.Color(201, 34, 49, 255), now), scale=scale)
    else:
      # Keep 4:5 proportions and the original text sizes inside the existing tap area.
      sign_scale = (160 if offset_text else 150) / SIGN_HEIGHT
      outline_row = SIGN_HEIGHT * sign_scale / 2 - 9
      if large:
        # The number sits on the shared row; without an offset the outline centers on the heading and number.
        top = card_top + (SHARED_NUMBER_ROW - number_center) * scale
        outline_row = outline_row if offset_text else 54.5
      if state.horizon_layout and large:
        span = SIGN_HEIGHT * sign_scale * scale
        rect = rl.Rectangle(x + center_x * scale - .4 * span, top + outline_row * scale - .5 * span, .8 * span, span)
        rl.draw_rectangle_rounded_lines_ex(rect, .17, 16, (3.3 if shown.limit_in_use else 2.) * scale, IN_USE if shown.limit_in_use else white)
      else:
        draw = self.shapes.thick_outline if shown.limit_in_use else self.shapes.outline
        draw(x + center_x * scale, top + outline_row * scale, IN_USE if shown.limit_in_use else white,
             scale=scale * sign_scale, width_scale=SIGN_HEIGHT * 4 / 5 / SIGN_WIDTH)

    heading_role = FontRole.BOLD if state.horizon_layout and large else FontRole.SEMI_BOLD
    heading_size = HEADING_SIZE if not vienna else 18
    if vienna and self.profile == Profile.LARGE and not shown.pending:
      heading_size = 21
    if not vienna:
      heading_size *= LABEL_SCALE[self.profile]
    left, right, a, b = ink(heading, heading_role, heading_size)
    # Leave room for a pending limit's arrow (12 wide plus a 6 gap) beside the heading.
    fit = ((82 if state.horizon_layout else 92) if large and heading == "VISION" else 108) - (18 if arrow_direction else 0)
    if not vienna and right - left > fit:
      heading_size *= fit / (right - left)
      left, right, a, b = ink(heading, heading_role, heading_size)
    arrow_scale = 1.
    if vienna:
      # Fit the heading and arrow inside the circle at the top of their ink.
      half_height = max((b - a) / 2, 8 if arrow_direction else 0)
      width = 2 * math.sqrt(46 ** 2 - (vienna_center_y - header_y + half_height) ** 2)
      gap = 6 if arrow_direction else 0
      row_width = right - left + (12 if arrow_direction else 0)
      if row_width + gap > width:
        arrow_scale = (width - gap) / row_width
        heading_size *= arrow_scale
        left, right, a, b = ink(heading, heading_role, heading_size)
    heading_width = right - left
    # The small arrow's visible ink is 12 x 16, with a six-pixel label gap.
    arrow_width = 12 * arrow_scale
    header_left = center_x - (heading_width + (6 + arrow_width if arrow_direction else 0)) / 2
    centered(heading, heading_role, heading_size, header_y - (b - a) / 2, color, header_left + heading_width / 2)
    if arrow_direction:
      self.shapes.arrow('compact', round(x + (header_left + heading_width + 6 + arrow_width / 2) * scale),
                        round(top + header_y * scale), arrow_direction, color, scale=scale * arrow_scale)

    role = FontRole.BOLD if vienna else FontRole.SET_SPEED
    size = 58 if vienna else NUMBER_SIZE
    # The Vienna ring is fixed, so larger labels there would shrink the number; only US labels grow.
    offset_size = 30 if vienna else 27 * LABEL_SCALE[self.profile]
    while True:
      left, right, a, b = ink(shown.posted_text, role, size)
      width, height = right - left, b - a
      number_top = number_center - height / 2
      if vienna:
        fits = number_top >= 57 - lift and circle_fits(59 - width / 2, 59 + width / 2, number_top, number_top + height)
        if offset_text:
          left, right, a, b = ink(offset_text, FontRole.MEDIUM, offset_size)
          offset_top = number_top + height + 4
          fits = fits and circle_fits(59 - (right - left) / 2, 59 + (right - left) / 2, offset_top, offset_top + b - a)
      else:
        fits = width <= 108 and height <= 54
      if fits:
        break
      size *= .95
      if vienna:
        offset_size *= .95
    if vienna:
      centered(shown.posted_text, role, size, number_top, color)
    elif state.horizon_layout and large:
      left, right = ink(shown.posted_text, role, size)[:2]
      a, b = ink('0123456789', role, size)[2:]
      self.fonts.draw(shown.posted_text, role, size * text_scale, x + (center_x - (left + right) / 2) * scale,
                      top + (number_center - (a + b) / 2) * scale, color)
    else:
      draw_speed_row(self.fonts, shown.posted_text, role, size * text_scale, x + center_x * scale,
                     top + number_center * scale, color, '0123456789')
    if offset_text:
      if not vienna:
        left, right, a, b = ink(offset_text, FontRole.MEDIUM, offset_size)
        offset_size *= min(1, 108 / (right - left), 24 / (b - a))
        offset_top = 112
      centered(offset_text, FontRole.MEDIUM, offset_size, offset_top, color if vienna else secondary)

  def _render_large_sign(self, state: OnroadState, bounds, now: float) -> None:
    saved = placement(state.customization, Profile.LARGE, 'cruise_limits')
    s, style = cruise_scale(saved), cruise_style(saved)
    show_max = set_speed_visible(state, Profile.LARGE)
    shown, obs = resolve_unified_speed(state), state.speed_limit
    heading = SOURCE_LABELS.get(shown.source, 'SPEED')
    bx, by, br, bb = bounds
    cx, cy = (bx + br) / 2, (by + bb) / 2
    pending = shown.pending and not obs.automatic_adoption_pending
    target = displayed_adjusted_limit_mps(obs) if pending and not shown.posted_retained else None
    arrow_direction = (-1 if target > state.speed_mps else 1) if target is not None and state.speed_mps is not None and target != state.speed_mps else 0
    white = self.pulse.color(rl.Color(244, 247, 245, 255), now)
    secondary = self.pulse.color(rl.Color(223, 232, 227, 255), now)
    vienna = state.appearance.use_vienna_sign
    offset_text = shown.offset_text if vienna or shown.offset_configured else None

    if vienna:
      ring_scale = LARGE_VIENNA_RING_SCALE[style] * s
      text_s = sign_text_scale(Profile.LARGE, ring_scale)
      lift = 7 if offset_text else 2
      header_y = 47 - lift - 67
      number_center = (73 if offset_text else 80) - lift - 67

      def ink_ring(text, role, size):
        return tuple(v / ring_scale for v in (*self.fonts.horizontal_ink(text, role, size * text_s),
                                             *self.fonts.vertical_ink(text, role, size * text_s)))

      def circle_fits(left, right, top, bottom):
        return all(px * px + py * py <= 46 * 46 for px in (left, right) for py in (top, bottom))

      def draw_ring_centered(text, role, size, top_offset, text_color, center_offset=0.):
        l, r, a, _ = ink_ring(text, role, size)
        origin_x = round(cx + (center_offset - (l + r) / 2) * ring_scale)
        origin_y = round(cy + (top_offset - a) * ring_scale)
        draw_text(self.fonts, text, role, size * text_s, origin_x, origin_y, text_color)

      if shown.limit_in_use:
        self.shapes.in_use_ring(cx, cy, IN_USE, scale=ring_scale)
      self.shapes.circle(cx, cy, self.pulse.color(rl.Color(201, 34, 49, 255), now), scale=ring_scale)

      heading_size = 18. if shown.pending else 21.
      l, r, a, b = ink_ring(heading, FontRole.SEMI_BOLD, heading_size)
      arrow_scale = 1.
      half_h = max((b - a) / 2, 8 if arrow_direction else 0)
      chord_w = 2 * math.sqrt(max(1., 46 ** 2 - (-header_y + half_h) ** 2))
      gap = 6 if arrow_direction else 0
      row_w = r - l + (12 if arrow_direction else 0)
      if row_w + gap > chord_w:
        arrow_scale = (chord_w - gap) / row_w
        heading_size *= arrow_scale
        l, r, a, b = ink_ring(heading, FontRole.SEMI_BOLD, heading_size)
      heading_w = r - l
      arrow_w = 12 * arrow_scale
      header_left = -(heading_w + (6 + arrow_w if arrow_direction else 0)) / 2
      draw_ring_centered(heading, FontRole.SEMI_BOLD, heading_size, header_y - (b - a) / 2, white, header_left + heading_w / 2)
      if arrow_direction:
        self.shapes.arrow('compact', round(cx + (header_left + heading_w + 6 + arrow_w / 2) * ring_scale),
                          round(cy + header_y * ring_scale), arrow_direction, white, scale=ring_scale * arrow_scale)

      size, off_size = 58., 30.
      while size > 10.:
        l, r, a, b = ink_ring(shown.posted_text, FontRole.BOLD, size)
        w, h = r - l, b - a
        number_top = number_center - h / 2
        fits = number_top >= -10 - lift and circle_fits(-w / 2, w / 2, number_top, number_top + h)
        if offset_text:
          ol, or_, oa, ob = ink_ring(offset_text, FontRole.MEDIUM, off_size)
          offset_top = number_top + h + 4
          fits = fits and circle_fits(-(or_ - ol) / 2, (or_ - ol) / 2, offset_top, offset_top + ob - oa)
        if fits:
          break
        size *= .95
        off_size *= .95
      draw_ring_centered(shown.posted_text, FontRole.BOLD, size, number_top, white)
      if offset_text:
        draw_ring_centered(offset_text, FontRole.MEDIUM, off_size, offset_top, white)
      return

    vert_split = style == 'vertical' and show_max
    out_w, out_h = (d * s for d in (LARGE_VERT_US_OUTLINE if vert_split else LARGE_US_OUTLINE))
    outline_scale = out_h / SIGN_HEIGHT
    width_scale = (out_w / SIGN_WIDTH) / outline_scale
    draw_outline = self.shapes.thick_outline if shown.limit_in_use else self.shapes.outline
    draw_outline(cx, cy, IN_USE if shown.limit_in_use else white, scale=outline_scale, width_scale=width_scale)

    head_row, num_row, sub_row = LARGE_VERT_SIGN_ROWS if vert_split else LARGE_HORIZ_ROWS
    y_head, y_num, y_sub = by + head_row * s, by + num_row * s, by + sub_row * s
    text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * s)

    arrow_scale = LARGE_SIGN_SCALE * s
    h_size = HEADING_SIZE * LABEL_SCALE[Profile.LARGE] * text_s
    hl, hr = self.fonts.horizontal_ink(heading, FontRole.SEMI_BOLD, h_size)
    arrow_gap, arrow_w = (6 * arrow_scale, 12 * arrow_scale) if arrow_direction else (0., 0.)
    max_head_w = out_w - 28 * s
    if hr - hl + arrow_gap + arrow_w > max_head_w:
      fit = max_head_w / max(1e-3, hr - hl + arrow_gap + arrow_w)
      h_size *= fit
      arrow_scale *= fit
      arrow_gap *= fit
      arrow_w *= fit
      hl, hr = self.fonts.horizontal_ink(heading, FontRole.SEMI_BOLD, h_size)
    head_start = cx - (hr - hl + arrow_gap + arrow_w) / 2
    draw_speed_row(self.fonts, heading, FontRole.SEMI_BOLD, h_size, head_start + (hr - hl) / 2, y_head, white, heading, snap=True)
    if arrow_direction:
      self.shapes.arrow('compact', round(head_start + (hr - hl) + arrow_gap + arrow_w / 2), round(y_head),
                        arrow_direction, white, scale=arrow_scale)

    n_size = NUMBER_SIZE * text_s
    nl, nr = self.fonts.horizontal_ink(shown.posted_text, FontRole.SET_SPEED, n_size)
    if nr - nl > out_w - 24 * s:
      n_size *= (out_w - 24 * s) / max(1e-3, nr - nl)
    draw_speed_row(self.fonts, shown.posted_text, FontRole.SET_SPEED, n_size, cx, y_num, white, '0123456789')
    if offset_text:
      o_size = 27 * LABEL_SCALE[Profile.LARGE] * text_s
      ol, or_ = self.fonts.horizontal_ink(offset_text, FontRole.MEDIUM, o_size)
      oa, ob = self.fonts.vertical_ink(offset_text, FontRole.MEDIUM, o_size)
      o_size *= min(1, (out_w - 24 * s) / max(1e-3, or_ - ol), (24 * LARGE_SIGN_SCALE * s) / max(1e-3, ob - oa))
      draw_speed_row(self.fonts, offset_text, FontRole.MEDIUM, o_size, cx, y_sub, secondary, offset_text, snap=True)
