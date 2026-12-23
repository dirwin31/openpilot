import plistlib
import socket
import struct
import threading
import time

import pytest

from openpilot.starpilot.system.carplay.phone_receiver.tests.conftest import descriptors
from openpilot.starpilot.system.carplay.phone_receiver.tests.fake_phone import (
  SHARED, TO_PHONE, TO_RECEIVER, TUNNEL_UUID, Phone, Screen, Sealer, media, request, wait_for,
)
from openpilot.starpilot.system.carplay.phone_receiver import Codec, MediaKey, hid
from openpilot.starpilot.system.carplay.phone_receiver.net import Loop, PhonePort, host_identity
from openpilot.starpilot.system.carplay.phone_receiver.tests.test_crypto_media import AVCC, PPS, SPS, START, box, message
from openpilot.starpilot.system.carplay.phone_receiver.tests.test_wire import raw_plist


def test_before_verification(bench):
  phone = bench.phone()
  for method, path in (("SETUP", "rtsp://car/1"), ("RECORD", "rtsp://car/1"), ("TEARDOWN", "rtsp://car/1"), ("POST", "/command")):
    assert phone.ask(method, path, {"timingPort": 5000, "type": "x"})[0] == 403
  status, headers, body = phone.ask("GET", "/info")
  assert (status, headers["Server"], headers["CSeq"]) == (200, "AirTunes/950.7.1", "5")
  assert headers["Content-Type"] == "application/x-apple-binary-plist"
  assert plistlib.loads(body)["name"] == "Car"
  status, headers, body = phone.ask("POST", "/pair-setup", b"abc")
  assert (status, headers["Content-Type"], body) == (200, "application/pairing+tlv8", b"setup:abc")
  status, headers, body = phone.ask("POST", "/auth-setup", b"abc")
  assert (status, headers["Content-Type"], body) == (200, "application/octet-stream", b"auth:abc")
  assert phone.ask("OPTIONS", "*")[::2] == (200, b"")
  phone.control.send(request("GET", "/info", version="HTTP/1.1"))
  assert phone.control.message()[0] == "HTTP/1.1 200 OK"
  assert not bench.host.log


def test_encrypted_bytes_may_follow_verification_at_once(bench):
  phone = bench.phone()
  early = Sealer(TO_RECEIVER)(request("GET", "/info", sequence=9))
  phone.control.sock.sendall(request("POST", "/pair-verify", b"finish") + early[:30])
  assert phone.answer()[2] == b"done"
  phone.control.sock.sendall(early[30:])
  phone.control.encrypt(TO_RECEIVER, TO_PHONE)
  status, headers, _ = phone.answer()
  assert (status, headers["CSeq"]) == (200, "9")


def test_plaintext_after_verification_ends_the_session(bench):
  phone = bench.phone()
  phone.verify()
  phone.control.sock.sendall(request("GET", "/info"))
  assert phone.control.ended()
  wait_for(lambda: bench.host.count("session_closed") == 1)


def test_verified_session_cannot_verify_again(bench):
  phone = bench.connected()
  assert phone.ask("POST", "/pair-verify", b"finish")[0] == 455


def test_order_of_setup(bench):
  phone = bench.phone()
  phone.verify()
  assert phone.ask("RECORD", "rtsp://car/1")[0] == 455
  assert phone.ask("SETUP", "rtsp://car/1", {"streams": []})[0] == 455
  assert phone.ask("SETUP", "rtsp://car/1", b"junk")[0] == 400
  ports = phone.setup_session()
  assert ports["enabledFeatures"] == ["iAPChannel", "viewAreas"]
  assert phone.setup_session() == ports  # still waiting for its first connection


def test_active_is_reported_once_until_a_full_teardown(bench):
  phone = bench.connected()
  for _ in range(2):
    assert phone.ask("RECORD", "rtsp://car/1")[0] == 200
  assert bench.host.count("session_active") == 1
  assert phone.ask("TEARDOWN", "rtsp://car/1")[0] == 200
  assert phone.ask("RECORD", "rtsp://car/1")[0] == 200
  assert bench.host.count("session_active") == 2


