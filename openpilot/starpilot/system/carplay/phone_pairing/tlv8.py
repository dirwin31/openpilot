"""TLV8: one byte of type, one byte of length, then the value."""

from collections.abc import Iterable
from enum import IntEnum

from .errors import ProtocolError

MAX_FRAGMENT = 255
MAX_MESSAGE = 4096
SEPARATOR = 0xFF


class Tag(IntEnum):
  IDENTIFIER = 1
  SALT = 2
  PUBLIC_KEY = 3
  PROOF = 4
  ENCRYPTED_DATA = 5
  STATE = 6
  ERROR = 7
  SIGNATURE = 10


type Items = list[tuple[int, bytes]]


def encode(items: Iterable[tuple[int, bytes]]) -> bytes:
  out = bytearray()
  previous = None
  for tag, value in items:
    if not 0 <= tag < SEPARATOR:
      raise ValueError("TLV type out of range")
    if tag == previous:
      out += bytes((SEPARATOR, 0))
    for start in range(0, len(value) or 1, MAX_FRAGMENT):
      fragment = value[start:start + MAX_FRAGMENT]
      out += bytes((tag, len(fragment))) + fragment
    previous = tag
  return bytes(out)


def decode(data: bytes) -> Items:
  if len(data) > MAX_MESSAGE:
    raise ProtocolError("TLV message too large")
  items: Items = []
  position = 0
  previous, previous_length = SEPARATOR, 0
  while position < len(data):
    if position + 2 > len(data):
      raise ProtocolError("truncated TLV header")
    tag, length = data[position], data[position + 1]
    value = data[position + 2:position + 2 + length]
    if len(value) != length:
      raise ProtocolError("truncated TLV value")
    position += 2 + length

    if tag == SEPARATOR:
      if length:
        raise ProtocolError("TLV separator carries data")
    elif tag != previous:
      items.append((tag, value))
    elif previous_length == MAX_FRAGMENT:
      items[-1] = (tag, items[-1][1] + value)
    else:
      raise ProtocolError("adjacent TLV items without a separator")
    previous, previous_length = tag, length
  return items


class Fields:
  """A decoded message in which each type may appear only once."""

  def __init__(self, data: bytes) -> None:
    items = decode(data)
    self._values = dict(items)
    if len(self._values) != len(items):
      raise ProtocolError("repeated TLV type")

  def get(self, tag: Tag, *, size: int | None = None) -> bytes:
    """The value of a mandatory field, optionally of one exact size."""
    value = self._values.get(tag)
    if value is None:
      raise ProtocolError(f"missing {tag.name} field")
    if size is not None and len(value) != size:
      raise ProtocolError(f"wrong size for {tag.name} field")
    return value
