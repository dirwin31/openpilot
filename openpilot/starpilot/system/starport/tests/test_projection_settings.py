"""Tests for the StarPort Galaxy settings drawer."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
import threading
import time
import unittest

from openpilot.starpilot.system.starport.projection_settings import ProjectionSettings
from openpilot.starpilot.system.starport.projection_settings_client import (
  LoopbackTransport,
  ProjectionSettingsClient,
)
from openpilot.starpilot.system.starport.projection_settings_layout import (
  Rect,
  breakpoint_for,
  drawer_layout,
  gear_rect,
  lane_strength_saved,
  layout_cards,
  presented_row,
  slider_presets,
  snap_numeric,
  step_numeric,
)

STARPORT_DIR = Path(__file__).parents[1]
ALL_VIEWPORTS = (
  (2880, 1080),  # Ultrawide 2.67:1
  (1920, 1080),  # Widescreen 16:9
  (1860, 1240),  # Classic 3:2
  (1860, 1860),  # Split Square 1:1
  (1860, 2144),  # Portrait 7:8
)


class FakeGraphics:
  BLACK = (0, 0, 0, 255)
  WHITE = (255, 255, 255, 255)

  def __init__(self):
    self.textures_drawn = []
    self.textures_unloaded = []

  @staticmethod
  def Color(r, g, b, a):
    return (r, g, b, a)

  @staticmethod
  def Rectangle(x, y, w, h):
    return (x, y, w, h)

  @staticmethod
  def Vector2(x, y):
    return (x, y)

  @staticmethod
  def draw_rectangle(*_):
    pass

  @staticmethod
  def draw_rectangle_rounded(*_):
    pass

  @staticmethod
  def draw_rectangle_rounded_lines_ex(*_):
    pass

  @staticmethod
  def draw_line_ex(*_):
    pass

  @staticmethod
  def draw_circle(*_):
    pass

  @staticmethod
  def draw_circle_lines(*_):
    pass

  @staticmethod
  def begin_scissor_mode(*_):
    pass

  @staticmethod
  def end_scissor_mode():
    pass

  def draw_texture(self, texture, x, y, tint):
    self.textures_drawn.append((texture, x, y, tint))

  def unload_texture(self, texture):
    self.textures_unloaded.append(texture)


class FakeFonts:
  def __init__(self):
    self.drawn = []

  def draw(self, text, role, size, x, y, color=None):
    self.drawn.append(text)

  @staticmethod
  def measure(text, _role, size):
    return SimpleNamespace(width=len(text) * size * 0.5, height=size)

  @staticmethod
  def vertical_ink(_text, _role, size):
    return 0.0, size * 0.78


class FakeGalaxyTransport:
  def __init__(self, *, parked=True, fail=False):
    self.parked = parked
    self.fail = fail
    self.mode = "simple"
    self.calls: list = []
    self.pages: dict[str, Any] = {
      "aol": {
        "page": "aol",
        "title": "Always On Lateral",
        "subtitle": "Keep steering active.",
        "parked": parked,
        "settingsMode": self.mode,
        "view": "v_aol",
        "rows": [
          {
            "id": "AlwaysOnLateral",
            "label": "Always On Lateral",
            "value": "Off",
            "defaultValue": "Off",
            "resetAvailable": True,
            "choices": ["Off", "On"],
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
            "reason": "Maintain steering independently of cruise.",
          },
          {
            "id": "LaneCenteringStrength",
            "label": "Centering Strength",
            "value": "100",
            "defaultValue": "100",
            "resetAvailable": True,
            "choices": [],
            "minimum": 60,
            "maximum": 150,
            "step": 10,
            "unit": "%",
            "displayScale": "lane-strength",
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
            "reason": "Strength",
          },
          {
            "id": "AolPauseMode",
            "label": "Pause Mode",
            "value": "Soft",
            "defaultValue": "Soft",
            "resetAvailable": True,
            "choices": ["Off", "Soft", "Standard"],
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
            "reason": "Chime mode",
          },
          {
            "id": "AolAdvancedReset",
            "label": "Reset AOL",
            "value": "",
            "choices": [],
            "available": parked,
            "action": parked,
            "confirm": True,
            "level": "advanced",
            "reason": "Reset AOL settings.",
          },
        ],
      },
      "lane": {
        "page": "lane",
        "title": "Lane Centering",
        "subtitle": "",
        "parked": parked,
        "settingsMode": self.mode,
        "view": "v_lane",
        "rows": [
          {
            "id": "LaneCentering",
            "label": "Lane Centering",
            "value": "On",
            "defaultValue": "On",
            "resetAvailable": True,
            "choices": ["Off", "On"],
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
            "reason": "Enable lane centering.",
          },
        ],
      },
      "profiles": {
        "page": "profiles",
        "title": "Long Planner",
        "subtitle": "",
        "parked": parked,
        "settingsMode": self.mode,
        "view": "v_profiles",
        "rows": [
          {
            "id": "",
            "label": "Personalities",
            "value": "Saved profiles",
            "choices": [],
            "page": "personalities",
            "available": True,
            "action": False,
            "confirm": False,
            "level": "simple",
          },
        ],
      },
      "personalities": {
        "page": "personalities",
        "title": "Driving Personalities",
        "subtitle": "",
        "parked": parked,
        "settingsMode": self.mode,
        "view": "v_pers",
        "rows": [
          {
            "id": "PersMode",
            "label": "Default Personality",
            "value": "Standard",
            "defaultValue": "Standard",
            "resetAvailable": True,
            "choices": ["Aggressive", "Standard", "Relaxed", "Traffic"],
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
            "reason": "Active personality.",
          },
        ],
      },
      "sounds": {
        "page": "sounds",
        "title": "Sounds & Alerts",
        "subtitle": "",
        "parked": parked,
        "settingsMode": self.mode,
        "view": "v_sounds",
        "rows": [
          {
            "id": "AlertVol",
            "label": "Alert Volume",
            "value": "Auto",
            "defaultValue": "Auto",
            "resetAvailable": True,
            "choices": ["Auto"],
            "minimum": 0,
            "maximum": 100,
            "step": 10,
            "unit": "%",
            "previewSound": "AlertVol",
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
            "reason": "Alert chime volume.",
          },
          {
            "id": "UseAuto",
            "label": "Use Auto Alert Volume",
            "value": "Auto",
            "repairValue": "Auto",
            "choices": [],
            "available": True,
            "action": True,
            "confirm": False,
            "level": "simple",
          },
        ],
      },
    }

  def request(self, method: str, path: str, payload: Any = None):
    self.calls.append((method, path, payload))
    if self.fail:
      raise OSError("connection refused")
    if method == "GET" and path == "/api/settings/pages/hub":
      return 200, {
        "page": "hub",
        "parked": self.parked,
        "settingsMode": self.mode,
        "manifest": {
          "version": 1,
          "sections": [
            {
              "id": "lateral",
              "label": "Lateral (Steering)",
              "shortLabel": "Lateral",
              "icon": "steering",
              "pages": [
                {"id": "aol", "title": "Always On Lateral", "levels": ["simple", "advanced"]},
                {"id": "lane", "title": "Lane Centering", "levels": ["simple"]},
              ],
            },
            {
              "id": "longitudinal",
              "label": "Longitudinal",
              "shortLabel": "Longitudinal",
              "icon": "speed",
              "pages": [{"id": "profiles", "title": "Long Planner", "levels": ["simple"]}],
            },
            {
              "id": "sounds",
              "label": "Sounds & Alerts",
              "shortLabel": "Sounds",
              "icon": "sound",
              "pages": [{"id": "sounds", "title": "Sounds & Alerts", "levels": ["simple"]}],
            },
          ],
        },
      }
    if method == "GET" and path.startswith("/api/settings/pages/"):
      page_id = path.removeprefix("/api/settings/pages/")
      data = self.pages[page_id]
      return 200, {**data, "settingsMode": self.mode}
    if method == "POST" and path == "/api/settings/mode":
      self.mode = payload["mode"]
      return 200, {"mode": self.mode}
    if method == "POST" and path == "/api/settings/preview":
      row_idx = payload["row"]
      page_id = next(k for k, v in self.pages.items() if v["view"] == payload["view"])
      row = self.pages[page_id]["rows"][row_idx]
      proposed = payload.get("value", "confirm")
      self._pending = (page_id, row_idx, proposed)
      return 200, {"intent": "intent-1", "question": f"Confirm {row['label']}?", "proposed": str(proposed)}
    if method == "POST" and path == "/api/settings/reset-default":
      row_idx = payload["row"]
      page_id = next(k for k, v in self.pages.items() if v["view"] == payload["view"])
      row = self.pages[page_id]["rows"][row_idx]
      self._pending = (page_id, row_idx, row["defaultValue"])
      return 200, {"intent": "intent-def", "question": "Reset?", "proposed": str(row["defaultValue"])}
    if method == "POST" and path == "/api/settings/confirm":
      page_id, row_idx, proposed = self._pending
      row = self.pages[page_id]["rows"][row_idx]
      if proposed != "confirm":
        row["value"] = str(proposed)
      return 200, {"saved": True, "page": {**self.pages[page_id], "settingsMode": self.mode}}
    if method == "POST" and path == "/api/sounds/preview":
      return 200, {"played": True}
    return 404, {"error": "not found"}


def _drain(client: ProjectionSettingsClient) -> None:
  while client.process_one():
    pass


def _tap(settings: ProjectionSettings, x: float, y: float, *, gear: bool = False) -> None:
  fn = settings.touch_gear if gear else settings.touch
  fn("down", x, y)
  fn("up", x, y)


def _tap_rect(settings: ProjectionSettings, rect: Rect | None) -> None:
  assert rect is not None
  _tap(settings, rect.cx, rect.cy)


class TestProjectionSettingsLayout(unittest.TestCase):
  def test_all_starport_aspect_ratios_fit_gear_and_drawer(self):
    for w, h in ALL_VIEWPORTS:
      with self.subTest(viewport=(w, h)):
        bp = breakpoint_for(w, h)
        g = gear_rect(w)
        self.assertGreaterEqual(g.x, 30)
        self.assertLessEqual(g.right, w - 30)
        self.assertLessEqual(g.bottom, 140)  # stays above Standby purple panel (y=140)
        self.assertGreaterEqual(g.height, 64)

        dl = drawer_layout(w, h, has_subpages=True, has_back=True)
        self.assertGreaterEqual(dl.drawer.x, 0)
        self.assertGreaterEqual(dl.drawer.y, 0)
        self.assertLessEqual(dl.drawer.right, w)
        self.assertLessEqual(dl.drawer.bottom, h)
        self.assertEqual(dl.columns, 2 if bp == "wide" else 1)
        self.assertGreaterEqual(dl.close_btn.height, 64)
        self.assertGreaterEqual(dl.mode_btn.height, 64)
        self.assertLess(dl.title_rect.right, dl.mode_btn.x)

  def test_toggles_and_tools_tabs_fit_the_header_at_every_aspect_ratio(self):
    for w, h in ALL_VIEWPORTS:
      for back in (False, True):
        with self.subTest(viewport=(w, h), back=back):
          dl = drawer_layout(w, h, has_subpages=True, has_back=back)
          tabs = (dl.toggles_tab, dl.tools_tab)
          self.assertGreater(dl.toggles_tab.x, dl.logo_rect.right)
          self.assertEqual(dl.tools_tab.x, dl.toggles_tab.right)
          next_control = dl.status_pill.x if dl.status_pill is not None else dl.mode_btn.x
          self.assertLess(dl.tools_tab.right, dl.title_rect.right if dl.title_rect.width else next_control)
          self.assertLess(dl.title_rect.right, next_control)
          for tab in tabs:
            self.assertGreaterEqual(tab.height, 64)
            self.assertGreaterEqual(tab.y, dl.header.y)
            self.assertLessEqual(tab.bottom, dl.header.bottom)

  def test_lane_strength_scaling_and_auto_step(self):
    row = {"id": "LaneCenteringStrength", "value": "100", "minimum": 60, "maximum": 150, "step": 10, "unit": "%",
           "displayScale": "lane-strength", "available": True}
    self.assertEqual(presented_row(row)["value"], 5.0)
    self.assertEqual(step_numeric(row, 1), 110)
    self.assertEqual(step_numeric(row, -1), 90)

    vol = {"id": "AlertVol", "value": "100", "minimum": 0, "maximum": 100, "step": 10, "unit": "%", "choices": ["Auto"]}
    self.assertEqual(step_numeric(vol, 1), "Auto")
    vol_auto = {**vol, "value": "Auto"}
    self.assertEqual(step_numeric(vol_auto, -1), 100)
    self.assertTrue(any(val == "Auto" for val, _ in slider_presets(vol)))

  def test_toggle_track_and_knob_are_fully_round(self):
    roundness = ProjectionSettings._roundness
    self.assertEqual(roundness(None, Rect(0, 0, 116, 64), 32.0), 1.0)
    self.assertEqual(roundness(None, Rect(0, 0, 48, 48), 24.0), 1.0)
    self.assertAlmostEqual(roundness(None, Rect(0, 0, 200, 80), 20.0), 0.5)

  def test_rounding_matches_galaxy_web_half_up(self):
    for minimum, display, saved in ((50, 2, 63), (50, 4, 88), (60, 2, 70), (60, 7, 120), (30, 2, 48)):
      row = {"value": "100", "minimum": minimum, "maximum": 150, "step": 1, "displayScale": "lane-strength"}
      with self.subTest(minimum=minimum, display=display):
        self.assertEqual(lane_strength_saved(display, row), saved)
    bounds = {"min": 0.0, "max": 10.0, "step": 1.0}
    self.assertEqual([snap_numeric(v, bounds) for v in (0.5, 2.5, 4.5)], [1.0, 3.0, 5.0])


class TestProjectionSettingsRuntime(unittest.TestCase):
  def _make_settings(self, viewport=(2880, 1080), *, parked=True, fail=False):
    rl = FakeGraphics()
    fonts = FakeFonts()
    role = SimpleNamespace(BRAND="brand", MEDIUM="medium", BOLD="bold", NORMAL="normal")
    transport = FakeGalaxyTransport(parked=parked, fail=fail)
    now = [10.0]
    client = ProjectionSettingsClient(transport=transport, clock=lambda: now[0], start_worker=False)
    logo = SimpleNamespace(id=7, width=68, height=68)
    loaded = []
    settings = ProjectionSettings(
      rl,
      fonts,
      role,
      viewport,
      client=client,
      logo_loader=lambda size: loaded.append(size) or logo,
    )
    return settings, client, transport, rl, loaded, now

  def test_standby_gear_opens_drawer_toggles_steps_and_confirms(self):
    settings, client, transport, rl, loaded, _ = self._make_settings((2880, 1080), parked=True)
    self.addCleanup(settings.close)

    g = gear_rect(2880)
    _tap(settings, g.cx, g.cy, gear=True)
    self.assertTrue(settings.is_open)
    _drain(client)
    settings.prepare()
    settings.render()

    self.assertEqual(loaded, [68])
    self.assertEqual(len(rl.textures_drawn), 1)
    self.assertEqual(settings._page_id, "aol")

    # Toggle Always On Lateral (whole-card tap)
    dl = drawer_layout(2880, 1080, has_subpages=True, has_back=False)
    cards, _ = layout_cards(settings._visible_entries(settings._snapshot), dl.body, columns=dl.columns, compact=False)
    aol_card = cards[0]
    _tap(settings, aol_card.rect.x + 80, aol_card.rect.cy)
    _drain(client)
    settings.prepare()
    self.assertEqual(transport.pages["aol"]["rows"][0]["value"], "On")

    # Step LaneCenteringStrength (+) inline
    cards, _ = layout_cards(settings._visible_entries(settings._snapshot), dl.body, columns=dl.columns, compact=False)
    slider_card = cards[1]
    _tap_rect(settings, slider_card.plus_btn)
    _drain(client)
    settings.prepare()
    self.assertEqual(transport.pages["aol"]["rows"][1]["value"], "110")

    # Switch to Advanced mode and trigger confirmation dialog
    _tap(settings, dl.mode_btn.cx, dl.mode_btn.cy)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._snapshot.settings_mode, "advanced")

    cards, _ = layout_cards(settings._visible_entries(settings._snapshot), dl.body, columns=dl.columns, compact=False)
    reset_card = cards[3]
    _tap_rect(settings, reset_card.action_btn)
    _drain(client)
    settings.prepare()
    self.assertIsNotNone(settings._snapshot.pending_confirm)
    settings.render()

    # Confirm in modal
    from openpilot.starpilot.system.starport.projection_settings_layout import confirm_modal_layout
    cm = confirm_modal_layout(2880, 1080, "wide")
    _tap(settings, cm.confirm_btn.cx, cm.confirm_btn.cy)
    _drain(client)
    settings.prepare()
    self.assertIsNone(settings._snapshot.pending_confirm)

    # Close unloads Galaxy logo texture
    settings.close()
    self.assertEqual(len(rl.textures_unloaded), 1)

  def test_nested_group_back_navigation_and_onroad_dismissal(self):
    settings, client, _, _, _, _ = self._make_settings((1860, 2144), parked=False)
    self.addCleanup(settings.close)
    g = gear_rect(1860)
    _tap(settings, g.cx, g.cy, gear=True)
    _drain(client)
    settings.prepare()

    # Locked advanced/parked row stays unclickable while driving
    dl = drawer_layout(1860, 2144, has_subpages=True, has_back=False)
    _tap(settings, dl.mode_btn.cx, dl.mode_btn.cy)
    _drain(client)
    settings.prepare()
    cards, _ = layout_cards(settings._visible_entries(settings._snapshot), dl.body, columns=dl.columns, compact=True)
    locked_card = cards[3]
    _tap_rect(settings, locked_card.action_btn)
    _drain(client)
    settings.prepare()
    self.assertIsNone(settings._snapshot.pending_confirm)

    # Navigate to Longitudinal -> Personalities -> Back
    _, _, _, sec_chips, _ = settings._layout_for_snapshot(settings._snapshot)
    long_chip = next(c for c in sec_chips if c.item_id == "longitudinal")
    _tap(settings, long_chip.rect.cx, long_chip.rect.cy)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, "profiles")

    dl = drawer_layout(1860, 2144, has_subpages=False, has_back=False)
    cards, _ = layout_cards(settings._visible_entries(settings._snapshot), dl.body, columns=1, compact=True)
    _tap_rect(settings, cards[0].action_btn)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, "personalities")
    self.assertEqual(settings._parent_stack, ["profiles"])

    dl_back = drawer_layout(1860, 2144, has_subpages=False, has_back=True)
    _tap_rect(settings, dl_back.back_btn)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, "profiles")

    # Driving starts -> dismiss_onroad closes drawer immediately
    settings.dismiss_onroad()
    self.assertFalse(settings.is_open)

  def test_tools_tab_puts_the_tools_in_the_second_row_and_remembers_each_tab(self):
    settings, client, _, _, _, _ = self._make_settings((1920, 1080))
    self.addCleanup(settings.close)
    settings.open_drawer()
    _drain(client)
    settings.prepare()
    toggles_page = settings._page_id
    _, _, _, sec_chips, _ = settings._layout_for_snapshot(settings._snapshot)
    self.assertNotIn("tools", [c.item_id for c in sec_chips])

    dl = drawer_layout(1920, 1080, has_subpages=False, has_back=False)
    _tap_rect(settings, dl.tools_tab)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, "tool:models")
    layout, _, _, sec_chips, sub_chips = settings._layout_for_snapshot(settings._snapshot)
    self.assertEqual(layout.subpage_bar.height, 0)
    self.assertEqual(sub_chips, [])
    self.assertEqual(sec_chips[0].item_id, "tool:models")
    music = next(c for c in sec_chips if c.item_id == "tool:music")
    _tap_rect(settings, music.rect)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, "tool:music")

    _tap_rect(settings, dl.toggles_tab)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, toggles_page)
    _tap_rect(settings, dl.tools_tab)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._page_id, "tool:music")

  def test_error_and_retry_flow(self):
    settings, client, transport, _, _, _ = self._make_settings((1920, 1080), fail=True)
    self.addCleanup(settings.close)
    settings.open_drawer()
    _drain(client)
    settings.prepare()
    settings.render()
    self.assertEqual(settings._snapshot.status, "error")
    self.assertIsNotNone(settings._retry_btn)

    transport.fail = False
    _tap_rect(settings, settings._retry_btn)
    _drain(client)
    settings.prepare()
    self.assertEqual(settings._snapshot.status, "ready")

  def test_closing_drawer_keeps_queued_save(self):
    settings, client, transport, _, _, _ = self._make_settings()
    self.addCleanup(settings.close)
    settings.open_drawer()
    _drain(client)
    settings.prepare()
    client.commit_value("aol", "v_aol", 0, "On", "Always On Lateral")
    client.load_page("lane", quiet=True)
    settings.close_drawer()
    _drain(client)
    self.assertEqual(transport.pages["aol"]["rows"][0]["value"], "On")
    self.assertNotIn(("GET", "/api/settings/pages/lane", None), transport.calls)

  def test_save_result_does_not_revert_newer_page(self):
    settings, client, _, _, _, _ = self._make_settings()
    self.addCleanup(settings.close)
    settings.open_drawer()
    _drain(client)
    client.commit_value("aol", "v_aol", 0, "On", "Always On Lateral")
    client.load_page("lane")
    client.process_one()
    self.assertEqual(client.snapshot().page_id, "lane")
    _drain(client)
    snap = client.snapshot()
    self.assertEqual((snap.page_id, snap.page_data and snap.page_data["page"]), ("lane", "lane"))

  def test_confirm_preview_after_close_is_dropped(self):
    settings, client, transport, _, _, _ = self._make_settings()
    self.addCleanup(settings.close)
    settings.open_drawer()
    _drain(client)
    request = transport.request

    def close_mid_request(method, path, payload=None):
      settings.close_drawer()
      return request(method, path, payload)

    transport.request = close_mid_request
    client.preview_confirm("aol", "v_aol", 3, 0, "Reset AOL")
    _drain(client)
    self.assertIsNone(client.snapshot().pending_confirm)

  def test_close_wakes_idle_worker(self):
    client = ProjectionSettingsClient(transport=FakeGalaxyTransport())
    thread = client._thread
    assert thread is not None
    client.activate()
    client.deactivate()
    start = time.monotonic()
    client.close()
    self.assertFalse(thread.is_alive())
    self.assertLess(time.monotonic() - start, 1.0)
    self.assertNotIn(thread, threading.enumerate())

  def test_loopback_transport_refreshes_session_on_401(self):
    transport = LoopbackTransport()
    calls = []

    def fake_http(method, path, *, cookie="", payload=None):
      calls.append((method, path, cookie))
      if path == "/api/auth/session":
        return 200, {"authenticated": True, "localAccess": True}, "galaxy_session=tok" + str(len(calls))
      if cookie == "galaxy_session=tok1":
        return 401, {"error": "expired"}, ""
      return 200, {"ok": True}, ""

    transport._http = fake_http
    status, data = transport.request("GET", "/api/settings/pages/hub")
    self.assertEqual((status, data), (200, {"ok": True}))
    self.assertEqual([c[1] for c in calls], [
      "/api/auth/session",
      "/api/settings/pages/hub",
      "/api/auth/session",
      "/api/settings/pages/hub",
    ])

  def test_starport_boundary_constraints_preserved(self):
    current_car_ui = (STARPORT_DIR / "current_car_ui.py").read_text()
    composition = (STARPORT_DIR / "projection_onroad.py").read_text()
    self.assertIn("os.environ['STARPILOT_PROJECTION_READ_ONLY'] = '1'", current_car_ui)
    for forbidden in ("StarMainLayout", "PubMaster", "WifiManager", "GalaxyAccessOwner", "AugmentedRoadView.__init__(self"):
      self.assertNotIn(forbidden, current_car_ui + composition)


if __name__ == "__main__":
  unittest.main()