def test_screen(bench):
  phone = bench.connected()
  wire, screen = phone.open_screen(-42)
  stream = screen.packet(1, box(b"avcC", AVCC)) + screen.video(b"\x65" * 300_000) + screen.packet(4, b"??") + screen.video(b"\x41b")
  wire.send(stream)
  wait_for(lambda: bench.host.count("video_frame") == 2)
  assert bench.host.values("video_frame") == [START + b"\x65" * 300_000, START + b"\x41b"]
  [config] = bench.host.values("codec_config")
  assert (config.codec, config.annex_b) == (Codec.H264, START + SPS + START + PPS)


def test_forged_video_ends_only_the_stream(bench):
  phone = bench.connected()
  wire, _ = phone.open_screen()
  wire.send(Screen(43).video(b"x"))
  assert wire.ended()
  assert phone.ask("GET", "/info")[0] == 200
  wire, screen = phone.open_screen()
  wire.send(screen.video(b"again"))
  wait_for(lambda: bench.host.values("video_frame") == [START + b"again"])


def test_a_media_port_accepts_one_connection(bench):
  phone = bench.connected()
  [reply] = phone.setup_streams({"type": 110, "streamConnectionID": 1})
  assert set(reply) == {"type", "dataPort"} and reply["type"] == 110
  first = phone.connect(reply["dataPort"])
  screen = Screen(1)
  first.send(screen.video(b"x"))
  wait_for(lambda: bench.host.count("video_frame"))
  with pytest.raises(ConnectionError):
    phone.connect(reply["dataPort"])


def test_new_screen_replaces_the_old_one(bench):
  phone = bench.connected()
  old, _ = phone.open_screen(1)
  new, screen = phone.open_screen(2)
  assert old.ended()
  new.send(screen.video(b"new"))
  wait_for(lambda: bench.host.values("video_frame") == [START + b"new"])


def test_tunnel(bench):
  phone = bench.connected()
  [reply] = phone.setup_streams({"type": 130, "seed": 7, "clientTypeUUID": TUNNEL_UUID.lower(), "streamConnectionID": -3})
  assert reply == {"type": 130, "dataPort": reply["dataPort"], "streamID": 1, "streamConnectionID": -3}
  wire = phone.open_tunnel(2**64 - 1)
  wait_for(lambda: bench.host.count("tunnel_opened") == 1)
  wire.sock.sendall(wire.seal(message(b"a" * 40_000) + message(b"no", b"sync") + message(b"b"), size=1000))
  wait_for(lambda: bench.host.count("tunnel_data") == 2)
  assert bench.host.values("tunnel_data") == [b"a" * 40_000, b"b"]


def test_unwanted_streams_are_left_out(bench):
  phone = bench.connected()
  assert phone.setup_streams(
    {"type": 130, "seed": 1, "clientTypeUUID": "00000000-0000-0000-0000-000000000000"}, {"type": 130}, {"type": 130, "clientTypeUUID": 5},
    {"type": 999}, {"type": 100, "unwanted": True},
  ) == []


@pytest.mark.parametrize("streams", [
  5, [5], [{}], [{"type": "110"}], [{"type": 110, "streamConnectionID": "1"}], [{"type": 110, "streamConnectionID": True}],
  [{"type": 130, "seed": "1", "clientTypeUUID": TUNNEL_UUID}], [{"type": 999}] * 17,
  [{"type": 110, "streamConnectionID": 1}, {"type": 110, "streamConnectionID": 2}],
])
def test_malformed_stream_setup(bench, streams):
  phone = bench.connected()
  assert phone.ask("SETUP", "rtsp://car/1", {"streams": streams})[0] == 400
  assert phone.ask("GET", "/info")[0] == 200


def test_refused_setups_release_their_ports_while_the_session_lives(bench):
  phone = bench.connected()
  before = descriptors()
  tunnel = {"type": 130, "seed": 1, "clientTypeUUID": TUNNEL_UUID}
  for _ in range(20):
    assert phone.ask("SETUP", "/", {"streams": [{**tunnel, "streamConnectionID": "x"}]})[0] == 400
    assert phone.ask("SETUP", "/", {"streams": [tunnel, {"type": 110, "streamConnectionID": "x"}]})[0] == 400
  assert descriptors() == before


def test_stream_id_wider_than_64_bits(bench):
  phone = bench.connected()
  body = raw_plist(b"\xd1\x01\x02", b"\x57streams", b"\xa1\x03", b"\xd2\x04\x05\x06\x07", b"\x54type", b"\x5f\x10\x12streamConnectionID",
                   b"\x10\x6e", b"\x14" + (2**64).to_bytes(16, "big"))
  assert plistlib.loads(body) == {"streams": [{"type": 110, "streamConnectionID": 2**64}]}
  assert phone.ask("SETUP", "rtsp://car/1", body)[0] == 400


