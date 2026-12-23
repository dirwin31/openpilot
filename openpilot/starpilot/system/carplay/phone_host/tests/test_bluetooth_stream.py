"""Real loopback TCP sockets stand in for Bluetooth, so connecting, waiting and closing are genuine."""

import contextlib
import errno
import socket
import threading
import time
import uuid

import pytest

from openpilot.starpilot.system.carplay.phone_host.tests.fakes import SECRET, eventually
from openpilot.starpilot.system.carplay.phone_host import open_iap2_stream
from openpilot.starpilot.system.carplay.phone_host.bluetooth_stream import bluetooth_socket

ADDRESS = "AA:BB:CC:00:11:22"


class Sdp:
  """Toy format: length of the continuation, the continuation, the attributes."""

  def __init__(self):
    self.requests = []

  def build_request(self, continuation, service):
    self.requests.append((continuation, service))
    return b"?" + continuation

  def parse_response(self, pdu):
    if pdu[:1] == b"!":
      raise RuntimeError(SECRET)
    return pdu[1 + pdu[0]:], pdu[1:1 + pdu[0]]

  def rfcomm_channel(self, attributes):
    return int(attributes.split(b"=")[1]) if b"=" in attributes else None


def reply(attributes, continuation=b""):
  return bytes([len(continuation)]) + continuation + attributes


class Phone:
  """Answers SDP requests with prepared replies, and accepts RFCOMM."""

  def __init__(self):
    self.replies = [reply(b"channel=7")]
    self.delay = 0.0
    self.sockets, self.targets = [], []
    self.connect_result = {}  # protocol -> errno to return at once
    self.stall = None  # protocol whose connection never completes
    self.accepted = threading.Event()
    self.servers = {name: socket.create_server(("127.0.0.1", 0)) for name in ("L2CAP", "RFCOMM")}
    self.peers = []
    self.requests = []
    for name, serve in (("L2CAP", self._answer), ("RFCOMM", lambda peer: None)):
      threading.Thread(target=self._accept, args=(name, serve), daemon=True).start()

  def _accept(self, name, serve):
    try:
      while True:
        peer = self.servers[name].accept()[0]
        self.peers.append(peer)
        serve(peer)
        if name == "RFCOMM":
          self.accepted.set()
    except OSError:
      pass

  def _answer(self, peer):
    try:
      for answer in self.replies:
        if not (request := peer.recv(1000)):
          return
        self.requests.append(request)
        time.sleep(self.delay)
        if answer is None:
          return peer.close()
        peer.sendall(answer)
    except OSError:
      pass

  def new_socket(self, kind, protocol):
    assert kind == (socket.SOCK_SEQPACKET if protocol == "L2CAP" else socket.SOCK_STREAM)
    phone = self

    class Radio(socket.socket):
      def connect_ex(self, target):
        assert self.getblocking() is False
        phone.targets.append((protocol, target))
        if protocol in phone.connect_result:
          return phone.connect_result[protocol]
        if phone.stall == protocol:
          return errno.EINPROGRESS
        return super().connect_ex(phone.servers[protocol].getsockname())

    if self.stall == protocol:
      # A full buffer never becomes writable, just like a connection that is not made.
      ours, theirs = socket.socketpair()
      self.peers.append(theirs)
      sock = Radio(ours.family, ours.type, 0, fileno=ours.detach())
      sock.setblocking(False)
      with pytest.raises(BlockingIOError):
        while True:
          sock.send(bytes(65536))
    else:
      sock = Radio(socket.AF_INET, socket.SOCK_STREAM)
    self.sockets.append(sock)
    return sock

  def all_closed(self):
    return all(sock.fileno() == -1 for sock in self.sockets)

  def close(self):
    for sock in [*self.servers.values(), *self.peers, *self.sockets]:
      sock.close()


@pytest.fixture
def phone():
  p = Phone()
  yield p
  p.close()


@pytest.fixture
def sdp():
  return Sdp()


def connect(phone, sdp, timeout=5.0, cancelled=None):
  return open_iap2_stream(ADDRESS, timeout, cancelled or threading.Event(), sdp, phone.new_socket)


def test_opens_a_blocking_stream(phone, sdp):
  stream = connect(phone, sdp)
  assert phone.targets == [("L2CAP", (ADDRESS, 1)), ("RFCOMM", (ADDRESS, 7))]
  assert sdp.requests == [(b"", uuid.UUID("00000000-deca-fade-deca-deafdecacafe"))]
  assert stream.gettimeout() is None and stream.getblocking()
  assert phone.sockets[0].fileno() == -1
  assert phone.accepted.wait(5)
  phone.peers[-1].sendall(b"hello")
  assert stream.recv(5) == b"hello"
  stream.close()


def test_collects_a_long_answer(phone, sdp):
  phone.replies = [reply(b"chan", b"one"), reply(b"nel=", b"two"), reply(b"12")]
  connect(phone, sdp).close()
  assert [continuation for continuation, _ in sdp.requests] == [b"", b"one", b"two"]
  assert phone.requests == [b"?", b"?one", b"?two"]
  assert phone.targets[-1] == ("RFCOMM", (ADDRESS, 12))


