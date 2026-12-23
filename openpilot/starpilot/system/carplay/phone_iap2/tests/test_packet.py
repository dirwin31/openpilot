import random

import pytest
from openpilot.starpilot.system.carplay.phone_iap2.tests.phone import HELLO, packet

from openpilot.starpilot.system.carplay.phone_iap2 import message as m
from openpilot.starpilot.system.carplay.phone_iap2.link import LinkTerms
from openpilot.starpilot.system.carplay.phone_iap2.packet import Packet, Scanner

SYN_VECTOR = bytes.fromhex("ff5a001780140000fc0104ffff07d000c805020a00024b")
ACK_VECTOR = bytes.fromhex("ff5a000940144d00fd")
DATA_VECTOR = bytes.fromhex("ff5a001d40154d0ade404000135703000800014e6574000005000424b6")


def test_spec_vectors_encode():
  terms = LinkTerms(4, 65535, 2000, 200, 5, 2, ((10, 0, 2),))
  assert Packet(0x80, 20, payload=terms.encode()).encode() == SYN_VECTOR
  assert Packet(0x40, 20, 77).encode() == ACK_VECTOR
  body = m.Message.of(0x5703, m.text(1, "Net"), m.u8(4, 36)).encode()
  assert Packet(0x40, 21, 77, 10, body).encode() == DATA_VECTOR


def test_spec_vectors_decode_at_every_split():
  stream = SYN_VECTOR + ACK_VECTOR + HELLO + DATA_VECTOR
  complete = Scanner(65535).feed(stream)
  assert len(complete) == 4 and complete[2] == HELLO
  assert isinstance(complete[0], Packet) and LinkTerms.decode(complete[0].payload) == LinkTerms(4, 65535, 2000, 200, 5, 2, ((10, 0, 2),))
  for cut in range(len(stream)):
    scanner = Scanner(65535)
    assert scanner.feed(stream[:cut]) + scanner.feed(stream[cut:]) == complete
  scanner = Scanner(65535)
  assert [item for byte in stream for item in scanner.feed(bytes([byte]))] == complete


@pytest.mark.parametrize("junk", [b"\xff", b"\xff\xff", b"\xff\x5a", b"\xff\x55\x02", b"noise\xff\x5a\xff", bytes(300)])
def test_resynchronises_after_garbage(junk):
  scanner = Scanner(4096)
  assert scanner.feed(junk + packet(0x40, 1, 2)) == [Packet(0x40, 1, 2)]
  assert scanner.discarded == 0


@pytest.mark.parametrize("size", [0, 8, 10, 4097, 65535])
def test_bad_length_does_not_stall_the_stream(size):
  head = b"\xff\x5a" + size.to_bytes(2, "big") + b"\x40\x01\x01\x00"
  bogus = head + bytes([-sum(head) & 0xFF])
  assert Scanner(4096).feed(bogus + ACK_VECTOR) == [Packet(0x40, 20, 77)]


@pytest.mark.parametrize("at", range(len(DATA_VECTOR)))
def test_a_corrupt_byte_loses_only_that_packet(at):
  broken = bytearray(DATA_VECTOR)
  broken[at] ^= 0x04
  assert Scanner(4096).feed(bytes(broken) + ACK_VECTOR) == [Packet(0x40, 20, 77)]


def test_a_corrupt_body_is_skipped_whole():
  # Its header vouched for the length. Rescanning a large body would cost quadratic time.
  inner = packet(0x40, 9, 9)
  broken = bytearray(packet(0x40, 1, 2, 1, inner * 3))
  broken[-1] ^= 1
  assert Scanner(4096).feed(bytes(broken) + ACK_VECTOR) == [Packet(0x40, 20, 77)]


def test_random_bytes_never_raise_or_accumulate():
  rng = random.Random(1)
  scanner = Scanner(4096)
  for _ in range(300):
    scanner.feed(bytes(rng.choice((0xFF, 0x5A, 0x55, rng.randrange(256))) for _ in range(200)))
    assert len(scanner._buffer) <= 4096


def test_payload_too_large_is_refused():
  with pytest.raises(ValueError):
    Packet(0x40, 1, payload=bytes(65535)).encode()
