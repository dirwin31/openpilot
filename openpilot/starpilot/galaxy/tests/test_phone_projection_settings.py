import pytest

from openpilot.starpilot.galaxy import phone_projection
from openpilot.starpilot.system.phone_projection import settings


class Reader(phone_projection.StatusReader):
  def __init__(self, status):
    self.status = status

  def read(self, now=None):
    return self.status


def test_snapshot_off_by_default(tmp_path):
  value = phone_projection.snapshot(Reader({}), root=tmp_path)
  assert value["enabled"] is False and value["state"] == "off" and value["side"] == "right"


def test_save_turns_on_and_picks_side_and_audio(tmp_path):
  from openpilot.starpilot.soloist.paths import Layout
  value = phone_projection.save({"enabled": True, "side": "left", "audio": "music"}, root=tmp_path, music_layout=Layout(tmp_path / "soloist"))
  assert (value["enabled"], value["side"], value["audio"]) == (True, "left", "music")
  assert settings.enabled(tmp_path)
  phone_projection.save({"enabled": False}, root=tmp_path)
  assert not settings.enabled(tmp_path) and settings.load(tmp_path).side == "left"


@pytest.mark.parametrize("payload", [{}, {"side": "top"}, {"audio": "car"}, {"enabled": "yes"}, []])
def test_save_rejects_bad_values(tmp_path, payload):
  with pytest.raises(ValueError):
    phone_projection.save(payload, root=tmp_path)


def test_keeping_audio_on_the_phone_ends_the_phone_screen_music_source(tmp_path):
  from openpilot.starpilot.soloist import preferences
  from openpilot.starpilot.soloist.paths import Layout
  music = Layout(tmp_path / "soloist")
  preferences.save(preferences.Preferences(source="projection", output="test"), music)
  phone_projection.save({"audio": "music"}, root=tmp_path / "pp", music_layout=music)
  assert preferences.load(music).source == "projection"
  phone_projection.save({"audio": "phone"}, root=tmp_path / "pp", music_layout=music)
  assert preferences.load(music).source == "spotify"


def test_music_output_makes_the_phone_screen_the_music_source(tmp_path):
  from openpilot.starpilot.soloist import preferences
  from openpilot.starpilot.soloist.paths import Layout
  music = Layout(tmp_path / "soloist")
  preferences.save(preferences.Preferences(source="phone", output="starport"), music)
  phone_projection.save({"audio": "music"}, root=tmp_path / "pp", music_layout=music)
  saved = preferences.load(music)
  assert (saved.source, saved.output) == ("projection", "starport")


def test_snapshot_reports_the_active_phone(tmp_path):
  phone_projection.save({"enabled": True}, root=tmp_path)
  value = phone_projection.snapshot(Reader({"state": "active", "kind": "carplay", "phone": "iPhone"}), root=tmp_path)
  assert (value["state"], value["kind"], value["phone"]) == ("active", "carplay", "iPhone")


def test_snapshot_passes_each_phone_types_setup_state(tmp_path):
  phone_projection.save({"enabled": True}, root=tmp_path)
  status = {"state": "waiting", "carplay": {"state": "unavailable", "message": "Add the CarPlay key."},
            "android": {"state": "bogus", "message": "x"}}
  value = phone_projection.snapshot(Reader(status), root=tmp_path)
  assert value["carplay"] == {"state": "unavailable", "message": "Add the CarPlay key."}
  assert value["android"] == {"state": "", "message": ""}
  off = phone_projection.snapshot(Reader(status), root=tmp_path / "off")
  assert off["carplay"] == {"state": "", "message": ""}


def test_car_only_phones_toggle_and_show(tmp_path):
  phone = "AA:BB:CC:DD:EE:FF"
  phone_projection.save({"enabled": True, "carOnly": {"address": phone.lower(), "on": True}}, root=tmp_path)
  assert settings.load(tmp_path).car_only == (phone,)
  status = {"carOn": False, "phones": [{"address": phone, "name": "iPhone", "kind": "iphone"},
                                       {"address": "bad", "name": "x", "kind": "iphone"}]}
  value = phone_projection.snapshot(Reader(status), root=tmp_path)
  assert value["phones"] == [{"address": phone, "name": "iPhone", "kind": "iphone", "carOnly": True}] and value["carOn"] is False
  phone_projection.save({"carOnly": {"address": phone, "on": False}}, root=tmp_path)
  assert settings.load(tmp_path).car_only == ()


@pytest.mark.parametrize("value", [{"address": "nope", "on": True}, {"address": "AA:BB:CC:DD:EE:FF"}, "AA:BB:CC:DD:EE:FF"])
def test_car_only_rejects_bad_values(tmp_path, value):
  with pytest.raises(ValueError):
    phone_projection.save({"carOnly": value}, root=tmp_path)


