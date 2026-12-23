"""HID devices offered to the phone, as USB HID report descriptors and input reports."""

import enum
import struct
from collections.abc import Iterable
from dataclasses import dataclass

# 32-bit numbers in hex, the form phones are known to accept. The values are arbitrary.
TOUCH_ID = "5a7c0001"
MEDIA_KEYS_ID = "5a7c0002"
KNOB_ID = "5a7c0003"
TELEPHONY_ID = "5a7c0004"
CONTACTS = 2

Point = tuple[int, int]

# Item prefixes with the size bits left clear.
_USAGE_PAGE, _LOGICAL_MIN, _LOGICAL_MAX, _REPORT_SIZE, _REPORT_COUNT = 0x04, 0x14, 0x24, 0x74, 0x94
_USAGE, _INPUT, _COLLECTION = 0x08, 0x80, 0xA0
_END_COLLECTION = b"\xc0"
_GENERIC_DESKTOP, _KEYBOARD, _BUTTON, _TELEPHONY, _CONSUMER, _DIGITIZER = 0x01, 0x07, 0x09, 0x0B, 0x0C, 0x0D
_PHYSICAL, _APPLICATION, _LOGICAL = 0x00, 0x01, 0x02
_ARRAY, _VARIABLE, _CONSTANT, _RELATIVE = 0x00, 0x02, 0x03, 0x06


class MediaKey(enum.IntEnum):
  """Selector value in the report; the order matches _MEDIA_USAGES."""
  PLAY = 1
  PAUSE = 2
  PLAY_PAUSE = 3
  NEXT = 4
  PREVIOUS = 5


_MEDIA_USAGES = {
  MediaKey.PLAY: 0xB0, MediaKey.PAUSE: 0xB1, MediaKey.PLAY_PAUSE: 0xCD, MediaKey.NEXT: 0xB5, MediaKey.PREVIOUS: 0xB6,
}
_TELEPHONY_USAGES = (
  0x20, 0x21, 0x26, 0x2F,  # Hook Switch, Flash, Drop, Phone Mute
  *range(0xB0, 0xBA), 0xBA, 0xBB,  # Phone Key 0 to 9, Star, Pound
  # Keyboard Delete. The four-byte form names its own page; changing the current page could move the others too.
  _KEYBOARD << 16 | 0x2A,
)


@dataclass(frozen=True)
class HidDevice:
  uuid: str
  name: str
  product_id: int
  descriptor: bytes


def _item(prefix: int, value: int) -> bytes:
  # Logical limits are signed, so 40000 needs four bytes although it fits in two.
  for size_code, size in ((1, 1), (2, 2), (3, 4)):
    if -(1 << (8 * size - 1)) <= value < 1 << (8 * size - 1):
      return bytes([prefix | size_code]) + value.to_bytes(size, "little", signed=True)
  raise ValueError("HID item out of range")


def _input(usages: Iterable[int], low: int, high: int, bits: int, count: int = 1, flags: int = _VARIABLE) -> bytes:
  return b"".join((
    *(_item(_USAGE, usage) for usage in usages), _item(_LOGICAL_MIN, low), _item(_LOGICAL_MAX, high),
    _item(_REPORT_SIZE, bits), _item(_REPORT_COUNT, count), _item(_INPUT, flags),
  ))


def _selector(usages: Iterable[int]) -> bytes:
  """One byte that holds the position of the active usage; position 0 is the unassigned usage, for none."""
  listed = [0, *usages]
  return _input(listed, 0, len(listed) - 1, 8, flags=_ARRAY)


def _collection(kind: int, usage: int, *content: bytes) -> bytes:
  return _item(_USAGE, usage) + _item(_COLLECTION, kind) + b"".join(content) + _END_COLLECTION


def _page(number: int) -> bytes:
  return _item(_USAGE_PAGE, number)


def touch_descriptor(width: int, height: int) -> bytes:
  finger = _page(_DIGITIZER) + _collection(
    _LOGICAL, 0x22,
    _input([0x38], 0, CONTACTS - 1, 8),  # Transducer Index
    _input([0x33], 0, 1, 8),  # Touch
    _page(_GENERIC_DESKTOP), _input([0x30], 0, width - 1, 16), _input([0x31], 0, height - 1, 16),  # X, Y
  )
  return _page(_DIGITIZER) + _collection(_APPLICATION, 0x04, finger * CONTACTS)  # Touch Screen


def media_descriptor() -> bytes:
  return _page(_CONSUMER) + _collection(_APPLICATION, 0x01, _selector(_MEDIA_USAGES[key] for key in MediaKey))  # Consumer Control


def knob_descriptor() -> bytes:
  return _page(_GENERIC_DESKTOP) + _collection(
    _APPLICATION, 0x08,  # Multi-axis Controller
    _page(_BUTTON), _input([1], 0, 1, 1),
    _page(_CONSUMER), _input([0x223, 0x224], 0, 1, 1, count=2),  # AC Home, AC Back
    _input([], 0, 1, 5, flags=_CONSTANT),
    _page(_GENERIC_DESKTOP), _collection(_PHYSICAL, 0x01, _input([0x30, 0x31], -127, 127, 8, count=2)),  # Pointer: X, Y
    _input([0x38], -127, 127, 8, flags=_RELATIVE),  # Wheel
  )


def telephony_descriptor() -> bytes:
  return _page(_TELEPHONY) + _collection(_APPLICATION, 0x07, _selector(_TELEPHONY_USAGES))  # Programmable Button


def devices(width: int, height: int) -> tuple[HidDevice, ...]:
  """The last two are only advertised: phones are known to work with a receiver that has them."""
  return (
    HidDevice(TOUCH_ID, "Touchscreen", 1, touch_descriptor(width, height)),
    HidDevice(MEDIA_KEYS_ID, "Media Keys", 2, media_descriptor()),
    HidDevice(KNOB_ID, "Knob", 3, knob_descriptor()),
    HidDevice(TELEPHONY_ID, "Telephony", 4, telephony_descriptor()),
  )


def media_reports(key: MediaKey) -> tuple[bytes, bytes]:
  return bytes([key]), bytes([0])


class TouchPanel:
  """Encodes the full state of both fingers; a finger's position in the report is its index, and a lifted one keeps its place."""

  def __init__(self, width: int, height: int) -> None:
    self._limits = (width - 1, height - 1)
    self._last: list[Point] = [(0, 0)] * CONTACTS

  def report(self, *fingers: Point | None) -> bytes:
    if len(fingers) > CONTACTS:
      raise ValueError("too many fingers")
    packed = b""
    for slot in range(CONTACTS):
      point = fingers[slot] if slot < len(fingers) else None
      if point is not None:
        x, y = (max(0, min(limit, int(value))) for value, limit in zip(point, self._limits, strict=True))
        self._last[slot] = (x, y)
      packed += struct.pack("<BBHH", slot, point is not None, *self._last[slot])
    return packed