@pytest.mark.parametrize("spoiler, status", [
  ({"type": 110, "streamConnectionID": "x"}, 400), ({"type": 100, "explode": True}, 500), ({"type": 102, "bad_reply": True}, 500),
])
def test_failed_setup_changes_nothing(bench, spoiler, status):
  phone = bench.connected()
  wire, screen = phone.open_screen(1)
  good = [{"type": 101}, {"type": 130, "seed": 1, "clientTypeUUID": TUNNEL_UUID}]
  assert phone.ask("SETUP", "rtsp://car/1", {"streams": [*good, spoiler]})[0] == status
  assert ("stop", 101) in bench.audio[0].calls
  wire.send(screen.video(b"alive"))  # the stream from before still runs
  wait_for(lambda: bench.host.count("video_frame") == 1)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_phone_address(bench_factory, address):
  bench = bench_factory(host=address)
  phone = Phone(bench.receiver.port, address)
  bench.phones.append(phone)
  phone.verify()
  phone.setup_session()
  session = bench.receiver.session
  assert session.phone_address == phone.control.sock.getsockname() == bench.audio[0].context.phone
  with pytest.raises(AttributeError):
    session.phone_address = ("192.0.2.1", 1)
  assert session.close(5)
  assert session.phone_address == bench.audio[0].context.phone  # still known once the socket is gone


def test_each_audio_service_knows_its_session(bench):
  bench.connected()
  first = bench.receiver.session
  bench.connected()
  second = bench.receiver.session
  assert first is not second
  assert [audio.session for audio in bench.audio] == [first, second]
  assert bench.audio[0].calls[-1] == ("close",) and bench.audio[1].calls == []


def test_missing_ids_count_as_zero(bench):
  phone = bench.connected()
  screen_reply, tunnel_reply = phone.setup_streams({"type": 110}, {"type": 130, "clientTypeUUID": TUNNEL_UUID})
  phone.connect(screen_reply["dataPort"]).send(Screen(0).video(b"x"))
  tunnel = phone.connect(tunnel_reply["dataPort"])
  tunnel.seal = Sealer(media(0))
  tunnel.send(message(b"y"))
  wait_for(lambda: bench.host.values("video_frame") == [START + b"x"] and bench.host.values("tunnel_data") == [b"y"])


def test_audio_service(bench):
  phone = bench.connected()
  [audio] = bench.audio
  assert audio.context.shared_secret == SHARED
  assert host_identity(audio.context.phone) == ("127.0.0.1", 0)
  assert repr(SHARED) not in repr(audio.context) and "127.0.0.1" not in repr(audio.context)
  assert phone.setup_streams({"type": 100, "audioType": "default"}, {"type": 102}) == [{"type": 100, "dataPort": 5000}, {"type": 102, "dataPort": 5000}]
  assert phone.ask("TEARDOWN", "rtsp://car/1", {"streams": [{"type": 100}]})[0] == 200
  assert audio.calls[-1] == ("stop", 100)
  assert phone.ask("TEARDOWN", "rtsp://car/1", {})[0] == 200
  assert audio.calls[-1] == ("stop", 102)
  phone.close()
  wait_for(lambda: audio.calls[-1] == ("close",))
  assert audio.calls.count(("close",)) == 1


def test_teardown_selects_streams(bench):
  phone = bench.connected()
  screen_wire, _ = phone.open_screen()
  tunnel = phone.open_tunnel()
  assert phone.ask("TEARDOWN", "rtsp://car/1", {"streams": [{"type": 110}, {"type": 5}]})[0] == 200
  assert screen_wire.ended()
  tunnel.send(message(b"still here"))
  wait_for(lambda: bench.host.count("tunnel_data") == 1)
  assert bench.host.count("session_closed") == 0


