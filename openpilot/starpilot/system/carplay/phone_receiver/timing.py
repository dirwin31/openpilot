"""NTP-style clock exchange with the phone."""

import struct
import time
from collections.abc import Callable

PACKET = struct.Struct(">BBHIQQQ")
INTERVAL = 3.0

_FIRST_BYTE, _REQUEST, _REPLY, _SEQUENCE = 0x80, 210, 211, 7
_NTP_UNIX_OFFSET = 2_208_988_800
# The wall clock is read once: a later time correction must not make the stream clock jump.
_START_NS = time.time_ns() - time.monotonic_ns()


def ntp_now() -> int:
  """Steady 64-bit NTP timestamp: 32 bits of seconds, 32 bits of fraction."""
  nanoseconds = _START_NS + time.monotonic_ns()
  return (_NTP_UNIX_OFFSET << 32) + (nanoseconds << 32) // 1_000_000_000 & 0xFFFFFFFF_FFFFFFFF


class TimingPeer:
  def __init__(self, now: Callable[[], int] = ntp_now) -> None:
    self._now = now
    self._asked: int | None = None
    self.offset: float | None = None  # phone clock minus ours, in seconds

  def request(self) -> bytes:
    self._asked = self._now()
    return PACKET.pack(_FIRST_BYTE, _REQUEST, _SEQUENCE, 0, 0, 0, self._asked)

  def receive(self, packet: bytes) -> bytes | None:
    """Handle one datagram and return the reply it needs, if any."""
    arrived = self._now()
    if len(packet) != PACKET.size:
      return None
    first, kind, _, _, origin, received, sent = PACKET.unpack(packet)
    if first != _FIRST_BYTE:
      return None
    if kind == _REQUEST:
      return PACKET.pack(_FIRST_BYTE, _REPLY, _SEQUENCE, 0, sent, arrived, self._now())
    if kind == _REPLY and self._asked is not None and origin == self._asked:
      self._asked = None
      self.offset = (_signed(received - origin) + _signed(sent - arrived)) / 2 / 2**32
    return None


def _signed(difference: int) -> int:
  return (difference + 2**63) % 2**64 - 2**63
