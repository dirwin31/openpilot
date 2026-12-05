import pytest

from openpilot.starpilot.system.starport import projection_tools as tools
from openpilot.starpilot.system.starport.projection_settings_client import ProjectionSettingsClient
from openpilot.starpilot.system.starport.projection_settings_layout import inline_choices, row_control

MODELS = {"models": [{"value": "vega", "label": "Polaris Vega", "small": True, "selectable": True},
                     {"value": "vega2", "label": "Polaris Vega", "small": True, "selectable": True},
                     {"value": "old", "label": "Old", "small": True, "selectable": False},
                     {"value": "fairy", "label": "Fairy Tale", "small": False, "selectable": True}],
          "activeSmallModel": "vega2", "activeBigModel": "", "bigNoneLabel": "Jetlink app's choice", "jetlinkBig": True,
          "randomizer": False, "downloading": False, "capabilities": {"jetlink": True},
          "jetlink": {"supported": True, "mode": "usb", "chargePhone": False, "state": "connecting", "progress": "waiting"}}
PHONE = {"enabled": True, "preferredPhone": "A4:22:B6:23:5A:3D", "side": "left", "audio": "music", "onroadDisconnect": True,
         "sides": ["left", "right"], "audioRoutes": ["phone", "music"],
         "phones": [{"address": "A4:22:B6:23:5A:3D", "name": "moto g", "kind": "android"},
                    {"address": "C0:2C:5C:34:CB:DD", "name": "iPhone", "kind": "iphone"}]}


def rows_by_key(rows):
  return {row["key"]: row for row in rows if row.get("key")}


def test_models_page_lists_selectable_models_in_a_picker_and_maps_names_back_to_ids():
  rows = rows_by_key(tools.models_rows(MODELS))
  small = rows["small"]
  assert small["choices"] == ["Polaris Vega", "Polaris Vega (vega2)"] and small["value"] == "Polaris Vega (vega2)"
  assert row_control(small) == "select" and not inline_choices(small)
  assert rows["big"]["value"] == "Jetlink app's choice"
  assert tools.models_write(MODELS, "small", "Polaris Vega (vega2)") == ("/api/models/active", {"profile": "small", "model": "vega2"})
  assert tools.models_write(MODELS, "big", "Jetlink app's choice") == ("/api/models/active", {"profile": "big", "model": ""})
  assert tools.models_write(MODELS, "jetlink", "iPhone") == ("/api/models/jetlink", {"mode": "ios"})
  assert tools.models_write(MODELS, "randomizer", "On") == ("/api/models/preferences", {"randomizer": True})
  with pytest.raises(ValueError):
    tools.models_write(MODELS, "small", "Old")


def test_models_page_holds_choices_while_driving_or_randomizing():
  driving = rows_by_key(tools.models_rows({**MODELS, "capabilities": {"jetlink": False}, "randomizer": True}))
  assert not driving["small"]["available"] and "Randomizer" in driving["small"]["reason"]
  assert not driving["jetlink"]["available"] and "Park" in driving["jetlink"]["reason"]
  assert "big" not in rows_by_key(tools.models_rows({**MODELS, "jetlinkBig": False, "gpuAvailable": False}))


def test_music_page_shows_car_alert_controls_only_for_the_car_output():
  status = {"enabled": True, "preferences": {"output": "starport", "pullOnroad": True, "initialVolume": 60, "carAlerts": False,
                                             "alertVolume": 60, "duckAlerts": True, "duckLevel": 70}}
  rows = rows_by_key(tools.music_rows(status))
  assert not rows["alertVolume"]["available"] and rows["duckLevel"]["available"] and row_control(rows["duckLevel"]) == "slider"
  assert "carAlerts" not in rows_by_key(tools.music_rows({**status, "preferences": {"output": "bluetooth"}}))
  assert list(rows_by_key(tools.music_rows({"enabled": False}))) == ["enabled"]
  assert tools.music_write(status, "duckLevel", 55.0) == ("/api/spotify/preferences", {"duckLevel": 55})
  assert tools.music_write(status, "enabled", "Off") == ("/api/spotify/enable", {"enabled": False})
  assert tools.music_write(status, "source", "Phone relay") == ("/api/spotify/preferences", {"source": "phone"})
  assert not rows["source"]["available"], "phone relay needs a chosen phone"
  chosen = rows_by_key(tools.music_rows({**status, "preferences": {**status["preferences"], "phoneAddress": "C0", "phoneName": "iPhone"}}))
  assert chosen["source"]["available"] and chosen["source"]["choices"] == ["Spotify Connect", "Phone relay"]


def test_phone_screen_page_sends_the_web_payloads():
  rows = rows_by_key(tools.phone_rows(PHONE))
  assert rows["preferredPhone"]["value"] == "moto g" and rows["side"]["choices"] == ["Left", "Right"]
  assert tools.phone_write(PHONE, "preferredPhone", "iPhone") == \
    ("/api/phone-projection", {"preferredPhone": {"kind": "iphone", "address": "C0:2C:5C:34:CB:DD"}})
  assert tools.phone_write(PHONE, "preferredPhone", "None") == ("/api/phone-projection", {"preferredPhone": None})
  assert tools.phone_write(PHONE, "audio", "Phone") == ("/api/phone-projection", {"audio": "phone"})
  assert not rows_by_key(tools.phone_rows({**PHONE, "enabled": False}))["side"]["available"]