def test_a_phone_without_the_service(phone, sdp):
  phone.replies = [reply(b"nothing")]
  with pytest.raises(OSError, match="does not offer CarPlay over Bluetooth"):
    connect(phone, sdp)
  assert phone.all_closed() and len(phone.sockets) == 1


@pytest.mark.parametrize("replies", [
  [b"!"], [None], [reply(b"channel=0")], [reply(b"channel=31")], [reply(b"channel=junk")], [reply(b"a", b"x"), None],
  [reply(b"a", b"x")] * 100, [reply(b"a" * 30000, b"x")] * 5,
])
def test_bad_answers_are_os_errors(phone, sdp, replies):
  phone.replies = replies
  with pytest.raises(OSError) as caught:
    connect(phone, sdp)
  assert SECRET not in str(caught.value) and ADDRESS not in str(caught.value) and "junk" not in str(caught.value)
  assert caught.value.__suppress_context__ or caught.value.__context__ is None
  assert "RFCOMM" not in dict(phone.targets)
  assert len(sdp.requests) <= 32
  assert phone.all_closed()


def test_a_helper_that_cannot_build_a_request(phone, sdp):
  sdp.build_request = lambda *_: 1 / 0
  with pytest.raises(OSError):
    connect(phone, sdp)
  assert phone.all_closed()


@pytest.mark.parametrize("protocol", ["L2CAP", "RFCOMM"])
def test_refused_connections(phone, sdp, protocol):
  phone.connect_result[protocol] = errno.EHOSTDOWN  # known at once
  with pytest.raises(OSError) as caught:
    connect(phone, sdp)
  assert caught.value.errno == errno.EHOSTDOWN and phone.all_closed()
  phone.connect_result.clear()
  # Known only while waiting: nobody listens there any more.
  address = phone.servers[protocol].getsockname()
  with contextlib.suppress(OSError):  # Linux keeps accepting while a thread waits in accept(); macOS refuses the call
    phone.servers[protocol].shutdown(socket.SHUT_RDWR)
  phone.servers[protocol].close()
  phone.servers[protocol] = type("Gone", (), {"getsockname": lambda self: address, "close": lambda self: None})()
  phone.replies = [reply(b"channel=7")]
  if protocol == "RFCOMM":
    phone.targets.clear()
  with pytest.raises(OSError):
    connect(phone, sdp)
  assert phone.all_closed()


def test_a_socket_that_cannot_be_made(phone, sdp):
  def new_socket(kind, protocol):
    if protocol == "RFCOMM":
      raise OSError(errno.EMFILE, "too many")
    return phone.new_socket(kind, protocol)
  with pytest.raises(OSError):
    open_iap2_stream(ADDRESS, 5, threading.Event(), sdp, new_socket)
  assert phone.sockets and phone.all_closed()


@pytest.mark.parametrize("stage", ["L2CAP", "answer", "RFCOMM"])
@pytest.mark.parametrize("end", ["time", "cancel"])
def test_time_limit_and_cancelling_at_every_stage(phone, sdp, stage, end):
  if stage == "answer":
    phone.replies = [b"late"]
    phone.delay = 3.0
  else:
    phone.stall = stage
  cancelled, started = threading.Event(), time.monotonic()
  if end == "time":
    with pytest.raises(TimeoutError):
      connect(phone, sdp, 0.2)
    assert 0.2 <= time.monotonic() - started < 1.5
  else:
    asked = []

    def cancel():
      reached = {"L2CAP": lambda: phone.targets, "answer": lambda: phone.requests, "RFCOMM": lambda: len(phone.targets) == 2}
      eventually(reached[stage])
      asked.append(time.monotonic())
      cancelled.set()
    helper = threading.Thread(target=cancel)
    helper.start()
    with pytest.raises(ConnectionAbortedError):
      connect(phone, sdp, 30, cancelled)
    helper.join(5)
    assert time.monotonic() - asked[0] < 1
  assert phone.all_closed()


def test_the_time_limit_covers_all_steps_together(phone, sdp):
  phone.replies = [reply(b"a", b"x")] * 32
  phone.delay = 0.05  # each step alone is well within the limit
  started = time.monotonic()
  with pytest.raises(TimeoutError):
    connect(phone, sdp, 0.3)
  assert time.monotonic() - started < 1.2
  assert len(sdp.requests) > 1 and phone.all_closed()


def test_cancelled_or_out_of_time_before_starting(phone, sdp):
  cancelled = threading.Event()
  cancelled.set()
  with pytest.raises(ConnectionAbortedError):
    connect(phone, sdp, cancelled=cancelled)
  for timeout in (0, -1):
    with pytest.raises(TimeoutError):
      connect(phone, sdp, timeout)
  assert not phone.sockets


@pytest.mark.parametrize("address", ["", "AA:BB", ADDRESS + "\n", "localhost", ADDRESS.replace(":", "-")])
def test_bad_addresses(phone, sdp, address):
  with pytest.raises(OSError, match="not valid"):
    open_iap2_stream(address, 5, threading.Event(), sdp, phone.new_socket)
  assert not phone.sockets


def test_a_system_without_bluetooth_sockets(monkeypatch):
  monkeypatch.delattr(socket, "AF_BLUETOOTH", raising=False)
  with pytest.raises(OSError, match="no Bluetooth sockets"):
    bluetooth_socket(socket.SOCK_STREAM, "RFCOMM")
