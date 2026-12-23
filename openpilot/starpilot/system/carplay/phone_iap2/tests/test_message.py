import random

import pytest

from openpilot.starpilot.system.carplay.phone_iap2 import MalformedMessage, Message, Parameters
from openpilot.starpilot.system.carplay.phone_iap2 import message as m
from openpilot.starpilot.system.carplay.phone_iap2.message import MessageReader


def read_all(data, step):
  reader, found = MessageReader(), []
  for i in range(0, len(data), step):
    reader.feed(data[i:i + step])
    while (item := reader.next()) is not None:
      found.append(item)
  return found


@pytest.mark.parametrize("step", [1, 5, 7, 1000])
def test_messages_split_and_joined(step):
  messages = [Message(1), Message(2, bytes(300)), Message(0xFFFF, b"@@")]
  assert read_all(b"".join(item.encode() for item in messages), step) == messages


@pytest.mark.parametrize("stream", [b"A", b"@A", b"@@\x00\x05\x00\x01", b"@@\x00\x00\x00\x01"])
def test_bad_message_heads(stream):
  reader = MessageReader()
  reader.feed(stream)
  with pytest.raises(MalformedMessage):
    reader.next()


def test_parameters_round_trip():
  body = m.u8(0, 7) + m.u16(1, 258) + m.u32(2, 7000) + m.text(3, "hé") + m.flag(4) + m.group(5, m.u8(0, 1)) + m.u16(6, 1, 2, 3)
  values = Parameters(body)
  assert (values.u8(0), values.u16(1), values.u32(2), values.text(3), values.flag(4)) == (7, 258, 7000, "hé", True)
  assert values.group(5).u8(0) == 1 and values.u16_list(6) == (1, 2, 3)
  assert not values.flag(9) and list(values) == list(range(7))


def test_items_keep_wire_order_and_repeats():
  body = m.u8(9, 1) + m.flag(2) + m.u8(9, 2) + m.raw(0, b"ab")
  values = Parameters(body)
  assert values.items() == [(9, b"\x01"), (2, b""), (9, b"\x02"), (0, b"ab")]
  values.items().clear()
  assert len(values.items()) == 4
  assert Parameters(b"").items() == []


@pytest.mark.parametrize("body", [b"\0", b"\0\x04\0", b"\0\x03\0\0", b"\0\x05\0\0", b"\0\0\0\0", m.flag(0) * 513])
def test_bad_parameter_lists(body):
  with pytest.raises(MalformedMessage):
    Parameters(body)


@pytest.mark.parametrize("body,getter", [
  (m.u16(0, 1), "u8"), (m.u8(0, 1), "u16"), (m.u8(0, 1), "u16_list"), (m.u8(0, 1), "flag"), (b"", "u8"),
  (m.u8(0, 1) * 2, "u8"), (m.raw(0, b"abc"), "text"), (m.raw(0), "text"), (m.raw(0, b"a\0b\0"), "text"),
  (m.raw(0, b"\xff\0"), "text"), (m.raw(0, b"ab"), "group"),
])
def test_values_are_checked_against_their_type(body, getter):
  with pytest.raises(MalformedMessage):
    getattr(Parameters(body), getter)(0)


def test_unencodable_values():
  with pytest.raises(ValueError):
    m.text(0, "a\0b")
  with pytest.raises(ValueError):
    m.raw(0, bytes(65532))
  with pytest.raises(ValueError):
    Message(1, bytes(65530)).encode()


def test_random_bodies_only_raise_malformed():
  rng = random.Random(3)
  for _ in range(2000):
    body = bytes(rng.choice((0, 0, 4, 5, 6, rng.randrange(256))) for _ in range(rng.randrange(30)))
    try:
      values = Parameters(body)
      for ident in values:
        values.text(ident)
    except MalformedMessage:
      pass
