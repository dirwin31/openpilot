"""CarPlay route guidance carried in the Wi-Fi session's iAP2 tunnel becomes phone guidance for navigationd."""
import json
import socket
import threading
import time

import pytest

from openpilot.starpilot.navigation.phone import PhoneNavigationPublisher, read_phone_navigation, select_navigation
from openpilot.starpilot.system.carplay.phone_iap2.tests.phone import SocketPhone, PhoneApp, make_config, param
from openpilot.starpilot.system.phone_projection import guidance as g
from openpilot.starpilot.system.phone_projection.guidance_log import GuidanceLog, nav_app


def u8(ident, value):
  return param(ident, bytes([value]))


def u16(ident, *values):
  return param(ident, b"".join(value.to_bytes(2, "big") for value in values))


def u32(ident, value):
  return param(ident, value.to_bytes(4, "big"))


def text(ident, value):
  return param(ident, value.encode() + b"\0")


class Timer:
  def __init__(self, delay, fn, args=()):
    self.daemon = False

  def start(self):
    pass


@pytest.fixture
def unit(tmp_path):
  publisher = PhoneNavigationPublisher(path=tmp_path / 'phone.json')
  return g.CarPlayGuidance(publisher=publisher, log=lambda m: None, timer=Timer), publisher.path


def maneuver(index, kind, road='', side=0):
  body = u16(1, index) + u8(3, kind) + u8(8, side)
  if road:
    body += text(4, road)
  return g.ROUTE_GUIDANCE_MANEUVER_UPDATE, body


def route(state=1, current=None, distance=None, remaining=None, seconds=None):
  body = u8(1, state)
  if current is not None:
    body += u16(13, *current)
  if distance is not None:
    body += u32(10, distance)
  if remaining is not None:
    body += u32(7, remaining)
  if seconds is not None:
    body += param(6, seconds.to_bytes(8, 'big'))
  return g.ROUTE_GUIDANCE_UPDATE, body


def test_maneuver_and_route_updates_publish_the_next_turn(unit):
  guidance, path = unit
  guidance.handle_frame(*maneuver(0, 2, 'Main St'))
  assert read_phone_navigation(time.monotonic_ns(), path) is None  # no current maneuver yet
  guidance.handle_frame(*route(current=[0, 1], distance=180, remaining=5200, seconds=600))
  phone = read_phone_navigation(time.monotonic_ns(), path)
  assert phone['source'] == 'carPlay' and phone['maneuverType'] == 'turn' and phone['maneuverModifier'] == 'right'
  assert phone['roadName'] == 'Main St' and phone['distanceMeters'] == 180
  assert phone['remainingMeters'] == 5200 and phone['remainingSeconds'] == 600


def test_next_maneuver_drops_the_old_distance_and_exits_keep_their_side(unit):
  guidance, path = unit
  guidance.handle_frame(*maneuver(0, 1, 'Elm St'))
  guidance.handle_frame(*maneuver(1, 23, 'I-15 N'))
  guidance.handle_frame(*route(current=[0], distance=40))
  guidance.handle_frame(*route(current=[1]))
  phone = read_phone_navigation(time.monotonic_ns(), path)
  assert (phone['maneuverType'], phone['maneuverModifier'], phone['roadName']) == ('off ramp', 'right', 'I-15 N')
  assert 'distanceMeters' not in phone


@pytest.mark.parametrize("state", [0, 2])
def test_no_route_or_arrival_ends_guidance(unit, state):
  guidance, path = unit
  guidance.handle_frame(*maneuver(0, 1))
  guidance.handle_frame(*route(current=[0], distance=90))
  assert read_phone_navigation(time.monotonic_ns(), path)['active']
  guidance.handle_frame(*route(state=state))
  assert read_phone_navigation(time.monotonic_ns(), path) is None and guidance.step == {}


def test_rerouting_holds_the_last_step(unit):
  guidance, path = unit
  guidance.handle_frame(*maneuver(0, 1))
  guidance.handle_frame(*route(current=[0], distance=90))
  before = read_phone_navigation(time.monotonic_ns(), path)
  guidance.handle_frame(*route(state=5, current=[0], distance=60))
  assert read_phone_navigation(time.monotonic_ns(), path)['distanceMeters'] == before['distanceMeters']


