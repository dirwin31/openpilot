"""Source-supplied alerts with native compact lane-guidance rendering."""

from dataclasses import replace
import re

from openpilot.starpilot.ui.raylib import rl

from openpilot.system.ui.lib.multilang import tr_display as tr
from openpilot.system.ui.lib.display_translation import DisplayText

from openpilot.common.filter_simple import BounceFilter, FirstOrderFilter
from openpilot.starpilot.ui.onroad_navigation import SHADOW
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, is_lane_change_notice
from openpilot.selfdrive.ui.mici.onroad.alert_renderer import Alert as NativeAlert, AlertRenderer as NativeAlertRenderer
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile


# Lane-change and turn notices on the large screens: a bold outlined pill that fills the empty strip along the top edge,
# clear of the speed and sign below it and of our own car at the bottom.
NOTICE_SIZE = 46
NOTICE_PAD_X, NOTICE_PAD_Y = 34, 5
NOTICE_ARROW, NOTICE_GAP = 20, 24  # chevron width and its distance to the text
NOTICE_ARROW_RISE, NOTICE_ARROW_STROKE = 17, 9
NOTICE_MARGIN, NOTICE_TOP = 12, 7  # to the sides and the top of the view, with room for the outline
NOTICE_OUTLINE = 5
NOTICE_ACCENT = rl.Color(255, 214, 0, 255)
NOTICE_FILL = rl.Color(12, 10, 22, 255)
NOTICE_SIDES = {'preLaneChangeLeft': -1, 'preLaneChangeRight': 1, 'turnLeft': -1, 'turnRight': 1}


def _wrap_display(text, measure, width):
  lines, current = [], ""
  for word in re.findall(r"\S+\s*", text):
    chunks = (word,) if measure(DisplayText(word.rstrip())) <= width else tuple(word)
    for chunk in chunks:
      candidate = current + chunk
      if current and measure(DisplayText(candidate.rstrip())) > width:
        lines.append(DisplayText(current.rstrip()))
        current = chunk.lstrip()
      else:
        current = candidate
  if current.strip():
    lines.append(DisplayText(current.rstrip()))
  return lines


