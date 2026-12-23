import os
import socket
import threading
import time

import pytest
from openpilot.starpilot.system.carplay.phone_iap2.tests.phone import (
  ACK, ADDRESS, CHALLENGE, HELLO, PASSPHRASE, RST, SUBSCRIPTIONS, SYN, FakeSigner, PhoneApp, SocketPhone, make_config,
  message, packet, param, split_frames, syn_payload,
)

from openpilot.starpilot.system.carplay.phone_iap2 import BluetoothSession, End, Progress, TunnelSession

EVERYTHING = (Progress.LINKED | Progress.IDENTIFIED | Progress.AUTHENTICATED | Progress.WIFI_ANSWERED |
              Progress.START_ANSWERED | Progress.START_DELIVERED)


class Runner(threading.Thread):
  def __init__(self, session, **limits):
    super().__init__(daemon=True)
    self.session, self.limits = session, limits
    self.result = self.error = None
    self.start()

  def run(self):
    try:
      self.result = self.session.run(**self.limits)
    except BaseException as error:
      self.error = error

  def finish(self, within=5.0):
    self.join(within)
    assert not self.is_alive(), "session did not end"
    assert self.error is None, repr(self.error)
    return self.result


def wait_for(condition, within=5.0):
  end = time.monotonic() + within
  while not condition():
    assert time.monotonic() < end, "condition not reached"
    time.sleep(0.002)


@pytest.fixture
def pair():
  ours, theirs = socket.socketpair()
  yield ours, theirs
  ours.close()
  theirs.close()


@pytest.fixture(autouse=True)
def nothing_left_behind():
  threads = threading.active_count()
  files = len(os.listdir("/dev/fd"))
  yield
  wait_for(lambda: threading.active_count() <= threads)
  assert len(os.listdir("/dev/fd")) <= files


class TunnelPhone:
  """Answers inside send(), the most re-entrant host there can be."""

  def __init__(self, refusals=0, on_message=None, **options):
    self.signer = FakeSigner()
    self.app = PhoneApp(self.signer, tunnel=True)
    self.refusals = refusals
    self.offered = []
    self.session = TunnelSession(self.send, make_config(self.signer), on_message, **options)

  def send(self, data):
    self.offered.append(data)
    if self.refusals:
      self.refusals -= 1
      return False
    self.app.feed(data, time.monotonic())
    self.flush()
    return True

  def flush(self):
    for frame in self.app.link.poll(time.monotonic()):
      self.session.receive(frame)


# Bluetooth

def test_bluetooth_handoff_end_to_end(pair, caplog):
  caplog.set_level("DEBUG")
  ours, theirs = pair
  signer, seen = FakeSigner(), []
  app = PhoneApp(signer, size=200)
  phone = SocketPhone(theirs, app)
  phone.start()
  result = Runner(BluetoothSession(ours, make_config(signer), seen.append), timeout=10, linger=0.1).finish()
  phone.join(5)
  assert phone.error is None
  assert result.end is End.FINISHED and result.delivered and result.progress == EVERYTHING
  assert app.ids() == [0xAA01, 0xAA03, 0x1D01, *SUBSCRIPTIONS, 0x5703, 0x5703, 0x4301]
  assert [item.id for item in seen] == [0x4E0D, 0x5001]
  assert not app.link.reset and ours.fileno() == -1
  for secret in (PASSPHRASE, ADDRESS, "Song"):
    assert secret not in caplog.text


def test_bluetooth_handoff_with_a_rejection(pair):
  ours, theirs = pair
  signer = FakeSigner()
  app = PhoneApp(signer, reject=param(6, b"\x52\x00"))
  SocketPhone(theirs, app).start()
  result = Runner(BluetoothSession(ours, make_config(signer)), timeout=10, linger=0).finish()
  assert result.delivered and 0x5200 not in app.ids() and app.ids().count(0x1D01) == 2