def test_unreadable_frames_are_ignored(unit):
  guidance, path = unit
  guidance.handle_frame(g.ROUTE_GUIDANCE_UPDATE, b'\x00\x09\x00')
  assert read_phone_navigation(time.monotonic_ns(), path) is None


def test_runner_carries_tunnel_guidance_to_navigation_and_ends_it_with_the_session(tmp_path, monkeypatch):
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner
  from openpilot.starpilot.system.phone_projection.runtime import NowPlayingState, TouchTracker

  class Audio:
    def request(self, wanted):
      pass

  publisher = PhoneNavigationPublisher(path=tmp_path / 'phone.json')
  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.lock, runner.touches, runner.state, runner.pipe = threading.Lock(), TouchTracker(), "active", None
  runner.message = ""
  runner.phone = "iPhone"
  runner.trace = GuidanceLog("iPhone", directory=tmp_path / "logs")
  runner.ctx = type("Ctx", (), {"audio": Audio(), "log": staticmethod(lambda m: None)})()
  runner.tunnel = runner.guidance = None
  runner.track = NowPlayingState()
  runner.guidance_factory = lambda: g.CarPlayGuidance(publisher=publisher, log=lambda m: None, timer=Timer)
  runner.handoff = make_config()

  phone_sock, bridge = socket.socketpair()
  app = PhoneApp(runner.handoff.signer, tunnel=True)
  phone = SocketPhone(phone_sock, app)
  phone.start()

  class AirPlay:
    def send_iap(self, data):
      bridge.sendall(data)
      return True
  session = AirPlay()
  monkeypatch.setattr(runner, "session", session, raising=False)

  def pump():
    try:
      while (data := bridge.recv(65536)):
        runner.on_iap_tunnel_data(data)
    except OSError:
      pass
  runner.on_iap_tunnel_open(session)
  threading.Thread(target=pump, daemon=True).start()
  try:
    deadline = time.monotonic() + 5
    while 0x5200 not in app.ids() and time.monotonic() < deadline:
      time.sleep(0.02)
    app.say(g.ROUTE_GUIDANCE_MANEUVER_UPDATE, u16(1, 0) + u8(3, 1) + text(4, 'Elm St'))
    app.say(g.ROUTE_GUIDANCE_UPDATE, u8(1, 1) + u16(13, 0) + u32(10, 120) + text(0x13, 'Google Maps'))
    deadline = time.monotonic() + 5
    while (value := read_phone_navigation(time.monotonic_ns(), publisher.path)) is None and time.monotonic() < deadline:
      time.sleep(0.02)
    assert value is not None and value['roadName'] == 'Elm St'
    now = time.monotonic_ns()
    selected = select_navigation({'status': 'noDestination'}, value, now_ns=now, drive_id=now - 1)
    assert selected['source'] == 'phone:carPlay' and selected['status'] == 'guiding'
    runner.on_session_closed(session)
    assert runner.tunnel is None and read_phone_navigation(time.monotonic_ns(), publisher.path) is None
    events = [json.loads(line) for line in next((tmp_path / "logs").glob("carplay-*.jsonl")).read_text().splitlines()]
    names = [e["event"] for e in events]
    for name in ("session_start", "tunnel_open", "maneuver", "route_state", "nav_app", "step", "navigation", "session_end"):
      assert name in names
    assert next(e for e in events if e["event"] == "nav_app")["app"] == "googleMaps"
    step = next(e for e in events if e["event"] == "step")
    assert step["roadName"] == "Elm St" and step["distanceMeters"] == 120 and step["known"]
    end = events[-1]
    assert end["guidance"] and end["apps"] == ["googleMaps"] and end["received"]["0x5201"] >= 1
  finally:
    bridge.shutdown(socket.SHUT_RDWR)
    phone.join(5)
    bridge.close()


@pytest.mark.parametrize("source, app", [("Google Maps", "googleMaps"), ("Maps", "appleMaps"), ("Apple Maps", "appleMaps"),
                                         ("Waze", "waze"), ("Some Nav", "other"), ("", "")])
def test_nav_app_names_the_navigating_app(source, app):
  assert nav_app(source) == app


