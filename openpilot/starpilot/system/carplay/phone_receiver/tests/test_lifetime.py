import logging
import random
import socket
import threading
import time

import pytest

from openpilot.starpilot.system.carplay.phone_receiver.tests.fake_phone import SHARED, TUNNEL_UUID, FakePairing, request, wait_for
from openpilot.starpilot.system.carplay.phone_receiver import Display, Host, Receiver, ReceiverConfig
from openpilot.starpilot.system.carplay.phone_receiver.tests.test_crypto_media import message


def test_close_is_prompt_idempotent_and_reported_once(bench):
  phone = bench.connected()
  phone.open_screen()
  phone.open_tunnel()
  session, started = bench.receiver.session, time.monotonic()
  assert session.close() and session.close()
  assert time.monotonic() - started < 1
  assert bench.host.of("session_closed") == [("session_closed", session)]
  assert bench.receiver.session is None
  assert phone.control.ended()


def test_unverified_connections_are_not_reported(bench):
  phone = bench.phone()
  phone.ask("GET", "/info")
  phone.close()
  assert bench.receiver.close(5)
  assert not bench.host.log


@pytest.mark.parametrize("target", ["session", "receiver"])
@pytest.mark.parametrize("event", ["session_active", "events_ready", "video_frame", "tunnel_opened", "tunnel_data", "command", "session_closed"])
def test_close_from_inside_any_callback(bench, event, target):
  bench.host.actions[event] = lambda session: (session if target == "session" else bench.receiver).close()
  phone = bench.phone()
  phone.verify()
  phone.setup_session()
  started = time.monotonic()
  try:
    phone.open_events()
    wire, screen = phone.open_screen()
    tunnel = phone.open_tunnel()
    wire.send(screen.video(b"1") + screen.video(b"2"))
    tunnel.send(message(b"1") + message(b"2"))
    phone.ask("RECORD", "/")
    phone.ask("POST", "/command", {"type": "x"})
    phone.close()
  except (OSError, EOFError):
    pass
  wait_for(lambda: bench.host.count("session_closed") == 1)
  assert bench.host.log[-1][0] == "session_closed"
  if event != "session_closed":
    assert bench.host.count(event) == 1
  assert time.monotonic() - started < 2


def test_close_while_a_callback_is_blocked(bench):
  entered, release = threading.Event(), threading.Event()
  bench.host.actions["video_frame"] = lambda _: (entered.set(), release.wait(5))
  phone = bench.connected()
  wire, screen = phone.open_screen()
  wire.send(screen.video(b"1") + screen.video(b"2"))
  assert entered.wait(5)
  session, started = bench.receiver.session, time.monotonic()
  assert not session.close(0.1)
  assert time.monotonic() - started < 1
  release.set()
  assert session.close(5)
  assert [entry[0] for entry in bench.host.log] == ["events_ready", "video_frame", "session_closed"]


def test_newest_session_wins(bench):
  old = bench.connected()
  first = bench.receiver.session
  probe = bench.phone()
  probe.ask("GET", "/info")
  assert bench.receiver.session is first  # connecting is not enough to take over
  bench.connected()
  assert old.control.ended()
  assert bench.receiver.session is not first
  assert bench.host.of("session_closed") == [("session_closed", first)]
  order = [(entry[0], entry[1] is first) for entry in bench.host.log]
  assert order.index(("session_closed", True)) < order.index(("events_ready", False))


def test_a_stuck_old_session_does_not_block_its_replacement(bench):
  entered, release = threading.Event(), threading.Event()

  def block(session):
    if not entered.is_set():
      entered.set()
      release.wait(10)
  bench.host.actions["command"] = block
  old = bench.connected()
  old.control.send(request("POST", "/command", {"type": "x"}))
  assert entered.wait(5)
  new = bench.connected()
  assert new.ask("GET", "/info")[0] == 200
  release.set()
  wait_for(lambda: bench.host.count("session_closed") == 1)
  assert new.ask("GET", "/info")[0] == 200


def test_connection_cap_makes_room_for_newcomers(bench):
  live = bench.connected()
  idle = [bench.phone() for _ in range(3)]
  for phone in idle:
    phone.ask("GET", "/info")
  assert bench.phone().ask("GET", "/info")[0] == 200
  assert idle[0].control.ended()
  assert idle[1].ask("GET", "/info")[0] == live.ask("GET", "/info")[0] == 200


def test_unverified_connections_expire(bench_factory):
  bench = bench_factory(handshake_timeout=0.15)
  slow, quick = bench.phone(), bench.phone()
  quick.verify()
  assert slow.control.ended()
  time.sleep(0.2)
  assert quick.ask("GET", "/info")[0] == 200