def test_onroad_disconnect_requires_projection_and_positive_drive_state(tmp_path, monkeypatch):
  from unittest.mock import Mock
  params = Mock()
  phone_projection.save({"onroadDisconnect": True}, root=tmp_path)
  load = settings.load
  monkeypatch.setattr(settings, "load", lambda root=tmp_path: load(root))
  params.get.return_value = False
  assert not settings.onroad_hotspot(params)
  assert phone_projection.save({"enabled": True}, root=tmp_path)["onroadDisconnect"]
  assert settings.onroad_hotspot(params)
  for parked in (True, None):
    params.get.return_value = parked
    assert not settings.onroad_hotspot(params)


def test_onroad_disconnect_targets_only_home_station():
  from unittest.mock import Mock
  from openpilot.starpilot.galaxy.hotspot_daemon import disconnect_home
  uuid = '11111111-1111-1111-1111-111111111111'
  for device, name, mode, disconnect in [('wlan0', 'Home', 'infrastructure', True),
                                        ('wlan0', 'starpilot-starport', 'infrastructure', False),
                                        ('aa0', 'Car', 'infrastructure', False),
                                        ('wlan0', 'Tether', 'ap', False)]:
    cli = Mock()
    cli.call.side_effect = [f'{device}:802-11-wireless:{uuid}:{name}', mode, '']
    assert disconnect_home(cli) == ([uuid] if disconnect else [])
    assert (('connection', 'down', 'uuid', uuid) in [call.args for call in cli.call.call_args_list]) == disconnect


def test_rejoin_home_brings_back_parked_networks_and_gives_up_eventually():
  from unittest.mock import Mock
  from openpilot.starpilot.galaxy.hotspot_daemon import REJOIN_ATTEMPTS, rejoin_home
  home, gone = '11111111-1111-1111-1111-111111111111', '22222222-2222-2222-2222-222222222222'
  cli = Mock()
  cli.call.side_effect = lambda *args, **kwargs: (_ for _ in ()).throw(OSError('no network')) if gone in args else ''
  parked = {home: 0, gone: 0}
  rejoin_home(cli, parked)
  assert parked == {gone: 1}
  assert cli.call.call_args_list[0].args == ('connection', 'up', 'uuid', home, '--wait', '20')
  for _ in range(REJOIN_ATTEMPTS):
    rejoin_home(cli, parked)
  assert parked == {}


@pytest.mark.parametrize("started", [True, False])
def test_drive_only_controls_hotspot_and_phone_runners_together(started):
  from unittest.mock import Mock
  params = Mock()
  params.get.return_value = not started
  drive_only = settings.Settings(enabled=True, onroad_disconnect=True)
  assert drive_only.projection_allowed(started) is started
  assert drive_only.hotspot_override(params) is started
  for enabled in (True, False):
    ordinary = settings.Settings(enabled=enabled)
    assert ordinary.projection_allowed(started) is enabled
    assert ordinary.hotspot_override(params) is None


def test_preferred_phone_and_offroad_status(tmp_path):
  phone = {"address": "AA:BB:CC:DD:EE:FF", "kind": "android"}
  value = phone_projection.save({"preferredPhone": phone, "enabled": True}, root=tmp_path)
  assert value["preferredPhone"] == phone["address"]
  assert settings.load(tmp_path).preferred_kind == "android"
  reader = Reader({"state": "connecting", "message": "Connecting to Pixel"})
  value = phone_projection.snapshot(reader, root=tmp_path, offroad=True)
  assert (value["state"], value["message"]) == ("connecting", "Connecting to Pixel")
  phone_projection.save({"onroadDisconnect": True}, root=tmp_path)
  value = phone_projection.snapshot(reader, root=tmp_path, offroad=True)
  assert (value["state"], value["message"]) == ("idle", "")
  assert phone_projection.save({"preferredPhone": None}, root=tmp_path)["preferredPhone"] == ""


def test_legacy_preference_matches_visible_selection(tmp_path):
  import json
  phone = "AA:BB:CC:DD:EE:FF"
  for fields, selected in [({"android": phone}, phone), ({"iphone": phone}, phone),
                           ({"android": phone, "iphone": "11:22:33:44:55:66"}, ""), ({"android": ":" * 17}, "")]:
    (tmp_path / "settings.json").write_text(json.dumps(fields))
    assert phone_projection.snapshot(root=tmp_path)["preferredPhone"] == selected
    saved = settings.load(tmp_path)
    assert (saved.iphone or saved.android) == selected