@pytest.mark.parametrize("body", [
  b"", b"junk", plistlib.dumps([1], fmt=plistlib.FMT_BINARY), {}, {"streams": []}, {"streams": 0}, {"streams": [1, {}, {"type": "x"}]},
])
def test_teardown_without_a_usable_list_spares_the_tunnel(bench, body):
  phone = bench.connected()
  screen_wire, _ = phone.open_screen()
  tunnel = phone.open_tunnel()
  phone.setup_streams({"type": 100}, {"type": 101})
  assert phone.ask("RECORD", "rtsp://car/1")[0] == 200
  assert phone.ask("TEARDOWN", "rtsp://car/1", body)[0] == 200
  assert screen_wire.ended()
  assert sorted(bench.audio[0].calls[-2:]) == [("stop", 100), ("stop", 101)]
  tunnel.send(message(b"still here"))
  wait_for(lambda: bench.host.values("tunnel_data") == [b"still here"])
  phone.open_screen()
  assert phone.ask("TEARDOWN", "rtsp://car/1", {"streams": [{"type": 130}, "x"]})[0] == 200  # it can still be stopped by name
  assert tunnel.ended()


def test_commands_and_calls(bench):
  phone = bench.connected()

  def modes(entity):
    return {"type": "modesChanged", "params": {"appStates": [{"appStateID": 1, "entity": 9}, 3, {"appStateID": 2, "entity": entity}]}}
  odd_params = {"type": "modesChanged", "params": {"appStates": 5}}
  for body in (modes(3), modes(1), modes(0), modes(2), modes(1), modes(7), modes(-1), modes(False), modes("x"), modes(0), odd_params, {"type": "requestUI"}):
    assert phone.ask("POST", "/command", body)[0] == 200
  assert bench.audio[0].calls == [("call", value) for value in (True, False, True, True, False)]
  commands = [entry[2:] for entry in bench.host.of("command")]
  assert len(commands) == 12
  assert commands[1] == ("modesChanged", modes(1)["params"]) and commands[-1] == ("requestUI", {})


def call_states(*entities) -> dict:
  return {"type": "modesChanged", "params": {"appStates": [{"appStateID": 2, "entity": entity} for entity in entities]}}


def test_every_call_report_reaches_the_audio_service(bench):
  phone = bench.connected()
  for entity in (0, 0, 1, 1, 2, 0):  # the first 0 matters: the service may have started a call by itself
    assert phone.ask("POST", "/command", call_states(entity))[0] == 200
  assert bench.audio[0].calls == [("call", value) for value in (False, False, True, True, True, False)]


def test_first_usable_call_entry_counts(bench):
  phone = bench.connected()
  for entities in ((1, 0), (0, 1), ("x", 9, None, 2, 0), (5,)):
    assert phone.ask("POST", "/command", call_states(*entities))[0] == 200
  assert bench.audio[0].calls == [("call", True), ("call", False), ("call", True)]


@pytest.mark.parametrize("entities, expected", [((1,), [("call", True)]), ((1, 0), [])])
def test_call_state_is_kept_for_a_later_audio_service(bench, entities, expected):
  phone = bench.phone()
  phone.verify()
  for entity in entities:
    assert phone.ask("POST", "/command", call_states(entity))[0] == 200
  phone.setup_session()
  assert bench.audio[0].calls == expected


@pytest.mark.parametrize("body", [b"", b"junk", plistlib.dumps([1], fmt=plistlib.FMT_BINARY), {}, {"type": 5}, {"type": "x", "params": [1]}])
def test_bad_commands_are_accepted_and_ignored(bench, body):
  phone = bench.connected()
  assert phone.ask("POST", "/command", body)[::2] == (200, b"")
  assert phone.ask("POST", "/command", {"type": "good"})[0] == 200
  assert bench.host.values("command") == ["good"]


def test_event_channel_commands(bench):
  phone = bench.connected()
  session = bench.receiver.session
  assert session.send_touch((1, 2))
  assert session.press_media_key(MediaKey.NEXT)
  assert session.request_key_frame()
  assert session.send_tunnel(b"iap")
  assert [phone.event_command() for _ in range(5)] == [
    {"type": "hidSendReport", "uuid": hid.TOUCH_ID, "hidReport": struct.pack("<BBHHBBHH", 0, 1, 1, 2, 1, 0, 0, 0)},
    {"type": "hidSendReport", "uuid": hid.MEDIA_KEYS_ID, "hidReport": b"\x04"},
    {"type": "hidSendReport", "uuid": hid.MEDIA_KEYS_ID, "hidReport": b"\x00"},
    {"type": "forceKeyFrame"},
    {"type": "iAPSendMessage", "params": {"data": b"iap"}},
  ]
  with pytest.raises(ValueError):
    session.send_tunnel(bytes(1024 * 1024))
  phone.events.send(request("POST", "/anything", b"x", sequence=77))
  start, headers, _ = phone.events.message()
  assert (start, headers["CSeq"]) == ("RTSP/1.0 200 OK", "77")


