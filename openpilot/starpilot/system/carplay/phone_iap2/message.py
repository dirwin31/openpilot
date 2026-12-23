"""Control messages and their parameters."""
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import IntEnum

MAX_PARAMETERS = 512

_MAGIC = b"\x40\x40"
_MESSAGE_HEAD = struct.Struct(">2sHH")
_PARAMETER_HEAD = struct.Struct(">HH")


class MessageId(IntEnum):
  REQUEST_IDENTIFICATION = 0x1D00
  IDENTIFICATION = 0x1D01
  IDENTIFICATION_ACCEPTED = 0x1D02
  IDENTIFICATION_REJECTED = 0x1D03
  START_CALL_STATE = 0x4154
  CALL_STATE = 0x4155
  STOP_CALL_STATE = 0x4156
  START_COMMUNICATIONS = 0x4157
  COMMUNICATIONS = 0x4158
  STOP_COMMUNICATIONS = 0x4159
  START_SESSION_AVAILABLE = 0x4300
  START_SESSION = 0x4301
  WIRELESS_AVAILABILITY = 0x4E0D
  TRANSPORT_IDENTIFIER = 0x4E0E
  START_NOW_PLAYING = 0x5000
  NOW_PLAYING = 0x5001
  STOP_NOW_PLAYING = 0x5002
  START_ROUTE_GUIDANCE = 0x5200
  ROUTE = 0x5201
  MANEUVER = 0x5202
  STOP_ROUTE_GUIDANCE = 0x5203
  LANES = 0x5204
  REQUEST_WIFI = 0x5702
  WIFI = 0x5703
  REQUEST_CERTIFICATE = 0xAA00
  CERTIFICATE = 0xAA01
  CHALLENGE = 0xAA02
  SIGNATURE = 0xAA03
  AUTH_FAILED = 0xAA04
  AUTH_SUCCEEDED = 0xAA05
  START_POWER = 0xAE00
  POWER = 0xAE01
  STOP_POWER = 0xAE02
  ACCESSORY_SESSION_STARTED = 0xEA00
  ACCESSORY_SESSION_STOPPED = 0xEA01


class MalformedMessage(ValueError):
  """Fixed descriptions only; it never quotes what was received."""


def raw(ident: int, value: bytes = b"") -> bytes:
  size = _PARAMETER_HEAD.size + len(value)
  if size > 0xFFFF:
    raise ValueError("parameter too large")
  return _PARAMETER_HEAD.pack(size, ident) + value


def flag(ident: int) -> bytes:
  return raw(ident)


def u8(ident: int, value: int) -> bytes:
  return raw(ident, value.to_bytes(1, "big"))


def u16(ident: int, *values: int) -> bytes:
  return raw(ident, b"".join(value.to_bytes(2, "big") for value in values))


def u32(ident: int, value: int) -> bytes:
  return raw(ident, value.to_bytes(4, "big"))


def text(ident: int, value: str) -> bytes:
  if "\0" in value:
    raise ValueError("text contains NUL")
  return raw(ident, value.encode() + b"\0")


def group(ident: int, *members: bytes) -> bytes:
  return raw(ident, b"".join(members))


class Parameters:
  """Parsed parameters with strictly typed getters; a group is parsed only when the caller asks for one."""

  def __init__(self, body: bytes) -> None:
    self._values: list[tuple[int, bytes]] = []
    at = 0
    while at < len(body):
      if len(body) - at < _PARAMETER_HEAD.size:
        raise MalformedMessage("truncated parameter head")
      size, ident = _PARAMETER_HEAD.unpack_from(body, at)
      if size < _PARAMETER_HEAD.size or size > len(body) - at:
        raise MalformedMessage("bad parameter length")
      if len(self._values) == MAX_PARAMETERS:
        raise MalformedMessage("too many parameters")
      self._values.append((ident, body[at + _PARAMETER_HEAD.size:at + size]))
      at += size

  def __contains__(self, ident: int) -> bool:
    return any(ident == known for known, _ in self._values)

  def __iter__(self) -> Iterator[int]:
    return (ident for ident, _ in self._values)

  def items(self) -> list[tuple[int, bytes]]:
    """Every parameter in wire order, repeats included."""
    return list(self._values)

  def all(self, ident: int) -> list[bytes]:
    return [value for known, value in self._values if known == ident]

  def raw(self, ident: int, size: int | None = None) -> bytes:
    values = self.all(ident)
    if len(values) != 1:
      raise MalformedMessage("parameter missing or repeated")
    if size is not None and len(values[0]) != size:
      raise MalformedMessage("parameter has the wrong size")
    return values[0]

  def flag(self, ident: int) -> bool:
    return ident in self and self.raw(ident, 0) == b""

  def u8(self, ident: int) -> int:
    return self.raw(ident, 1)[0]

  def u16(self, ident: int) -> int:
    return int.from_bytes(self.raw(ident, 2), "big")

  def u32(self, ident: int) -> int:
    return int.from_bytes(self.raw(ident, 4), "big")

  def u16_list(self, ident: int) -> tuple[int, ...]:
    value = self.raw(ident)
    if len(value) % 2:
      raise MalformedMessage("odd list size")
    return struct.unpack(f">{len(value) // 2}H", value)

  def text(self, ident: int) -> str:
    value = self.raw(ident)
    if not value or value.find(0) != len(value) - 1:
      raise MalformedMessage("text needs exactly one trailing NUL")
    try:
      return value[:-1].decode()
    except UnicodeDecodeError:
      raise MalformedMessage("text is not UTF-8") from None

  def group(self, ident: int) -> "Parameters":
    return Parameters(self.raw(ident))


@dataclass(frozen=True, slots=True)
class Message:
  id: int
  body: bytes = field(default=b"", repr=False)

  @classmethod
  def of(cls, ident: int, *parameters: bytes) -> "Message":
    return cls(ident, b"".join(parameters))

  def parameters(self) -> Parameters:
    return Parameters(self.body)

  def encode(self) -> bytes:
    size = _MESSAGE_HEAD.size + len(self.body)
    if size > 0xFFFF:
      raise ValueError("message too large")
    return _MESSAGE_HEAD.pack(_MAGIC, size, self.id) + self.body


class MessageReader:
  """Splits the control session's bytes into messages; the 16-bit length bounds the wait."""

  def __init__(self) -> None:
    self._buffer = bytearray()

  def feed(self, data: bytes) -> None:
    self._buffer += data

  def next(self) -> Message | None:
    buffer = self._buffer
    if not _MAGIC.startswith(buffer[:2]):
      raise MalformedMessage("bad message start")
    if len(buffer) < _MESSAGE_HEAD.size:
      return None
    _, size, ident = _MESSAGE_HEAD.unpack_from(buffer)
    if size < _MESSAGE_HEAD.size:
      raise MalformedMessage("bad message length")
    if len(buffer) < size:
      return None
    body = bytes(buffer[_MESSAGE_HEAD.size:size])
    del buffer[:size]
    return Message(ident, body)
