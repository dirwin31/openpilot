"""Opens the iPhone's iAP2 stream; failures are OSErrors that never hold the address or anything the phone sent."""

import errno
import os
import re
import select
import socket
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from functools import partial
from typing import Protocol

IAP2_SERVICE = uuid.UUID("00000000-deca-fade-deca-deafdecacafe")

_SDP_PSM = 1
_MAX_REPLIES = 32
_MAX_ATTRIBUTES = 64 * 1024
_LARGEST_PACKET = 0xFFFF
# Checking an event this often is cheap and spares callers a wake-up pipe.
_CANCEL_CHECK = 0.05

_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")


class SdpHelpers(Protocol):
  """A module with these three functions will do."""
  def build_request(self, continuation: bytes, service: uuid.UUID) -> bytes: ...
  def parse_response(self, pdu: bytes) -> tuple[bytes, bytes]: ...
  def rfcomm_channel(self, attributes: bytes) -> int | None: ...


def bluetooth_socket(kind: int, protocol: str) -> socket.socket:
  """A new Linux Bluetooth socket; protocol is "L2CAP" or "RFCOMM"."""
  family = getattr(socket, "AF_BLUETOOTH", None)
  number = getattr(socket, f"BTPROTO_{protocol}", None)
  if family is None or number is None:
    raise OSError(errno.EAFNOSUPPORT, "This system's Python has no Bluetooth sockets")
  return socket.socket(family, kind, number)


def open_iap2_stream(address: str, timeout: float, cancelled: threading.Event, sdp: SdpHelpers,
                     new_socket: Callable[[int, str], socket.socket] = bluetooth_socket) -> socket.socket:
  """Returns a connected, blocking socket; timeout covers everything, and setting cancelled raises ConnectionAbortedError."""
  if not _ADDRESS.fullmatch(address):
    raise OSError(errno.EINVAL, "The iPhone's Bluetooth address is not valid")
  patience = _Patience(timeout, cancelled)

  patience.check()
  with closing(new_socket(socket.SOCK_SEQPACKET, "L2CAP")) as query:
    _connect(query, (address, _SDP_PSM), patience)
    channel = _find_channel(query, sdp, patience)

  patience.check()
  stream = new_socket(socket.SOCK_STREAM, "RFCOMM")
  try:
    _connect(stream, (address, channel), patience)
    stream.setblocking(True)
    patience.check()
  except BaseException:
    stream.close()
    raise
  return stream


class _Patience:
  def __init__(self, timeout: float, cancelled: threading.Event) -> None:
    self._deadline = time.monotonic() + timeout
    self._cancelled = cancelled

  def check(self) -> float:
    """The seconds left; raises if there are none or the caller has given up."""
    if self._cancelled.is_set():
      raise ConnectionAbortedError(errno.ECONNABORTED, "Connecting over Bluetooth was cancelled")
    left = self._deadline - time.monotonic()
    if left <= 0:
      raise TimeoutError(errno.ETIMEDOUT, "The iPhone did not answer over Bluetooth in time")
    return left

  def wait(self, sock: socket.socket, event: int) -> int:
    poll = select.poll()
    poll.register(sock, event)
    while True:
      left = self.check()
      if ready := poll.poll(min(left, _CANCEL_CHECK) * 1000):
        return ready[0][1]


def _connect(sock: socket.socket, address: tuple[str, int], patience: _Patience) -> None:
  sock.setblocking(False)
  code = sock.connect_ex(address)
  if code in (errno.EINPROGRESS, errno.EINTR):
    happened = patience.wait(sock, select.POLLOUT)
    code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if not code and happened & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
      code = errno.ECONNRESET
  if code:
    raise OSError(code, os.strerror(code))


def _find_channel(query: socket.socket, sdp: SdpHelpers, patience: _Patience) -> int:
  attributes, continuation = b"", b""
  for _ in range(_MAX_REPLIES):
    request = _helped(partial(sdp.build_request, continuation, IAP2_SERVICE))
    _exchange(patience, query, select.POLLOUT, partial(query.send, request))
    reply = _exchange(patience, query, select.POLLIN, partial(query.recv, _LARGEST_PACKET))
    if not reply:
      raise ConnectionResetError(errno.ECONNRESET, "The iPhone closed the Bluetooth connection")
    part, continuation = _helped(partial(sdp.parse_response, reply))
    attributes += part
    if len(attributes) > _MAX_ATTRIBUTES:
      break
    if not continuation:
      channel = _helped(partial(sdp.rfcomm_channel, attributes))
      if channel is None:
        raise OSError(errno.ENOPROTOOPT, "This iPhone does not offer CarPlay over Bluetooth")
      if not 1 <= channel <= 30:  # all that RFCOMM has
        raise _bad_answer()
      return channel
  raise _bad_answer()


def _exchange[T](patience: _Patience, sock: socket.socket, event: int, act: Callable[[], T]) -> T:
  while True:
    patience.wait(sock, event)
    try:
      return act()
    except BlockingIOError:
      continue  # readiness is only a hint


def _helped[T](call: Callable[[], T]) -> T:
  """The helpers work on what the phone sent, so whatever they raise means a bad answer."""
  try:
    return call()
  except Exception:
    raise _bad_answer() from None


def _bad_answer() -> OSError:
  return OSError(errno.EPROTO, "The iPhone's list of Bluetooth services could not be read")