def test_navigation_sets_a_destination_from_saved_and_recent_places():
  home = {"id": "h", "name": "7952 Garden Stone Ct", "latitude": 36.3, "longitude": -115.3, "address": "Las Vegas", "label": "home"}
  cafe = {"id": "c", "name": "Cafe", "latitude": 36.1, "longitude": -115.1}
  status = {"favorites": [cafe, home], "recents": [home, {"id": "s", "name": "Store", "latitude": 36.0, "longitude": -115.0}],
            "destination": None, "revision": "r2"}
  row = rows_by_key(tools.navigation_rows(status))["destination"]
  assert row["choices"] == ["None", "Home", "Cafe", "Store"] and row["value"] == "None" and not inline_choices(row)
  assert tools.navigation_write(status, "destination", "Home") == ("/api/navigation/action", {
    "action": "select", "revision": "r2",
    "destination": {"name": "7952 Garden Stone Ct", "latitude": 36.3, "longitude": -115.3, "address": "Las Vegas"}})
  assert tools.navigation_write(status, "destination", "None") == ("/api/navigation/action", {"action": "clear", "revision": "r2"})
  shared = {**status, "destination": {"id": "x", "name": "Shared place", "latitude": 1.0, "longitude": 2.0}}
  assert rows_by_key(tools.navigation_rows(shared))["destination"]["value"] == "Shared place"


def test_navigation_writes_carry_the_revision():
  status = {"avoidTolls": False, "turnSlowdownPercent": 50, "revision": "r1", "destination": None}
  assert tools.navigation_write(status, "avoidTolls", "On") == \
    ("/api/navigation/action", {"action": "configure", "revision": "r1", "patch": {"avoidTolls": True}})


def test_starport_page_is_read_only():
  rows = tools.starport_rows({"enabled": True, "identity": {"installed": True, "days_left": 10}})
  assert all(not row["available"] and row.get("status") for row in rows)
  page = tools.page("tool:starport", {"enabled": True}, True)
  with pytest.raises(ValueError):
    tools.write(page, 0, "Off")


def test_tools_section_is_added_once():
  manifest = {"sections": [{"id": "device", "pages": [{"id": "power"}]}]}
  once = tools.with_tools(manifest)
  assert tools.with_tools(once)["sections"] == once["sections"]
  assert [p["id"] for p in once["sections"][-1]["pages"]] == ["tool:models", "tool:music", "tool:phone", "tool:navigation", "tool:starport"]
  assert tools.with_tools(None) is None


class Transport:
  def __init__(self):
    self.calls = []
    self.status = dict(PHONE)

  def request(self, method, path, payload=None):
    self.calls.append((method, path, payload))
    if path == "/api/settings/pages/hub":
      return 200, {"manifest": {"sections": []}, "settingsMode": "simple", "parked": True}
    if path == "/api/phone-projection" and method == "GET":
      return 200, dict(self.status)
    if path == "/api/phone-projection":
      if "side" in payload:
        self.status["side"] = payload["side"]
        return 200, dict(self.status)
      return 409, {"error": "Choose a paired phone."}
    return 404, {"error": "Capability unavailable"}


def drain(client):
  while client.process_one():
    pass


def test_client_loads_app_pages_and_saves_through_the_app_api():
  transport = Transport()
  client = ProjectionSettingsClient(transport=transport, clock=lambda: 0.0, start_worker=False)
  client.activate()
  drain(client)
  assert client.snapshot().manifest["sections"][-1]["id"] == "tools"
  client.load_page("tool:phone")
  drain(client)
  page = client.snapshot().page_data
  side = next(i for i, row in enumerate(page["rows"]) if row.get("key") == "side")
  client.commit_value("tool:phone", "tool:phone", side, "Right", "Side")
  drain(client)
  assert ("POST", "/api/phone-projection", {"side": "right"}) in transport.calls
  snap = client.snapshot()
  assert snap.toast[1] == "ok" and rows_by_key(snap.page_data["rows"])["side"]["value"] == "Right"
  enabled = next(i for i, row in enumerate(page["rows"]) if row.get("key") == "enabled")
  client.commit_value("tool:phone", "tool:phone", enabled, "Off", "Phone Screen")
  drain(client)
  assert client.snapshot().toast[:2] == ("Choose a paired phone.", "error")


def test_client_shows_an_app_the_device_does_not_have():
  client = ProjectionSettingsClient(transport=Transport(), clock=lambda: 0.0, start_worker=False)
  client.activate()
  drain(client)
  client.load_page("tool:music")
  drain(client)
  rows = client.snapshot().page_data["rows"]
  assert [(row["label"], row["value"]) for row in rows] == [("Music", "Capability unavailable")]
