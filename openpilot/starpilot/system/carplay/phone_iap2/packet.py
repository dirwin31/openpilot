"""Link packet framing and recovery of packets from an untrusted byte stream."""
import struct
from dataclasses import dataclass, field
from enum import IntFlag

HELLO = bytes.fromhex("ff550200ee10")
MARKER = b"\xff\x5a"
HEADER_SIZE = 9
OVERHEAD = HEADER_SIZE + 1
MAX_PACKET = 0xFFFF

_HEADER = struct.Struct(">2sHBBBB")


class Control(IntFlag):
  RST = 0x10
  EAK = 0x20
  ACK = 0x40
  SYN = 0x80


def checksum(block: bytes) -> int:
  return -sum(block) & 0xFF


@dataclass(frozen=True, slots=True)
class Packet:
  control: int
  sequence: int
  acknowledgement: int = 0
  session: int = 0
  payload: bytes = field(default=b"", repr=False)

  def encode(self) -> bytes:
    size = HEADER_SIZE + (len(self.payload) + 1 if self.payload else 0)
    if size > MAX_PACKET:
      raise ValueError("payload too large for one packet")
    header = _HEADER.pack(MARKER, size, self.control, self.sequence, self.acknowledgement, self.session)
    frame = header + bytes([checksum(header)])
    return frame + self.payload + bytes([checksum(self.payload)]) if self.payload else frame


class Scanner:
  """Finds hellos and packets, dropping whatever lies between them."""

  def __init__(self, max_packet: int) -> None:
    self._max_packet = max_packet
    self._buffer = bytearray()
    self.discarded = 0  # bytes skipped since the last valid item

  def feed(self, data: bytes) -> list[Packet | bytes]:
    """Returns the items completed by data, in order; a hello is returned as HELLO."""
    buffer = self._buffer
    buffer += data
    found: list[Packet | bytes] = []
    position = 0
    while True:
      start = buffer.find(0xFF, position)
      if start < 0:
        start = len(buffer)
      self.discarded += start - position
      position = start
      item, size = self._match(position)
      if size == 0:
        break
      if item is None:
        self.discarded += size
      else:
        found.append(item)
        self.discarded = 0
      position += size
    del buffer[:position]
    return found

  def _match(self, at: int) -> tuple[Packet | bytes | None, int]:
    """(item, bytes used), (None, bytes to skip), or (None, 0) when more input is needed."""
    buffer = self._buffer
    head = bytes(buffer[at:at + HEADER_SIZE])
    if head[:len(HELLO)] == HELLO:
      return HELLO, len(HELLO)
    if HELLO.startswith(head):
      return None, 0
    if head[:2] != MARKER:
      return None, 1
    if len(head) < HEADER_SIZE:
      return None, 0
    _, size, control, sequence, acknowledgement, session = _HEADER.unpack(head[:-1])
    # Judge the size before waiting for the body, or one bogus header stalls the stream.
    valid_size = size == HEADER_SIZE or OVERHEAD < size <= self._max_packet
    if sum(head) & 0xFF or not valid_size:
      return None, 1
    if len(buffer) - at < size:
      return None, 0
    body = bytes(buffer[at + HEADER_SIZE:at + size])
    if sum(body) & 0xFF:
      # The header vouched for this length; rescanning large bodies would cost quadratic time.
      return None, size
    return Packet(control, sequence, acknowledgement, session, body[:-1]), size