def test_sending_needs_an_open_event_channel(bench):
  phone = bench.phone()
  phone.verify()
  phone.setup_session()
  session = wait_for(lambda: bench.receiver.session)
  assert not session.send_touch((1, 1))
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready"))
  assert session.send_touch((1, 1))
  assert session.close(5)
  assert not session.send_touch((1, 1))


def test_a_phone_that_stops_reading_gets_a_bounded_queue(bench):
  phone = bench.connected()
  session, blob = bench.receiver.session, bytes(100_000)
  sent = 0
  while session.send_tunnel(blob):
    sent += 1
    assert sent < 5000
  assert phone.ask("GET", "/info")[0] == 200  # the rest of the session is unaffected
  for _ in range(sent):  # and nothing that was accepted is lost
    assert phone.event_command()["params"]["data"] == blob
  assert wait_for(lambda: session.send_touch())


def test_the_session_survives_losing_its_event_channel(bench):
  phone = bench.connected()
  session, first_port = bench.receiver.session, phone.ports["eventPort"]
  wire, screen = phone.open_screen()
  tunnel = phone.open_tunnel()
  phone.setup_streams({"type": 100})
  assert session.request_key_frame()
  assert phone.event_command()["type"] == "forceKeyFrame"
  phone.events.close()
  wait_for(lambda: not session.send_touch((1, 1)))
  wire.send(screen.video(b"x"))
  tunnel.send(message(b"y"))
  wait_for(lambda: bench.host.count("video_frame") == bench.host.count("tunnel_data") == 1)

  assert phone.setup_session()["eventPort"] != first_port
  assert not session.send_touch((1, 1))
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready") == 2)
  assert session.request_key_frame()
  # Decrypting this proves that the counters started again, in both directions with the reply below.
  assert phone.event_command() == {"type": "forceKeyFrame"}
  phone.events.send(request("POST", "/anything", sequence=5))
  assert phone.events.message()[1]["CSeq"] == "5"
  wire.send(screen.video(b"z"))
  wait_for(lambda: bench.host.count("video_frame") == 2)
  assert ("stop", 100) not in bench.audio[0].calls and bench.host.count("session_closed") == 0


def test_garbage_on_the_event_channel_costs_only_that_channel(bench):
  phone = bench.connected()
  phone.events.sock.sendall(bytes(100))
  assert phone.events.ended()
  assert phone.ask("GET", "/info")[0] == 200
  phone.setup_session()
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready") == 2)


def test_a_new_event_channel_replaces_a_working_one(bench):
  phone = bench.connected()
  session, old = bench.receiver.session, phone.events
  assert phone.setup_session() == phone.setup_session()  # asking twice does not pile up ports
  assert session.request_key_frame()
  assert phone.event_command()["type"] == "forceKeyFrame"  # the old one serves until the phone moves over
  while session.send_tunnel(bytes(100_000)):  # leave a backlog behind
    pass
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready") == 2)
  assert old.ended()
  assert session.request_key_frame()
  assert phone.event_command() == {"type": "forceKeyFrame"}


def test_repeated_setup_right_after_connecting_gives_a_fresh_port(bench):
  """The phone may ask again before the session thread has noticed the connection to the first port."""
  entered, release = threading.Event(), threading.Event()
  bench.host.actions["command"] = lambda _: (entered.set(), release.wait(5))
  phone = bench.phone()
  phone.verify()
  first = phone.setup_session()["eventPort"]
  setup = {"timingPort": phone.timing.getsockname()[1]}
  phone.control.send(request("POST", "/command", {"type": "x"}) + request("SETUP", "/", setup, sequence=2))
  assert entered.wait(5)
  phone.connect(first)
  release.set()
  assert phone.answer()[0] == 200
  phone.ports = plistlib.loads(phone.answer()[2])
  assert phone.ports["eventPort"] != first
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready") == 2)
  assert bench.receiver.session.request_key_frame()
  assert phone.event_command() == {"type": "forceKeyFrame"}