def test_close_racing_setup(bench_factory):
  """The leak check in conftest covers sockets and threads left behind by any interleaving."""
  chance = random.Random(1)
  for turn in range(60):
    bench = bench_factory()
    phone = bench.phone()
    phone.verify()
    phone.setup_session()
    session = wait_for(lambda bench=bench: bench.receiver.session)
    target = session if turn % 2 else bench.receiver
    closers = [threading.Timer(chance.random() * 0.004, target.close) for _ in range(2)]
    for closer in closers:
      closer.start()
    try:
      for n in range(50):
        phone.setup_streams({"type": 110, "streamConnectionID": n}, {"type": 130, "seed": n, "clientTypeUUID": TUNNEL_UUID}, {"type": 100})
    except (OSError, EOFError):
      pass
    for closer in closers:
      closer.join()
    assert session.close(5)
    assert bench.host.count("session_closed") == 1
    assert bench.audio[0].calls.count(("close",)) == 1 and bench.audio[0].calls[-1] == ("close",)
    bench.close()


def test_close_racing_event_channel_replacement(bench_factory):
  chance = random.Random(2)
  for _ in range(30):
    bench = bench_factory()
    phone = bench.connected()
    session = bench.receiver.session
    closer = threading.Timer(chance.random() * 0.01, session.close)
    closer.start()
    try:
      for _ in range(50):
        phone.setup_session()
        phone.open_events()
        session.send_touch((1, 1))
    except (OSError, EOFError):
      pass
    closer.join()
    assert session.close(5)
    assert not session.send_touch((1, 1))
    assert bench.host.count("session_closed") == 1 and bench.host.log[-1][0] == "session_closed"
    bench.close()


def test_receiver_close_racing_connections(bench_factory):
  for _ in range(20):
    bench = bench_factory()
    stop = threading.Event()

    def hammer(bench=bench, stop=stop):
      while not stop.is_set():
        try:
          bench.phone().verify()
        except (OSError, EOFError):
          pass
    threads = [threading.Thread(target=hammer) for _ in range(3)]
    for thread in threads:
      thread.start()
    time.sleep(0.01)
    assert bench.receiver.close(5)
    seen = len(bench.host.log)
    stop.set()
    for thread in threads:
      thread.join()
    assert len(bench.host.log) == seen
    bench.close()


def test_receiver_closed_by_its_pairing_factory():
  config, outcome = ReceiverConfig("Car", "id", Display(100, 100, 10, 10), host="127.0.0.1", port=0), []

  def pairing():
    outcome.append(receiver.close())
    return FakePairing()
  receiver = Receiver(config, pairing, Host())
  receiver.start()
  phone = socket.create_connection(("127.0.0.1", receiver.port), 5)
  try:
    assert phone.recv(1) == b""
  except ConnectionError:
    pass
  phone.close()
  assert outcome == [False]  # still running at that point, as it was the one asking
  assert receiver.close(5)


def test_receiver_lifecycle():
  config = ReceiverConfig("Car", "id", Display(100, 100, 10, 10), host="127.0.0.1", port=0)
  unused = Receiver(config, FakePairing, Host())
  assert unused.close()
  with pytest.raises(RuntimeError):
    unused.start()
  with Receiver(config, FakePairing, Host()) as receiver:
    with pytest.raises(OSError):
      Receiver(ReceiverConfig("Car", "id", config.display, host="127.0.0.1", port=receiver.port), FakePairing, Host()).start()
  with pytest.raises(ValueError):
    ReceiverConfig("Car", "id", config.display, max_connections=1)


def test_failures_and_secrets_stay_out_of_the_log(bench, caplog):
  caplog.set_level(logging.DEBUG)

  def fail(_):
    raise RuntimeError("secret detail")
  bench.host.actions = {"events_ready": fail, "command": fail, "session_closed": fail}
  phone = bench.phone()
  assert phone.ask("POST", "/pair-setup", b"explode")[0] == 500
  phone.verify()
  phone.setup_session()
  phone.open_events()
  wait_for(lambda: bench.host.count("events_ready"))
  assert phone.ask("POST", "/command", {"type": "x"})[0] == 200
  assert phone.ask("SETUP", "/", {"streams": [{"type": 100, "explode": True}]})[0] == 500
  phone.control.sock.sendall(b"\0" * 64)
  assert phone.control.ended()
  wait_for(lambda: bench.host.count("session_closed") == 1 and "callback failed" in caplog.text)
  assert bench.receiver.close(5)
  assert "RuntimeError" in caplog.text
  for secret in ("secret detail", "127.0.0.1", SHARED.hex(), repr(SHARED)):
    assert secret not in caplog.text