def test_repeats_are_answered_after_delivery(pair):
  ours, theirs = pair
  signer = FakeSigner()
  app = PhoneApp(signer)
  SocketPhone(theirs, app).start()
  runner = Runner(BluetoothSession(ours, make_config(signer)), timeout=10)
  wait_for(lambda: Progress.START_DELIVERED in runner.session.progress)
  app.say(0x4300)
  wait_for(lambda: app.ids().count(0x4301) == 2)
  runner.session.close()
  assert runner.finish().end is End.CLOSED


def rest_of(sock):
  sock.settimeout(5)
  received = b""
  while part := sock.recv(65536):
    received += part
  return received


@pytest.mark.parametrize("limits,close,end", [({}, True, End.CLOSED), ({"timeout": 0.2}, False, End.TIMEOUT)])
def test_an_ending_the_host_chose_sends_no_reset(pair, limits, close, end):
  ours, theirs = pair
  runner = Runner(BluetoothSession(ours, make_config()), **limits)
  open_by_hand(theirs)
  wait_for(lambda: Progress.LINKED in runner.session.progress)
  if close:
    runner.session.close()
  assert runner.finish().end is end
  assert all(frame == HELLO or not frame[0] & RST for frame in split_frames(rest_of(theirs)))


def test_silent_phone_times_out(pair):
  started = time.monotonic()
  result = Runner(BluetoothSession(pair[0], make_config()), timeout=0.1).finish()
  assert result.end is End.TIMEOUT and result.progress is Progress.NONE
  assert time.monotonic() - started < 1


def test_end_of_stream(pair):
  runner = Runner(BluetoothSession(pair[0], make_config()))
  pair[1].close()
  assert runner.finish().end is End.PEER_CLOSED


def open_by_hand(theirs, **terms):
  """Raw handshake, for phones that misbehave afterwards."""
  theirs.settimeout(5)
  theirs.sendall(HELLO)
  received = b""
  while b"\xff\x5a" not in received or len(received) - received.index(b"\xff\x5a") < 23:
    received += theirs.recv(4096)
  ours = received[received.index(b"\xff\x5a") + 5]
  theirs.sendall(packet(SYN | ACK, 100, ours, 0, syn_payload(**terms)))
  return ours


def test_last_words_before_a_sudden_close_are_heard(pair):
  ours, theirs = pair
  runner = Runner(BluetoothSession(ours, make_config()))
  seq = open_by_hand(theirs)
  theirs.sendall(packet(ACK, 101, seq, 1, message(0xAA04)))
  theirs.close()
  assert runner.finish().end is End.AUTH_FAILED


def test_malformed_message_ends_the_session(pair):
  ours, theirs = pair
  runner = Runner(BluetoothSession(ours, make_config()))
  seq = open_by_hand(theirs)
  theirs.sendall(packet(ACK, 101, seq, 1, message(0xAA00) + b"garbage"))
  assert runner.finish().end is End.PROTOCOL_ERROR
  assert split_frames(rest_of(theirs))[-1][0] == RST


def stalled(pair, **options):
  """A phone that asks for a big certificate and never reads it."""
  ours, theirs = pair
  signer = FakeSigner(bytes(60_000))
  session = BluetoothSession(ours, make_config(signer), **options)
  runner = Runner(session)
  seq = open_by_hand(theirs, size=65535, window=64)
  theirs.sendall(packet(ACK, 101, seq, 1, message(0xAA00)))
  wait_for(lambda: session._output)
  return runner


def test_close_interrupts_a_blocked_write(pair):
  runner = stalled(pair)
  time.sleep(0.05)
  started = time.monotonic()
  runner.session.close()
  assert runner.finish(1).end is End.CLOSED
  assert time.monotonic() - started < 0.5


def test_a_phone_that_never_reads_is_dropped(pair):
  assert stalled(pair, write_stall=0.1).finish(2).end is End.NO_ANSWER


def test_unusable_socket():
  sock, other = socket.socketpair()
  other.close()
  sock.close()
  assert Runner(BluetoothSession(sock, make_config())).finish().end is End.TRANSPORT_ERROR


