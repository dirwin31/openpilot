"""Runs a conversation over a Bluetooth socket or a message tunnel."""
import logging
import selectors
import socket
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable

from .config import HandoffConfig
from .conversation import Conversation, OnMessage, OnTraffic
from .link import BLUETOOTH, TUNNEL, LinkProfile
from .outcome import End, Progress, Result

log = logging.getLogger("phone_iap2")

READ_SIZE = 4096
MAX_TUNNEL_BACKLOG = 256 * 1024
WRITE_STALL = 10.0
REFUSAL_LIMIT = 30.0
DRAIN_TIME = 1.0
FIRST_RETRY = 0.05
LAST_RETRY = 1.0


# The host is done, usually because the phone is moving to Wi-Fi, so these close the transport without a reset.
_HOST_ENDINGS = frozenset({End.CLOSED, End.FINISHED, End.TIMEOUT})


class _Ended(Exception):
  def __init__(self, end: End) -> None:
    super().__init__(end.name)
    self.end = end


class _Session(ABC):
  """The host calls run() on its own thread and the rest from any; on_traffic gets ("rx" or "tx", message ID, body size) only."""

  def __init__(self, config: HandoffConfig, profile: LinkProfile, on_message: OnMessage | None,
               on_traffic: OnTraffic | None) -> None:
    self._conversation = Conversation(config, profile, on_message, on_traffic)
    self._lock = threading.Lock()
    self._started = False
    self._closing = False
    self._broken: End | None = None  # writing failed; briefly read what the phone sent before that
    self._drain_until = 0.0

  @property
  def progress(self) -> Progress:
    return self._conversation.progress

  def run(self, timeout: float | None = None, linger: float | None = None) -> Result:
    """Blocks until the session ends; timeout bounds delivery of the start message, linger how long to keep answering after it."""
    with self._lock:
      if self._started:
        raise RuntimeError("a session runs once")
      self._started = True
      if self._closing:
        return Result(End.CLOSED, self.progress)
    end = End.TRANSPORT_ERROR
    try:
      self._open()
      end = self._drive(timeout, linger)
      if end not in _HOST_ENDINGS and not self._closing and self._broken is None:
        self._conversation.link.close()
        self._farewell()
    except _Ended as ended:
      end = ended.end
    finally:
      with self._lock:
        self._closing = True
        self._release()
    log.info("session over: %s", end.name)
    return Result(end, self.progress)

  def close(self) -> None:
    """Ends the session without waiting for run() to return. Idempotent."""
    with self._lock:
      if self._closing:
        return
      self._closing = True
      if self._started:
        self._wake()
      else:
        self._release()

  def _drive(self, timeout: float | None, linger: float | None) -> End:
    conversation = self._conversation
    limit, verdict = None if timeout is None else time.monotonic() + timeout, End.TIMEOUT
    delivered = False
    while True:
      if self._closing:
        return End.CLOSED
      if conversation.end is not None:
        return conversation.end
      now = time.monotonic()
      if not delivered and Progress.START_DELIVERED in conversation.progress:
        delivered = True
        limit, verdict = None if linger is None else now + linger, End.FINISHED
      if limit is not None and now >= limit:
        return verdict
      if self._broken is not None and now >= self._drain_until:
        return self._broken
      self._transmit()
      if conversation.dispatch() or conversation.end is not None:
        continue
      if not delivered and Progress.START_DELIVERED in conversation.progress:
        continue
      due = [when for when in (limit, self._next_write()) if when is not None]
      data = self._wait(min(due, default=None))
      if data:
        conversation.receive(data, time.monotonic())

  def _break(self, end: End) -> None:
    self._broken = end
    self._drain_until = time.monotonic() + DRAIN_TIME

  @abstractmethod
  def _open(self) -> None: ...

  @abstractmethod
  def _transmit(self) -> None:
    """Writes what it can without blocking; sets _broken instead of raising."""

  @abstractmethod
  def _next_write(self) -> float | None:
    """When _transmit next has something to do."""

  @abstractmethod
  def _wait(self, until: float | None) -> bytes:
    """Waits for input, a wake-up or the time. Raises _Ended when the transport is over."""

  @abstractmethod
  def _farewell(self) -> None:
    """One attempt to write the final reset, after a failure we detected."""

  @abstractmethod
  def _wake(self) -> None:
    """Interrupts _wait. Called with the lock held."""

  @abstractmethod
  def _release(self) -> None:
    """Called once, with the lock held."""


