import threading

import pytest

from openpilot.starpilot.system.carplay.phone_audio.tests.conftest import SECRET
from openpilot.starpilot.system.carplay.phone_audio.packets import FROM_PHONE, TO_PHONE, BadPacket, PacketOpener, PacketSealer, RtpPacket, stream_key

VECTOR = bytes.fromhex("806401020001770000000000c7a9d2d368e6a431261e4e5509ca320066fc2fe4bec067100700000000000000")
BODY = bytes.fromhex("0001ff7f8000fffe")
KEY = stream_key(SECRET, -5, TO_PHONE)


def test_key_vectors():
  assert stream_key(SECRET, -5, FROM_PHONE).hex() == "05a1179cc2d6c0f442843f2f9057f0f708ee9116bd7d745962775490a8dcf4e2"
  assert KEY.hex() == "89d52d1e680d91fcb384ad1e01df390b9bcb3b7d209d8a59155521c6c3dc9de6"
  assert stream_key(SECRET, 18446744073709551611, TO_PHONE) == KEY


def test_packet_vector_both_ways():
  packet = RtpPacket(100, 258, 96000, 0, BODY)
  assert PacketSealer(KEY, first_counter=7).seal(packet) == VECTOR
  assert PacketOpener(KEY).open(VECTOR) == packet


def test_every_truncation_is_rejected():
  for size in range(len(VECTOR)):
    with pytest.raises(BadPacket):
      PacketOpener(KEY).open(VECTOR[:size])


@pytest.mark.parametrize("position", range(4, len(VECTOR)))
def test_changing_any_protected_byte_is_rejected(position):
  damaged = bytearray(VECTOR)
  damaged[position] ^= 1
  with pytest.raises(BadPacket):
    PacketOpener(KEY).open(bytes(damaged))


@pytest.mark.parametrize("first_byte", [0x00, 0x40, 0xC0])
def test_other_rtp_versions_are_rejected(first_byte):
  with pytest.raises(BadPacket):
    PacketOpener(KEY).open(bytes([first_byte]) + VECTOR[1:])


def flagged(first_byte, between=b"", body=BODY):
  """A packet with the given flags and with clear bytes between the fixed header and the ciphertext."""
  plain = PacketSealer(KEY).seal(RtpPacket(100, 1, 2, 3, body))
  return bytes([first_byte]) + plain[1:12] + between + plain[12:]


@pytest.mark.parametrize("first_byte, between", [
  (0x81, bytes(4)),
  (0x8F, bytes(60)),
  (0x90, bytes.fromhex("bede0000")),
  (0x90, bytes.fromhex("bede0002") + bytes(8)),
  (0x92, bytes(8) + bytes.fromhex("bede0001") + bytes(4)),
])
def test_payload_after_csrcs_and_extension(first_byte, between):
  assert PacketOpener(KEY).open(flagged(first_byte, between)).body == BODY


def test_padding_is_removed():
  assert PacketOpener(KEY).open(flagged(0xA0, body=BODY + bytes([0, 0, 0, 4]))).body == BODY
  assert PacketOpener(KEY).open(flagged(0xB1, bytes(8), BODY + bytes([1]))).body == BODY
  assert PacketOpener(KEY).open(flagged(0xA0, body=bytes([0, 2]))).body == b""


@pytest.mark.parametrize("body", [b"", BODY, bytes(8)])
def test_a_padding_flag_without_possible_padding_is_ignored(body):
  assert PacketOpener(KEY).open(flagged(0xA0, body=body)).body == body


@pytest.mark.parametrize("first_byte", range(0x80, 0xA0))
def test_flags_that_describe_nothing_do_not_lose_the_audio(first_byte):
  assert PacketOpener(KEY).open(bytes([first_byte]) + VECTOR[1:]).body == BODY


@pytest.mark.parametrize("first_byte", range(0x80, 0xC0))
def test_flags_do_not_weaken_authentication(first_byte):
  for damaged in (VECTOR[:-1] + bytes([1]), VECTOR[:36], VECTOR[:12] + bytes(200), VECTOR[:12] + bytes([255]) * 200):
    with pytest.raises(BadPacket):
      PacketOpener(KEY).open(bytes([first_byte]) + damaged[1:])


def test_wrong_key_is_rejected():
  with pytest.raises(BadPacket):
    PacketOpener(stream_key(SECRET, -5, FROM_PHONE)).open(VECTOR)


def test_audio_does_not_appear_in_repr():
  assert "body" not in repr(RtpPacket(100, 1, 2, 3, b"private"))


def test_concurrent_sealing_never_repeats_a_counter():
  sealer = PacketSealer(KEY)
  counters = []

  def seal():
    for _ in range(500):
      counters.append(sealer.seal(RtpPacket(100, 0, 0, 0, b""))[-8:])

  threads = [threading.Thread(target=seal) for _ in range(4)]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join()
  assert sorted(int.from_bytes(counter, "little") for counter in counters) == list(range(2000))