def test_guidance_log_keeps_only_the_newest_files(tmp_path):
  for i in range(5):
    (tmp_path / f"carplay-2026010{i}-000000.jsonl").write_text("{}\n")
  log = GuidanceLog("iPhone", directory=tmp_path, keep=3)
  log.close("done")
  files = sorted(p.name for p in tmp_path.glob("carplay-*.jsonl"))
  assert len(files) == 3 and "carplay-20260104-000000.jsonl" in files
  log.event("after_close")
  assert "after_close" not in log.path.read_text()


def test_guidance_log_keeps_raw_frames_without_repeats(tmp_path):
  trace = GuidanceLog("iPhone", directory=tmp_path)
  body = u8(1, 1)
  trace.raw(0x5201, body)
  trace.raw(0x5201, body)
  trace.raw(0x5201, b'\x00')
  lines = [json.loads(line) for line in trace.path.read_text().splitlines()]
  raw = [line for line in lines if line["event"] == "raw"]
  assert len(raw) == 2
  assert raw[0]["message"] == "0x5201" and raw[0]["params"] == [[1, "01"]]
  assert raw[1]["params"] is None and raw[1]["payload"] == "00"


def test_source_capability_changes_with_app(unit):
  guidance, path = unit
  guidance.handle_frame(*maneuver(0, 2, 'Main St'))
  guidance.handle_frame(g.ROUTE_GUIDANCE_UPDATE, text(19, 'Maps') + u8(20, 1) + u16(13, 0))
  assert guidance.supported is True and read_phone_navigation(time.monotonic_ns(), path)
  guidance.handle_frame(g.ROUTE_GUIDANCE_UPDATE, text(19, 'Waze') + u8(20, 0))
  guidance.handle_frame(*route(current=[0]))
  assert guidance.supported is False and read_phone_navigation(time.monotonic_ns(), path) is None
  guidance.handle_frame(g.ROUTE_GUIDANCE_UPDATE, text(19, 'Maps'))
  assert guidance.supported is None and not guidance.maneuvers


def test_lane_set_and_exit_reach_navigation_card(unit):
  guidance, path = unit
  left = u16(0, 0) + u8(1, 0) + param(2, (-90).to_bytes(2, 'big', signed=True))
  right = u16(0, 1) + u8(1, 2) + u16(2, 0) + u16(2, 45) + u16(3, 45)
  guidance.handle_frame(g.LANE_GUIDANCE, u16(1, 8) + param(2, right) + param(2, left))
  guidance.handle_frame(g.ROUTE_GUIDANCE_MANEUVER_UPDATE, u16(1, 1) + u8(3, 23) + u16(12, 8) + text(13, '42A'))
  guidance.handle_frame(g.ROUTE_GUIDANCE_UPDATE, u16(13, 1) + u16(16, 8) + u8(18, 1))
  now = time.monotonic_ns()
  phone = read_phone_navigation(now, path)
  instruction = select_navigation({'status': 'noDestination'}, phone, now_ns=now, drive_id=now - 1)['instruction']
  assert instruction['text'] == 'Exit 42A'
  assert instruction['lanes'] == [{'active': False, 'directions': ['left'], 'activeDirection': ''},
                                  {'active': True, 'directions': ['straight', 'slightRight'], 'activeDirection': 'slightRight'}]
  guidance.handle_frame(g.ROUTE_GUIDANCE_UPDATE, u8(18, 0))
  assert 'lanes' not in read_phone_navigation(time.monotonic_ns(), path)


def test_google_maps_exit_in_the_description_reaches_navigation_card(unit):
  assert g.description_exit('76B  I-15 S') == '76B' and g.description_exit('Exit 42a') == '42A'
  assert g.description_exit('589 W Sahara Ave') == '' and g.description_exit('US-95 South') == ''
  assert g.description_exit('95') == '' and g.description_exit('') == ''
  guidance, path = unit
  guidance.handle_frame(g.ROUTE_GUIDANCE_MANEUVER_UPDATE,
                        u16(1, 1) + u8(3, 23) + text(2, '76B  I-15 S') + text(4, 'I-15 S'))
  guidance.handle_frame(*route(current=[1], distance=900))
  now = time.monotonic_ns()
  phone = read_phone_navigation(now, path)
  assert phone['exitNumber'] == '76B'
  instruction = select_navigation({'status': 'noDestination'}, phone, now_ns=now, drive_id=now - 1)['instruction']
  assert instruction['text'] == 'Exit 76B · I-15 S'
