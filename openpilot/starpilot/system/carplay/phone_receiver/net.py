"""A small socket loop. One thread owns each loop and every socket in it."""

import heapq
import ipaddress
import itertools
import selectors
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from .errors import ProtocolError
from .records import RecordReader, RecordWriter

READ_SIZE = 128 * 1024
BACKLOG = 4
HIGH_WATER = 256 * 1024  # stop reading from a peer that leaves this much of our output unread

SocketAddress = tuple[Any, ...]
Handler = Callable[[bool, bool], None]


class Loop:
  """Runs handlers until stopped. Only stop, wake and stopping may be used from other threads."""

  def __init__(self, on_wake: Callable[[], None] = lambda: None) -> None:
    self._on_wake = on_wake
    self._handlers: dict[socket.socket, Handler] = {}
    self._timers: list[tuple[float, int, float | None, Callable[[], None]]] = []
    self._timer_ids = itertools.count()
    self._stop = threading.Event()
    self._wake_lock = threading.Lock()
    self._selector = selectors.DefaultSelector()
    try:
      self._wake_reader, self._wake_writer = socket.socketpair()
    except OSError:
      self._selector.close()
      raise
    self._wake_writer.setblocking(False)
    self.watch(self._wake_reader, self._woken)

  @property
  def stopping(self) -> bool:
    return self._stop.is_set()

  def stop(self) -> None:
    self._stop.set()
    self.wake()

  def wake(self) -> None:
    with self._wake_lock:  # never write to a descriptor that close() has already given back
      if self._wake_writer.fileno() >= 0:
        try:
          self._wake_writer.send(b"\0")
        except BlockingIOError:
          pass  # already due to wake

  def watch(self, sock: socket.socket, handler: Handler) -> None:
    """Take ownership of sock and call handler(readable, writable) when it is ready."""
    sock.setblocking(False)
    self._handlers[sock] = handler
    self._selector.register(sock, selectors.EVENT_READ, handler)

  def interest(self, sock: socket.socket, *, read: bool, write: bool) -> None:
    events = (selectors.EVENT_READ if read else 0) | (selectors.EVENT_WRITE if write else 0)
    if events != self._selector.get_key(sock).events:
      self._selector.modify(sock, events, self._handlers[sock])

  def discard(self, sock: socket.socket) -> None:
    if self._handlers.pop(sock, None) is not None:
      self._selector.unregister(sock)
      sock.close()

  def call_later(self, delay: float, action: Callable[[], None], *, repeat: bool = False) -> None:
    heapq.heappush(self._timers, (time.monotonic() + delay, next(self._timer_ids), delay if repeat else None, action))

  def run(self) -> None:
    sock: Any
    while not self.stopping:
      timeout = max(0.0, self._timers[0][0] - time.monotonic()) if self._timers else None
      ready = self._selector.select(timeout)
      # Datagrams carry clock readings, so they should wait for as little other work as possible.
      for sock, handler, events in sorted(((key.fileobj, key.data, events) for key, events in ready), key=_is_stream):
        if self.stopping:
          return
        # An earlier handler may have closed this socket, or even reused its descriptor.
        if self._handlers.get(sock) is handler:
          handler(bool(events & selectors.EVENT_READ), bool(events & selectors.EVENT_WRITE))
      self._run_timers()

  def _run_timers(self) -> None:
    now = time.monotonic()
    while self._timers and self._timers[0][0] <= now and not self.stopping:
      _, _, repeat, action = heapq.heappop(self._timers)
      if repeat is not None:
        self.call_later(repeat, action, repeat=True)
      action()

  def _woken(self, _readable: bool, _writable: bool) -> None:
    self._wake_reader.recv(4096)
    self._on_wake()

  def close(self) -> None:
    """Close every socket still owned. Call on the loop's thread, or when it never ran."""
    self._stop.set()
    with self._wake_lock:
      self._wake_writer.close()
    for sock in list(self._handlers):
      self.discard(sock)
    self._selector.close()


def _is_stream(event: tuple[Any, Handler, int]) -> bool:
  return event[0].type != socket.SOCK_DGRAM