def test_pipelined_requests_with_an_unread_backlog(bench):
  phone = bench.phone()
  phone.control.sock.settimeout(20)
  batch = b"".join(request("GET", "/info", sequence=n) for n in range(2000))
  sender = threading.Thread(target=phone.control.sock.sendall, args=(batch,))
  sender.start()
  time.sleep(0.2)
  assert [phone.answer()[1]["CSeq"] for _ in range(2000)] == [str(n) for n in range(2000)]
  sender.join()


@pytest.mark.parametrize("junk", [b"\0" * 40_000, b"GET / RTSP/1.0\r\nContent-Length: 99999999\r\n\r\n", b"\x16\x03\x01\r\n\r\n"])
def test_junk_ends_the_connection(bench, junk):
  phone = bench.phone()
  phone.control.sock.sendall(junk)
  assert phone.control.ended()
  assert bench.phone().ask("GET", "/info")[0] == 200


def test_timing_over_udp(bench):
  phone = bench.connected()
  packet, address = phone.timing.recvfrom(100)
  asked = struct.unpack(">BBHIQQQ", packet)
  assert asked[:3] == (0x80, 210, 7) and address[1] == phone.ports["timingPort"]
  ahead = asked[6] + (10 << 32)
  phone.timing.sendto(struct.pack(">BBHIQQQ", 0x80, 211, 7, 0, asked[6], ahead, ahead), address)
  offset = wait_for(bench.audio[0].context.clock_offset)
  assert 9 < offset <= 10
  phone.timing.sendto(struct.pack(">BBHIQQQ", 0x80, 210, 7, 0, 0, 0, 1234), address)
  answer = struct.unpack(">BBHIQQQ", phone.timing.recv(100))
  assert answer[:5] == (0x80, 211, 7, 0, 1234) and asked[6] < answer[5] <= answer[6]


@pytest.mark.parametrize("body", [{}, {"timingPort": 0}, {"timingPort": 65536}, {"timingPort": -1}, {"timingPort": True}, {"timingPort": "5000"}])
def test_setup_without_a_usable_timing_port(bench, monkeypatch, body):
  monkeypatch.setattr("openpilot.starpilot.system.carplay.phone_receiver.session.INTERVAL", 0.02)
  asked = threading.Event()
  monkeypatch.setattr("openpilot.starpilot.system.carplay.phone_receiver.timing.TimingPeer.request", lambda _: asked.set() or b"")
  phone = bench.phone()
  phone.verify()
  phone.ports = phone.ask_plist("SETUP", "/", body)
  assert not asked.wait(0.15)
  phone.timing.sendto(struct.pack(">BBHIQQQ", 0x80, 210, 7, 0, 0, 0, 1234), ("127.0.0.1", phone.ports["timingPort"]))
  assert phone.timing.recv(100)[1] == 211  # the phone's own questions are still answered
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready"))
  phone.setup_session()
  assert asked.wait(5)  # a later SETUP can supply the port


def test_dual_stack_listener_with_an_ipv4_phone(bench_factory):
  bench = bench_factory(host="::")
  phone = bench.connected()
  wire, screen = phone.open_screen()
  wire.send(screen.video(b"x"))
  wait_for(lambda: bench.host.count("video_frame") == 1)
  assert phone.timing.recv(100)[1] == 210


def test_ipv6_phone(bench_factory):
  bench = bench_factory(host="::1")
  phone = Phone(bench.receiver.port, "::1")
  bench.phones.append(phone)
  phone.verify()
  phone.setup_session()
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready"))
  assert phone.timing.recv(100)[1] == 210


def test_strangers_cannot_use_a_media_port():
  loop, opened = Loop(), []
  port = PhonePort(loop, ("127.0.0.1", 0), ("192.0.2.1", 1), lambda data: None, lambda: None, lambda: opened.append(1))
  stranger = socket.create_connection(("127.0.0.1", port.number), 5)
  try:
    port.settle()
    assert stranger.recv(1) == b"" and not opened and port.link is None
    socket.create_connection(("127.0.0.1", port.number), 5).close()  # still listening for the phone
  finally:
    stranger.close()
    loop.close()


def test_host_identity():
  assert host_identity(("10.0.0.1", 5)) == host_identity(("::ffff:10.0.0.1", 9, 0, 0))
  assert host_identity(("fe80::1", 1, 0, 4)) == host_identity(("fe80::1%en0", 2, 0, 4)) != host_identity(("fe80::1", 1, 0, 5))
  assert host_identity(("2001:db8::1", 1, 0, 0)) != host_identity(("2001:db8::2", 1, 0, 0))