class BluetoothSession(_Session):
  """Owns a connected stream socket: makes it non-blocking and closes it at the end."""

  def __init__(self, sock: socket.socket, config: HandoffConfig, on_message: OnMessage | None = None, *,
               on_traffic: OnTraffic | None = None, profile: LinkProfile = BLUETOOTH, write_stall: float = WRITE_STALL) -> None:
    super().__init__(config, profile, on_message, on_traffic)
    self._sock = sock
    self._write_stall = write_stall
    self._output = bytearray()
    self._stalled_at = 0.0
    self._selector: selectors.BaseSelector | None = None
    self._waker: tuple[socket.socket, socket.socket] | None = None

  def _open(self) -> None:
    with self._lock:
      try:
        self._sock.setblocking(False)
        self._waker = socket.socketpair()
        for end in self._waker:
          end.setblocking(False)
        self._selector = selectors.DefaultSelector()
        self._selector.register(self._sock, selectors.EVENT_READ)
        self._selector.register(self._waker[0], selectors.EVENT_READ)
      except (OSError, ValueError):
        raise _Ended(End.TRANSPORT_ERROR) from None

  def _transmit(self) -> None:
    while self._broken is None:
      if not self._output:
        self._output += b"".join(self._conversation.poll(time.monotonic()))
        self._stalled_at = time.monotonic() + self._write_stall
      if not self._output:
        self._conversation.written()
        return
      if not self._write_some():
        if time.monotonic() >= self._stalled_at:
          self._break(End.NO_ANSWER)
        return
      self._stalled_at = time.monotonic() + self._write_stall

  def _write_some(self) -> bool:
    try:
      count = self._sock.send(self._output)
    except (BlockingIOError, InterruptedError):
      return False
    except (BrokenPipeError, ConnectionResetError):
      self._break(End.PEER_CLOSED)
      return False
    except OSError:
      self._break(End.TRANSPORT_ERROR)
      return False
    del self._output[:count]
    return True

  def _next_write(self) -> float | None:
    if self._broken is not None:
      return None
    return self._stalled_at if self._output else self._conversation.link.deadline()

  def _wait(self, until: float | None) -> bytes:
    assert self._selector is not None and self._waker is not None
    writing = self._output and self._broken is None
    self._selector.modify(self._sock, selectors.EVENT_READ | (selectors.EVENT_WRITE if writing else 0))
    if self._broken is not None:
      timeout: float | None = 0
    else:
      timeout = None if until is None else max(0.0, until - time.monotonic())
    ready = {key.fileobj: events for key, events in self._selector.select(timeout)}
    if self._waker[0] in ready:
      self._waker[0].recv(READ_SIZE)
    if not ready.get(self._sock, 0) & selectors.EVENT_READ:
      if self._broken is not None:
        raise _Ended(self._broken)
      return b""
    try:
      data = self._sock.recv(READ_SIZE)
    except (BlockingIOError, InterruptedError):
      return b""
    except ConnectionResetError:
      raise _Ended(End.PEER_CLOSED) from None
    except OSError:
      raise _Ended(End.TRANSPORT_ERROR) from None
    if not data:
      raise _Ended(End.PEER_CLOSED)
    return data

  def _farewell(self) -> None:
    self._output += b"".join(self._conversation.poll(time.monotonic()))
    if self._output:
      self._write_some()

  def _wake(self) -> None:
    if self._waker is not None:
      try:
        self._waker[1].send(b"\0")
      except BlockingIOError:
        pass  # already full of wake-ups

  def _release(self) -> None:
    if self._selector is not None:
      self._selector.close()
    for end in self._waker or ():
      end.close()
    self._waker = None
    self._output.clear()
    self._sock.close()


class TunnelSession(_Session):
  """The host passes received bytes to receive(); send(data) returns whether they were accepted, and refused bytes are offered again."""

  def __init__(self, send: Callable[[bytes], bool], config: HandoffConfig, on_message: OnMessage | None = None, *,
               on_traffic: OnTraffic | None = None, profile: LinkProfile = TUNNEL, refusal_limit: float = REFUSAL_LIMIT) -> None:
    super().__init__(config, profile, on_message, on_traffic)
    self._changed = threading.Condition(self._lock)
    self._send = send
    self._refusal_limit = refusal_limit
    self._inbox = bytearray()
    self._overflow = False
    self._woken = False
    self._output: deque[bytes] = deque()
    self._retry_at = 0.0
    self._retry_delay = FIRST_RETRY
    self._refused_since: float | None = None

  def receive(self, data: bytes) -> bool:
    """Takes received bytes, before or during run(). False once the session is over."""
    with self._lock:
      if self._closing or self._overflow:
        return False
      if len(self._inbox) + len(data) > MAX_TUNNEL_BACKLOG:
        self._overflow = True
      else:
        self._inbox += data
      self._changed.notify_all()
      return not self._overflow

  def _open(self) -> None:
    pass

  def _transmit(self) -> None:
    while self._broken is None:
      if not self._output:
        self._output.extend(self._conversation.poll(time.monotonic()))
      if not self._output:
        self._conversation.written()
        return
      if time.monotonic() < self._retry_at or not self._offer():
        return

  def _offer(self) -> bool:
    with self._lock:
      if self._closing:
        return False
    try:
      accepted = self._send(self._output[0])
    except Exception as error:
      log.warning("tunnel send raised %s", type(error).__name__)
      self._break(End.TRANSPORT_ERROR)
      return False
    now = time.monotonic()
    if accepted:
      self._output.popleft()
      self._refused_since, self._retry_delay = None, FIRST_RETRY
      return True
    if self._refused_since is None:
      self._refused_since = now
    elif now - self._refused_since >= self._refusal_limit:
      self._break(End.TRANSPORT_ERROR)
    self._retry_at = now + self._retry_delay
    self._retry_delay = min(self._retry_delay * 2, LAST_RETRY)
    return False

  def _next_write(self) -> float | None:
    return self._retry_at if self._output else self._conversation.link.deadline()

  def _wait(self, until: float | None) -> bytes:
    timeout = None if until is None else max(0.0, until - time.monotonic())
    with self._changed:
      ready = lambda: self._inbox or self._overflow or self._woken or self._closing or self._broken  # noqa: E731
      self._changed.wait_for(ready, timeout)
      self._woken = False
      data = bytes(self._inbox)
      self._inbox.clear()
      if not data and self._overflow:
        raise _Ended(End.LIMIT)
      if not data and self._broken is not None:
        raise _Ended(self._broken)
      return data

  def _farewell(self) -> None:
    if not self._output:
      self._output.extend(self._conversation.poll(time.monotonic()))
      if self._output:
        self._offer()

  def _wake(self) -> None:
    self._woken = True
    self._changed.notify_all()

  def _release(self) -> None:
    self._inbox.clear()
    self._output.clear()
    self._changed.notify_all()