class Link:
  """A TCP connection with a send buffer and optional encryption; on_data also runs with no bytes when congestion ends."""

  def __init__(self, loop: Loop, sock: socket.socket, on_data: Callable[[bytes], None], on_lost: Callable[[], None]) -> None:
    self._loop = loop
    self._sock = sock
    self._on_data = on_data
    self._on_lost = on_lost
    self._reader: RecordReader | None = None
    self._writer: RecordWriter | None = None
    self._outgoing = bytearray()
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    loop.watch(sock, self._ready)

  @property
  def congested(self) -> bool:
    return len(self._outgoing) > HIGH_WATER

  def encrypt(self, reader: RecordReader | None, writer: RecordWriter | None) -> None:
    """Use records from here on. Anything already queued for sending stays as it is."""
    self._reader, self._writer = reader, writer

  def send(self, data: bytes) -> None:
    self._outgoing += self._writer.seal(data) if self._writer else data
    try:
      self._flush()
    except OSError:
      pass  # the loop reports the failure through _ready, never in the middle of a caller's work

  def close(self) -> None:
    self._loop.discard(self._sock)

  def _flush(self) -> None:
    try:
      while self._outgoing:
        # Slicing keeps a large backlog from being copied for every partial send.
        del self._outgoing[:self._sock.send(self._outgoing[:READ_SIZE])]
    except BlockingIOError:
      pass
    finally:
      if self._sock.fileno() >= 0:
        self._loop.interest(self._sock, read=not self.congested, write=bool(self._outgoing))

  def _ready(self, readable: bool, writable: bool) -> None:
    try:
      data = b""
      if writable:
        self._flush()
      if readable:
        try:
          data = self._sock.recv(READ_SIZE)
        except BlockingIOError:
          return
        if not data:
          raise ConnectionResetError
        if self._reader:
          data = self._reader.feed(data)
      self._on_data(data)
    except (OSError, ProtocolError):
      self.close()
      self._on_lost()


class PhonePort:
  """A listening port that admits one connection, from the session's phone only, because its ciphers serve just one."""

  def __init__(self, loop: Loop, local: SocketAddress, phone: SocketAddress, on_data: Callable[[bytes], None],
               on_lost: Callable[[], None], on_open: Callable[[], None] = lambda: None,
               reader: RecordReader | None = None, writer: RecordWriter | None = None) -> None:
    self._loop = loop
    self._phone = host_identity(phone)
    self._on_data = on_data
    self._on_lost = on_lost
    self._on_open = on_open
    self._ciphers = (reader, writer)
    self.link: Link | None = None
    self._listener = bound_socket(local, socket.SOCK_STREAM)
    try:
      self._listener.listen(BACKLOG)
      loop.watch(self._listener, lambda _readable, _writable: self._accept())
    except OSError:
      self._listener.close()
      raise
    self.number: int = self._listener.getsockname()[1]

  def close(self) -> None:
    self._loop.discard(self._listener)
    if self.link:
      self.link.close()

  def settle(self) -> None:
    """Admit the phone now if it has connected but the loop has not got to it yet."""
    for _ in range(BACKLOG + 1):
      if self.link is None:
        self._accept()

  def _accept(self) -> None:
    try:
      sock, address = self._listener.accept()
    except OSError:
      return
    if host_identity(address) != self._phone:
      sock.close()
      return
    try:
      self.link = Link(self._loop, sock, self._on_data, self._on_lost)
    except OSError:  # already reset; keep listening for a working connection
      sock.close()
      return
    self._loop.discard(self._listener)
    self.link.encrypt(*self._ciphers)
    self._on_open()


def bound_socket(local: SocketAddress, kind: socket.SocketKind) -> socket.socket:
  """A socket on a free port of the same address and family as an existing one."""
  return _bind(socket.AF_INET6 if len(local) == 4 else socket.AF_INET, kind, (local[0], 0, *local[2:]))


def listening_socket(host: str, port: int) -> socket.socket:
  sock = _bind(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM, (host, port), reuse=True)
  try:
    sock.listen(8)
  except OSError:
    sock.close()
    raise
  return sock


def _bind(family: socket.AddressFamily, kind: socket.SocketKind, address: SocketAddress, reuse: bool = False) -> socket.socket:
  sock = socket.socket(family, kind)
  try:
    if reuse:
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
      sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.bind(address)
  except OSError:
    sock.close()
    raise
  return sock


def host_identity(address: SocketAddress) -> tuple[str, int]:
  """Comparable form of a peer's IP address: IPv4-mapped forms unwrapped, link-local ones with their scope."""
  ip = ipaddress.ip_address(address[0].partition("%")[0])
  if isinstance(ip, ipaddress.IPv6Address):
    if ip.ipv4_mapped:
      return str(ip.ipv4_mapped), 0
    if ip.is_link_local:
      return str(ip), address[3]
  return str(ip), 0


def enable_keepalive(sock: socket.socket) -> None:
  """Notice after about 35 seconds that a phone has vanished: the hotspot can pause for 30 while the comma joins a Wi-Fi network."""
  sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
  idle = getattr(socket, "TCP_KEEPIDLE", getattr(socket, "TCP_KEEPALIVE", None))
  for option, value in ((idle, 10), (getattr(socket, "TCP_KEEPINTVL", None), 5), (getattr(socket, "TCP_KEEPCNT", None), 5)):
    if option is not None:
      sock.setsockopt(socket.IPPROTO_TCP, option, value)
