import random

import pytest

from openpilot.starpilot.system.carplay.phone_pairing import ProtocolError
from openpilot.starpilot.system.carplay.phone_pairing.tlv8 import MAX_MESSAGE, Fields, Tag, decode, encode


@pytest.mark.parametrize("size", [0, 1, 254, 255, 256, 510, 511, 1000])
def test_round_trip_around_fragment_boundaries(size):
  items = [(1, b"a"), (5, bytes(size)), (6, b"z")]
  assert decode(encode(items)) == items


def test_wire_format():
  assert encode([(6, b"z"), (5, bytes(256))]) == b"\x06\x01z" + b"\x05\xff" + bytes(255) + b"\x05\x01" + bytes(1)


def test_same_type_neighbours_are_separated():
  items = [(1, b"x" * 255), (1, b"y"), (1, b"")]
  wire = encode(items)
  assert wire == b"\x01\xff" + b"x" * 255 + b"\xff\x00" + b"\x01\x01y" + b"\xff\x00" + b"\x01\x00"
  assert decode(wire) == items


@pytest.mark.parametrize("wire", [
  b"\x06",
  b"\x06\x02a",
  b"\x05\xff" + bytes(254),
  b"\x01\x01a" + b"\x01\x01b",
  b"\xff\x01a",
  bytes(MAX_MESSAGE + 2),
])
def test_malformed(wire):
  with pytest.raises(ProtocolError):
    decode(wire)


def test_encode_refuses_the_separator_type():
  with pytest.raises(ValueError):
    encode([(0xFF, b"")])


def test_fields():
  fields = Fields(encode([(6, b"z"), (0x13, b"?")]))
  assert fields.get(Tag.STATE, size=1) == b"z"
  for tag, size in ((Tag.PROOF, None), (Tag.STATE, 2)):
    with pytest.raises(ProtocolError):
      fields.get(tag, size=size)
  with pytest.raises(ProtocolError):
    Fields(encode([(1, b"a"), (2, b""), (1, b"b")]))


def test_random_input_only_fails_cleanly():
  source = random.Random(1)
  for _ in range(5000):
    try:
      decode(source.randbytes(source.randrange(40)))
    except ProtocolError:
      pass