def test_input_is_acknowledged_before_slow_host_code_runs(pair):
  ours, theirs = pair
  signer = FakeSigner()
  sign, entered, release = signer.sign, threading.Event(), threading.Event()

  def slow(digest):
    entered.set()
    release.wait(5)
    return sign(digest)

  signer.sign = slow
  app = PhoneApp(signer)
  SocketPhone(theirs, app).start()
  runner = Runner(BluetoothSession(ours, make_config(signer)), timeout=10, linger=0)
  try:
    assert entered.wait(5)
    wait_for(lambda: not app.link.flying, within=1)
  finally:
    release.set()
  assert runner.finish().delivered


def never_idle(session, supply):
  """Input is waiting every time the session looks, without ever overrunning it."""
  wait = session._wait

  def busy(until):
    supply()
    return wait(until)

  session._wait = busy


def test_constant_input_cannot_outlast_a_failed_write(pair):
  runner = stalled(pair, write_stall=0.3)
  never_idle(runner.session, lambda: pair[1].send(packet(ACK, 100, 0)))
  pair[1].send(packet(ACK, 100, 0))  # ends the wait that began before the replacement
  try:
    assert runner.finish(4).end is End.NO_ANSWER
  finally:
    runner.session.close()


# Tunnel

def test_constant_input_cannot_outlast_a_refusing_tunnel():
  session = TunnelSession(lambda _: False, make_config(), refusal_limit=0.1)
  never_idle(session, lambda: session.receive(HELLO))
  runner = Runner(session)
  try:
    assert runner.finish(4).end is End.TRANSPORT_ERROR
  finally:
    session.close()


@pytest.mark.parametrize("refusals", [0, 3])
def test_tunnel_handoff_end_to_end(refusals):
  seen = []
  phone = TunnelPhone(refusals, seen.append)
  result = Runner(phone.session, timeout=10, linger=0.05).finish()
  assert result.end is End.FINISHED and result.progress == EVERYTHING
  assert phone.app.ids() == [0xAA01, 0xAA03, 0x1D01, *SUBSCRIPTIONS, 0x5703, 0x5703, 0x4301]
  assert [item.id for item in seen] == [0x4E0D, 0x5001]
  assert phone.offered[:refusals + 1] == [HELLO] * (refusals + 1)
  assert not phone.app.link.reset


def test_tunnel_input_before_run_is_kept():
  phone = TunnelPhone()
  assert phone.session.receive(HELLO)
  assert Runner(phone.session, timeout=10, linger=0).finish().delivered


def test_delivery_needs_acceptance():
  phone = TunnelPhone()
  accept = phone.send

  def refuse_start(data):
    return False if b"\x40\x40" in data and b"\x43\x01" in data[:20] else accept(data)

  phone.session._send = refuse_start
  result = Runner(phone.session, timeout=0.4).finish()
  assert result.end is End.TIMEOUT and Progress.START_ANSWERED in result.progress and not result.delivered


@pytest.mark.parametrize("send", [lambda _: False, lambda _: 1 / 0])
def test_a_dead_tunnel_ends_the_session(send):
  session = TunnelSession(send, make_config(), refusal_limit=0.1)
  assert Runner(session).finish(3).end is End.TRANSPORT_ERROR


def test_tunnel_backlog_is_bounded():
  session = TunnelSession(lambda _: True, make_config())
  assert session.receive(bytes(200_000))
  assert not session.receive(bytes(200_000))
  assert Runner(session).finish().end is End.LIMIT
  assert not session.receive(b"x")


# Traffic hook

RECEIVED = [0xAA00, 0xAA02, 0xAA05, 0x1D00, 0x1D02, 0x4E0D, 0x5702, 0x4E0E, 0x4300, 0x5001]