def test_preferred_android_unavailable():
  from openpilot.starpilot.system.phone_projection.daemon import build_status
  status = build_status(settings.Settings(enabled=True, preferred_kind="android"), (640, 480), {}, None)
  assert status["android"]["state"] == "unavailable"
  assert "unavailable" in status["message"]


def test_session_disconnect_keeps_pairing_and_allows_resume(tmp_path):
  address = "AA:BB:CC:DD:EE:FF"
  phone_projection.save({"enabled": True, "preferredPhone": {"kind": "iphone", "address": address}}, root=tmp_path)
  for _ in range(2):
    value = phone_projection.save({"sessionPaused": True}, root=tmp_path)
    assert value["state"] == "paused" and value["enabled"] and value["preferredPhone"] == address
  assert phone_projection.snapshot(root=tmp_path)["sessionPaused"]
  assert not phone_projection.save({"sessionPaused": False}, root=tmp_path)["sessionPaused"]
  phone_projection.save({"sessionPaused": True}, root=tmp_path)
  phone_projection.save({"enabled": False}, root=tmp_path)
  assert not phone_projection.save({"enabled": True}, root=tmp_path)["sessionPaused"]


def test_pause_stops_the_service_and_releases_the_starport_half(tmp_path, monkeypatch):
  from openpilot.system.manager import process_config
  from openpilot.starpilot.system.phone_projection.car_split import car_split
  from openpilot.starpilot.system.starport.projection_geometry import projection_geometry
  configured = settings.update(tmp_path, enabled=True)
  monkeypatch.setattr(settings, "_pause_file", lambda root: tmp_path / "paused")
  monkeypatch.setattr(settings, "enabled", lambda: True)
  monkeypatch.setattr(process_config, "COMMA_HARDWARE", True)
  monkeypatch.setattr(process_config.platform, "system", lambda: "Linux")
  geometry = projection_geometry(1280, 720)
  for paused in (False, True, True, False):
    settings.set_session_paused(paused)
    assert process_config.phone_projection_enabled(True, None, None) is not paused
    assert (car_split(geometry, settings=configured) is None) is paused


def test_paired_phones_show_before_the_service_lists_them(tmp_path):
  phone_projection.save({"enabled": True}, root=tmp_path)
  devices = [{"address": "AA:BB:CC:00:00:01", "name": "moto g", "paired": True, "phone": True, "iphone": False},
             {"address": "AA:BB:CC:00:00:02", "name": "iPhone", "paired": True, "phone": True, "iphone": True},
             {"address": "AA:BB:CC:00:00:03", "name": "Honda CIVIC", "paired": True, "phone": False, "iphone": False},
             {"address": "11:22:33:44:55:66", "name": "Seen", "paired": False, "phone": True, "iphone": False}]
  value = phone_projection.snapshot(Reader({}), root=tmp_path, paired=lambda: devices)
  assert [(p["name"], p["kind"]) for p in value["phones"]] == [("moto g", "android"), ("iPhone", "iphone")]
  # The running service's own list wins; a Bluetooth failure leaves the list empty.
  listed = {"phones": [{"address": "AA:BB:CC:00:00:02", "name": "iPhone", "kind": "iphone"}]}
  assert len(phone_projection.snapshot(Reader(listed), root=tmp_path, paired=lambda: devices)["phones"]) == 1
  assert phone_projection.snapshot(Reader({}), root=tmp_path, paired=lambda: (_ for _ in ()).throw(OSError("bluetooth down")))["phones"] == []
  assert phone_projection.save({"side": "left"}, root=tmp_path, paired=lambda: devices)["phones"][0]["name"] == "moto g"


def test_audio_route_reports_music_source_write_failure(tmp_path, monkeypatch):
  from openpilot.starpilot.soloist import preferences
  from openpilot.starpilot.soloist.paths import Layout

  def fail(*_args):
    raise OSError("source write failed")

  monkeypatch.setattr(preferences, "save", fail)
  with pytest.raises(OSError, match="source write failed"):
    phone_projection.save({"audio": "music"}, root=tmp_path / "pp", music_layout=Layout(tmp_path / "soloist"))


def test_phone_picture_hides_without_disconnecting(tmp_path):
  phone_projection.save({"enabled": True}, root=tmp_path)
  assert phone_projection.snapshot(Reader({}), root=tmp_path)["showScreen"]
  value = phone_projection.save({"showScreen": False}, root=tmp_path)
  assert value["enabled"] and not value["showScreen"] and not value["sessionPaused"]
  with pytest.raises(ValueError):
    phone_projection.save({"showScreen": "off"}, root=tmp_path)