class AlertRenderer:
  def __init__(self, fonts: BitmapFonts):
    self.fonts = fonts
    self.background_width: int | None = None
    self._position = BounceFilter(0, 0.1, 1 / 60, initialized=fonts.profile == Profile.COMPACT)
    self._alpha = FirstOrderFilter(0, 0.05, 1 / 60)
    self._lane_renderer: NativeAlertRenderer | None = None
    self._lane_visible = False
    self._compact_layout_key = None
    self._compact_pages = [[]]
    self._page_started = 0.
    self._previous: OnroadAlert | None = None
    self._notice_layout: tuple | None = None
    self._notice_side = 0
    self.text_only_alert_names: frozenset[str] = frozenset()

  @property
  def fading(self) -> bool:
    return self._lane_visible or self._previous is not None

  def _fit_size(self, text, role, size, width, letter_spacing=0):
    while size > 26 and self.fonts.measure(text, role, size, spacing=size * letter_spacing).width > width:
      size -= 2
    return size

  def _center(self, text: str, role: FontRole, size: int, rect: rl.Rectangle, y: float,
              color: rl.Color = rl.WHITE, *, letter_spacing: float = 0) -> None:
    text = DisplayText(tr(text))
    size = self._fit_size(text, role, size, rect.width, letter_spacing)
    spacing = size * letter_spacing
    lines = text.split('\n')
    height = self.fonts.measure(text, role, size, spacing=spacing).height
    # Preserve Raylib's measured newline spacing when drawing lines separately.
    line_step = (height - self.fonts.measure(lines[0], role, size, spacing=spacing).height) / max(1, len(lines) - 1)
    for line in lines:
      measured = self.fonts.measure(line, role, size, spacing=spacing)
      self.fonts.draw(line, role, size, rect.x + (rect.width - measured.width) / 2, y, color, spacing=spacing)
      y += line_step

  def render(self, rect: rl.Rectangle, alert: OnroadAlert, *, signal_direction: int = 0) -> None:
    event_name = alert.alert_type.split('/', 1)[0]
    text1, text2 = alert.text1, alert.text2
    if event_name == 'personalityChanged' and text1.lower().startswith('driving personality: '):
      text1, text2 = text1[len('driving personality: '):], 'Driving Personality'
    if text1 or text2:
      alert = replace(alert, text1=DisplayText(tr(text1)), text2=DisplayText(tr(text2)))
    if self.fonts.profile == Profile.COMPACT:
      lane_event = event_name in ('preLaneChangeLeft', 'preLaneChangeRight', 'laneChangeBlocked', 'laneChange', 'turnLeft', 'turnRight',
                                                                    'steerTempUnavailable', 'steerTempUnavailableSilent')
      if lane_event or (self._lane_visible and alert.size == AlertSize.NONE):
        if self._lane_renderer is None:
          self._lane_renderer = NativeAlertRenderer()
          self._lane_renderer.background_width = self.background_width
          self._lane_renderer.content_inset = 8
        native = NativeAlert(alert.text1, alert.text2, size=list(AlertSize).index(alert.size),
                             status=2 if alert.critical else 1 if alert.user_prompt else 0,
                             visual_alert=alert.visual_alert, alert_type=alert.alert_type) if lane_event else None
        self._lane_visible = self._lane_renderer.render_alert(rect, native, signal_direction=signal_direction)
        self._previous = None
        self._alpha.x = 0
        return
      if self._lane_visible and self._lane_renderer is not None:
        self._lane_renderer._prev_alert = None
        self._lane_renderer._alpha_filter.x = 0
        self._lane_visible = False
    compact_y = self._position.update(rect.y - 50 if alert.size == AlertSize.NONE else rect.y) \
      if self.fonts.profile == Profile.COMPACT else rect.y
    if alert.size != AlertSize.NONE and self._previous is None:
      self._compact_layout_key = None
      self._notice_side = 0
    if alert.size == AlertSize.NONE:
      self._alpha.update(0)
      if self._alpha.x <= .01 or self._previous is None:
        self._previous = None
        return
      alert = self._previous
    else:
      self._previous = alert
      self._alpha.update(1)
    if self.fonts.profile == Profile.LARGE:
      height = rect.height if alert.size == AlertSize.FULL else 271 if alert.size == AlertSize.SMALL else 420
      # Followed under a notice too, so a blind-spot warning after it starts in place.
      y = self._position.update(rect.y + rect.height - height)
      if is_lane_change_notice(alert):
        self._notice_side = NOTICE_SIDES.get(event_name, signal_direction) or self._notice_side
        self._notice(rect, alert)
      else:
        self._large(rect, alert, y, text_only=event_name in self.text_only_alert_names)
    else:
      self._compact(rect, alert, compact_y)

  def _notice(self, rect: rl.Rectangle, alert: OnroadAlert) -> None:
    """A routine lane-change or turn notice, sized to its text. A narrow view shrinks a long one a little, then wraps it."""
    icon = NOTICE_ARROW + NOTICE_GAP
    room = rect.width - 2 * (NOTICE_MARGIN + NOTICE_PAD_X) - icon
    # The comma 4 words these as a title and a second line.
    text = DisplayText(' · '.join(part for part in (alert.text1, alert.text2) if part))
    key = text, room
    if self._notice_layout is None or self._notice_layout[0] != key:
      size = self._fit_size(text, FontRole.BOLD, NOTICE_SIZE, room)
      def measure(line):
        return self.fonts.measure(line, FontRole.BOLD, size)
      lines = _wrap_display(text, lambda line: measure(line).width, room)
      boxes = [measure(line) for line in lines]
      self._notice_layout = key, size, [(line, box.width) for line, box in zip(lines, boxes, strict=True)], max(box.height for box in boxes)
    _, size, lines, line_height = self._notice_layout
    alpha = self._alpha.x

    def fade(color):
      return rl.Color(color.r, color.g, color.b, int(color.a * alpha))

    text_width = max(width for _, width in lines)
    width, height = text_width + icon + 2 * NOTICE_PAD_X, len(lines) * line_height + 2 * NOTICE_PAD_Y
    x, y = round(rect.x + (rect.width - width) / 2), round(rect.y + NOTICE_TOP)
    roundness = min(1., (line_height + 2 * NOTICE_PAD_Y) / height)
    pill = rl.Rectangle(x, y, width, height)
    edge = NOTICE_OUTLINE
    rl.draw_rectangle_rounded(rl.Rectangle(x - edge, y - edge + 3, width + 2 * edge, height + 2 * edge), roundness, 16, fade(SHADOW))
    rl.draw_rectangle_rounded(pill, roundness, 16, fade(NOTICE_FILL))
    rl.draw_rectangle_rounded_lines_ex(pill, roundness, 16, edge, fade(NOTICE_ACCENT))
    # The arrow sits on the side the car is going to.
    side = self._notice_side
    text_x = x + NOTICE_PAD_X + (0 if side > 0 else icon)
    if side:
      near = x + width - NOTICE_PAD_X - NOTICE_ARROW if side > 0 else x + NOTICE_PAD_X + NOTICE_ARROW
      tip, middle = near + side * NOTICE_ARROW, y + height / 2
      for end in (-1, 1):
        rl.draw_line_ex(rl.Vector2(near, middle + end * NOTICE_ARROW_RISE), rl.Vector2(tip, middle), NOTICE_ARROW_STROKE, fade(NOTICE_ACCENT))
      rl.draw_circle_v(rl.Vector2(tip, middle), NOTICE_ARROW_STROKE / 2, fade(NOTICE_ACCENT))
    else:
      text_x -= icon / 2
    for index, (line, line_width) in enumerate(lines):
      self.fonts.draw(line, FontRole.BOLD, size, text_x + (text_width - line_width) / 2,
                      y + NOTICE_PAD_Y + index * line_height, fade(rl.WHITE))

  def _large(self, rect: rl.Rectangle, alert: OnroadAlert, animated_y: float, *, text_only: bool = False) -> None:
    background_alpha = int(255 * 0.9 * self._alpha.x)
    title_color = rl.Color(255, 255, 255, background_alpha)
    subtitle_color = rl.Color(255, 255, 255, int(255 * 0.65 * self._alpha.x))
    if alert.size == AlertSize.FULL:
      color = (rl.Color(255, 0, 21, background_alpha) if alert.critical else
               rl.Color(255, 115, 0, background_alpha) if alert.user_prompt else rl.Color(0, 0, 0, background_alpha))
      solid = round(rect.height * 0.2)
      rl.draw_rectangle(int(rect.x), int(rect.y), int(rect.width), solid, color)
      rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y + solid), int(rect.width), int(rect.height - solid),
                                   color, rl.Color(color.r, color.g, color.b, 0))
      size = self._fit_size(alert.text1, FontRole.BOLD, 100 if len(alert.text1) > 16 else 110, rect.width - 120, -0.02)
      title_h = self.fonts.measure(alert.text1, FontRole.BOLD, size, spacing=size * -0.02).height
      self._center(alert.text1, FontRole.BOLD, size, rl.Rectangle(rect.x + 60, rect.y, rect.width - 120, rect.height),
                   animated_y + (rect.height - title_h) / 2, title_color,
                   letter_spacing=-0.02)
      self._center(alert.text2, FontRole.NORMAL, 56, rl.Rectangle(rect.x + 60, rect.y, rect.width - 120, rect.height),
                   animated_y + (rect.height - title_h) / 2 + title_h,
                   subtitle_color, letter_spacing=0.025)
      return
    alert_height = 271 if alert.size == AlertSize.SMALL else 420
    y = rect.y + rect.height - alert_height
    color = rl.Color(218, 111, 37, background_alpha) if alert.user_prompt else rl.Color(0, 0, 0, background_alpha)
    title_size = self._fit_size(alert.text1, FontRole.BOLD, 60 if alert.size == AlertSize.SMALL else 88, rect.width - 120, -0.02)
    title_h = self.fonts.measure(alert.text1, FontRole.BOLD, title_size, spacing=title_size * -0.02).height
    plateau_y = round(animated_y + (alert_height - title_h) / 2) - 2
    plateau_h = round(title_h) + 4
    if not text_only:
      rl.draw_rectangle_gradient_v(int(rect.x), int(y), int(rect.width), int(plateau_y - y), rl.BLANK, color)
      rl.draw_rectangle(int(rect.x), int(plateau_y), int(rect.width), plateau_h, color)
      rl.draw_rectangle_gradient_v(int(rect.x), int(plateau_y + plateau_h), int(rect.width), int(y + alert_height - plateau_y - plateau_h),
                                   color, rl.BLANK)
    text_rect = rl.Rectangle(rect.x + 60, y, rect.width - 120, alert_height)
    title_y = animated_y + (alert_height - title_h) / 2
    if text_only:
      shadow = rl.Color(0, 0, 0, int(220 * self._alpha.x))
      self._center(alert.text1, FontRole.BOLD, title_size,
                   rl.Rectangle(text_rect.x + 3, text_rect.y, text_rect.width, text_rect.height),
                   title_y + 3, shadow, letter_spacing=-0.02)
    self._center(alert.text1, FontRole.BOLD, title_size, text_rect, title_y, title_color, letter_spacing=-0.02)
    if alert.size == AlertSize.MID:
      if text_only:
        self._center(alert.text2, FontRole.NORMAL, 56,
                     rl.Rectangle(text_rect.x + 2, text_rect.y, text_rect.width, text_rect.height),
                     title_y + title_h + 2, rl.Color(0, 0, 0, int(200 * self._alpha.x)), letter_spacing=0.025)
      self._center(alert.text2, FontRole.NORMAL, 56, text_rect, title_y + title_h,
                   subtitle_color, letter_spacing=0.025)

  def _compact(self, rect: rl.Rectangle, alert: OnroadAlert, animated_y: float) -> None:
    background_alpha = int(255 * 0.9 * self._alpha.x)
    title_color = rl.Color(255, 255, 255, background_alpha)
    subtitle_color = rl.Color(255, 255, 255, int(255 * 0.65 * self._alpha.x))
    color = (rl.Color(255, 0, 21, background_alpha) if alert.critical else
               rl.Color(255, 115, 0, background_alpha) if alert.user_prompt else rl.Color(0, 0, 0, background_alpha))
    event_name = alert.alert_type.split('/', 1)[0]
    height = rect.height
    solid_height = round(height * 0.2)
    shade_width = self.background_width or int(rect.width)
    rl.draw_rectangle(int(rect.x), int(rect.y), shade_width, solid_height, color)
    rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y + solid_height), shade_width, int(height - solid_height),
                                 color, rl.Color(color.r, color.g, color.b, 0))
    text = tr(alert.text1).lower()
    subtitle = tr(alert.text2).lower()
    if event_name == 'personalityChanged' and text.startswith('driving personality: '):
      text = text.removeprefix('driving personality: ')
      subtitle = 'driving personality'
    top = 2 if alert.size == AlertSize.FULL else 24
    width, height = rect.width - 48, rect.height - top - 12
    key = text, subtitle, width, height
    if key != self._compact_layout_key:
      self._compact_pages = self._layout_rows(text, subtitle, width, height)
      self._compact_layout_key = key
      self._page_started = rl.get_time() if len(self._compact_pages) > 1 else 0.
    page = 0
    if len(self._compact_pages) > 1:
      page = int(max(0., rl.get_time() - self._page_started) / 4) % len(self._compact_pages)
    for line, role, size, spacing, y in self._compact_pages[page]:
      color = title_color if role == FontRole.DISPLAY else subtitle_color
      self.fonts.draw(line, role, size, rect.x + 24, animated_y + top + y, color, spacing=spacing)

  def _layout_rows(self, title, subtitle, width, height):
    title_size = 82 if len(title) <= 12 else 70 if len(title) <= 16 else 54
    subtitle_size = 36
    while True:
      rows = []
      bottom = 0
      for text, role, size, spacing in ((title, FontRole.DISPLAY, title_size, -0.02 * title_size),
                                        (subtitle, FontRole.ROMAN, subtitle_size, 0.025 * subtitle_size)):
        if not text:
          continue
        def measure(line, role=role, size=size, spacing=spacing):
          return self.fonts.measure(line, role, size, spacing=spacing)
        y = max(0, bottom - 4)
        for paragraph in text.split('\n'):
          lines = _wrap_display(paragraph, lambda line: measure(line).width, width) or [DisplayText('')]
          for line in lines:
            rows.append((line, role, size, spacing, y))
            bottom = y + measure(line or ' ').height
            y = bottom
      if bottom <= height:
        return [rows]
      if title_size == 12:
        # A translation longer than the entire screen still gets every line at reading size.
        pages, page, offset = [], [], 0.
        title_rows = [row for row in rows if row[1] == FontRole.DISPLAY]
        for line, role, size, spacing, y in rows:
          row_height = self.fonts.measure(line or ' ', role, size, spacing=spacing).height
          if page and y - offset + row_height > height:
            pages.append(page)
            pin = title_rows if role == FontRole.ROMAN and title_rows and rows[len(title_rows)][4] + row_height <= height else []
            page = pin.copy()
            offset = y - (rows[len(title_rows)][4] if pin else 0.)
          page.append((line, role, size, spacing, y - offset))
        return [*pages, page]
      title_size = max(12, title_size - 2)
