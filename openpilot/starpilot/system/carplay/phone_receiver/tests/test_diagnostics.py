import logging
import re

import pytest

from openpilot.starpilot.system.carplay.phone_receiver.tests.fake_phone import TUNNEL_UUID, request, wait_for
from openpilot.starpilot.system.carplay.phone_receiver.tests.test_crypto_media import AVCC, box


@pytest.fixture
def lines(caplog):
  caplog.set_level(logging.INFO, logger="phone_receiver")
  return lambda: [record.getMessage() for record in caplog.records if record.name == "phone_receiver"]


def test_a_normal_session_can_be_followed(bench, lines):
  phone = bench.connected()
  start = lines()
  assert [re.sub(r"\d+ bytes", "N bytes", line) for line in start] == [
    "request POST pair-verify, N bytes", "request POST pair-verify, N bytes", "control channel encrypted",
    "request SETUP other, N bytes", "event channel open",
  ]
  assert start[0] == "request POST pair-verify, 5 bytes"

  phone.setup_streams({"type": 100}, {"type": 130, "clientTypeUUID": TUNNEL_UUID}, {"type": 101, "unwanted": True}, {"type": 999})
  assert lines()[-2:] == ["streams asked for: 100 130 101 999", "streams answered: 100 130"]
  phone.setup_streams({"type": 999})
  assert lines()[-1] == "streams answered: none"

  wire, screen = phone.open_screen()
  wire.send(screen.packet(1, b"unusable"))
  for _ in range(3):
    wire.send(screen.packet(1, box(b"avcC", AVCC)) + screen.video(b"x"))
  wait_for(lambda: bench.host.count("video_frame") == 3)
  assert lines()[-2:] == ["screen stream: first codec config", "screen stream: first frame"]
  wire, screen = phone.open_screen()  # a new stream reports again
  wire.send(screen.video(b"x"))
  wait_for(lambda: lines()[-1] == "screen stream: first frame")

  phone.ask("TEARDOWN", "/", {"streams": [{"type": 110}, {"type": 100}]})
  assert lines()[-1] == "teardown of streams: 110 100"
  phone.ask("TEARDOWN", "/")
  assert lines()[-2:] == ["request TEARDOWN other, 0 bytes", "teardown of streams: all"]


def test_frequent_requests_are_not_logged(bench, lines):
  phone = bench.connected()
  before = lines()
  assert phone.ask("POST", "/feedback")[0] == phone.ask("POST", "/command", {"type": "x"})[0] == phone.ask("GET", "/feedback")[0] == 200
  assert lines() == before
  phone.ask("RECORD", "rtsp://car/command")  # the path does not hide a session request
  assert lines()[-1] == "request RECORD other, 0 bytes"


def test_failed_stream_setup_is_visible(bench, lines):
  phone = bench.connected()
  assert phone.ask("SETUP", "/", {"streams": [{"type": 101}, {"type": 100, "explode": True}]})[0] == 500
  assert lines()[-3:] == ["streams asked for: 101 100", "streams answered: none, setup failed", "request failed: RuntimeError"]


def test_nothing_the_phone_wrote_reaches_the_log(bench, lines):
  phone = bench.connected()
  phone.control.send(request("LEAKMETHOD", "rtsp://leakhost/leakpath?leakquery", b"leakbody"))
  assert phone.answer()[0] == 200
  assert lines()[-1] == "request other other, 8 bytes"
  phone.ask("GET", "/leak/info")
  assert lines()[-1] == "request GET info, 0 bytes"
  phone.ask("SETUP", "/leakpath", {"streams": [{"type": "leaktype"}, {"type": 2**63}, {"type": True}]})
  assert "streams asked for: other other other" in lines()
  phone.ask("TEARDOWN", "/", {"streams": [{"type": 987654321987}, *({"type": 7} for _ in range(500))]})
  assert lines()[-1] == "teardown of streams: other" + " 7" * 15
  wire, screen = phone.open_screen(918273645)
  wire.send(screen.video(b"leakvideo"))
  phone.open_tunnel(546372819)
  wait_for(lambda: bench.host.count("video_frame") and bench.host.count("tunnel_opened"))
  text = "\n".join(lines())
  ports = [phone.timing.getsockname()[1], phone.ports["eventPort"], phone.ports["timingPort"], *(wire.sock.getpeername()[1] for wire in phone.extra)]
  for secret in ("leak", "LEAK", "127.0.0.1", "987654321987", "918273645", "546372819", str(2**63), TUNNEL_UUID, "Car", "02:00", *map(str, ports)):
    assert secret not in text