@pytest.mark.parametrize("tunnel", [False, True])
def test_traffic_hook_sees_every_message_before_it_is_handled(pair, tunnel):
  events, threads = [], set()

  def on_traffic(*event):
    events.append(event)
    threads.add(threading.current_thread())

  def on_message(item):
    events.append(item.id)

  if tunnel:
    phone = TunnelPhone(on_message=on_message, on_traffic=on_traffic)
    signer, app, session = phone.signer, phone.app, phone.session
  else:
    signer = FakeSigner()
    app = PhoneApp(signer, size=200)
    SocketPhone(pair[1], app).start()
    session = BluetoothSession(pair[0], make_config(signer), on_message, on_traffic=on_traffic)
  sign = signer.sign
  signer.sign = lambda digest: events.append("sign") or sign(digest)
  runner = Runner(session, timeout=10, linger=0.1)
  assert runner.finish().delivered

  assert threads == {runner}
  assert events[:5] == [("rx", 0xAA00, 0), ("tx", 0xAA01, 994), ("rx", 0xAA02, 36), "sign", ("tx", 0xAA03, events[4][2])]
  traffic = [event for event in events if isinstance(event, tuple)]
  assert [ident for direction, ident, _ in traffic if direction == "rx"] == RECEIVED
  assert [ident for direction, ident, _ in traffic if direction == "tx"] == app.ids()
  assert all([type(part) for part in event] == [str, int, int] for event in traffic)
  assert events[events.index(0x4E0D) - 1] == ("rx", 0x4E0D, 5)


def test_a_failing_traffic_hook_changes_nothing(caplog):
  caplog.set_level("DEBUG")

  def explode(*_):
    raise RuntimeError(PASSPHRASE)

  phone = TunnelPhone(on_traffic=explode)
  assert Runner(phone.session, timeout=10, linger=0).finish().delivered
  assert "RuntimeError" in caplog.text and PASSPHRASE not in caplog.text


def test_closing_from_the_traffic_hook():
  phone = TunnelPhone(on_traffic=lambda *_: phone.session.close())
  assert Runner(phone.session, timeout=10).finish().end is End.CLOSED
  assert phone.app.ids() == []


# Closing

def bluetooth_session(on_message=None):
  ours, theirs = socket.socketpair()
  return BluetoothSession(ours, make_config(), on_message), theirs.close


def tunnel_session(on_message=None):
  return TunnelSession(lambda _: True, make_config(), on_message), lambda: None


BOTH = pytest.mark.parametrize("make", [bluetooth_session, tunnel_session])


@BOTH
def test_close_before_run(make):
  session, cleanup = make()
  session.close()
  session.close()
  assert session.run().end is End.CLOSED
  cleanup()


@BOTH
def test_a_session_runs_once(make):
  session, cleanup = make()
  assert Runner(session, timeout=0.01).finish().end in (End.TIMEOUT, End.PEER_CLOSED)
  with pytest.raises(RuntimeError):
    session.run()
  session.close()
  cleanup()


@BOTH
def test_close_races(make):
  for round_ in range(60):
    session, cleanup = make()
    gate = threading.Barrier(5)

    def closer(session=session, gate=gate, delay=round_ % 6 / 5000):
      gate.wait()
      time.sleep(delay)
      session.close()

    closers = [threading.Thread(target=closer) for _ in range(4)]
    for thread in closers:
      thread.start()
    gate.wait()
    result = Runner(session).finish(2)
    assert result.end in (End.CLOSED, End.PEER_CLOSED)
    for thread in closers:
      thread.join(2)
      assert not thread.is_alive()
    cleanup()


def test_close_from_the_message_callback():
  phone = TunnelPhone(on_message=lambda _: phone.session.close())
  assert Runner(phone.session, timeout=10).finish().end is End.CLOSED
  count = len(phone.offered)
  time.sleep(0.05)
  assert len(phone.offered) == count


def test_close_from_inside_send():
  calls = []

  def send(data):
    calls.append(data)
    session.close()
    return True

  session = TunnelSession(send, make_config())
  assert Runner(session).finish().end is End.CLOSED
  assert len(calls) == 1


def test_challenge_is_signed_as_given():
  signer = FakeSigner()
  given = []
  original = signer.sign
  signer.sign = lambda digest: given.append(digest) or original(digest)
  phone = TunnelPhone()
  phone.signer.sign = signer.sign
  phone.signer.key = signer.key
  assert Runner(phone.session, timeout=10, linger=0).finish().delivered
  assert given == [CHALLENGE]
