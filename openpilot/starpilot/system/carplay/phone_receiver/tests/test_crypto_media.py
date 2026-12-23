import struct

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from openpilot.starpilot.system.carplay.phone_receiver.tests.fake_phone import SHARED, Screen, Sealer, media, nonce
from openpilot.starpilot.system.carplay.phone_receiver import Codec, CodecConfig
from openpilot.starpilot.system.carplay.phone_receiver.errors import ProtocolError
from openpilot.starpilot.system.carplay.phone_receiver.media import (
  MAX_CODEC_BODY, MAX_DATA_MESSAGE, MAX_SCREEN_BODY, DataReader, ScreenReader, parse_codec_config, to_annex_b,
)
from openpilot.starpilot.system.carplay.phone_receiver.records import RecordReader, RecordWriter, derive_key, media_key

START = b"\0\0\0\1"
SPEC_PACKET = bytes.fromhex("17" + "00" * 127 + "3d19278732ccc6df364035e2415649a0cb740d273d27cc")
SPS, PPS, VPS = b"\x67\x42\x00\x1f", b"\x68\xce", b"\x40\x01"
AVCC = b"\x01\x42\x00\x1f\xff\xe1" + b"\0\x04" + SPS + b"\x01\0\x02" + PPS
HVCC = b"\x01" + bytes(21) + b"\x03" + b"".join(bytes([kind]) + b"\0\x01\0" + bytes([len(unit)]) + unit for kind, unit in ((32, VPS), (33, SPS), (34, PPS)))


def box(name: bytes, payload: bytes) -> bytes:
  return struct.pack(">I", 8 + len(payload)) + name + payload


def test_spec_vectors():
  assert media_key(SHARED, 42).hex() == "ea5eead2791bbc90d0cc8877d43d9202440088f43f286ccbb4ccc485600e575f"
  assert derive_key(SHARED, "Events-Salt", "Events-Write-Encryption-Key").hex() == "24ee7bb1f775cc08cc23e25bee48afa439250299bc76549e80c0b54d9cc60b61"
  assert list(ScreenReader(media_key(SHARED, 42)).feed(SPEC_PACKET)) == [START + b"\x65\x01\x02"]


def test_negative_stream_ids_are_unsigned_in_the_salt():
  assert media_key(SHARED, -1) == media_key(SHARED, 2**64 - 1) == media(18446744073709551615)


def test_records_interoperate_and_split():
  key, message = b"k" * 32, bytes(range(256)) * 200
  assert RecordWriter(key).seal(message) == Sealer(key)(message)
  reader, sealed = RecordReader(key), Sealer(key)(message, 5000)
  assert b"".join(reader.feed(sealed[i:i + 777]) for i in range(0, len(sealed), 777)) == message


def test_record_vectors():
  key = bytes.fromhex("c3ca130c7033dbe5e7ff7f91d117ead869bac476994c7a48ca170c111136ed96")
  wire = bytes.fromhex("050041eb73c8b12f2242e46a44830bf84a28bb7c54b6280500f65e27f0473e1a0640a895024dc526aafa4589275a")
  writer = RecordWriter(key)
  assert writer.seal(b"hello") + writer.seal(b"world") == wire
  for cut in range(len(wire) + 1):
    reader = RecordReader(key)
    assert reader.feed(wire[:cut]) + reader.feed(wire[cut:]) == b"helloworld"


def test_record_attacks():
  key = b"k" * 32
  sealed = Sealer(key)(b"hello")
  with pytest.raises(ProtocolError):
    RecordReader(key).feed(sealed[:-1] + bytes([sealed[-1] ^ 1]))
  with pytest.raises(ProtocolError):  # refused from the length alone
    RecordReader(key).feed((16385).to_bytes(2, "little"))
  reader = RecordReader(key)
  assert reader.feed(sealed) == b"hello"
  with pytest.raises(ProtocolError):  # replay
    reader.feed(sealed)


def test_only_video_advances_the_counter():
  phone, reader = Screen(42), ScreenReader(media_key(SHARED, 42))
  stream = phone.video(b"\x65a") + phone.packet(1, box(b"avcC", AVCC)) + phone.packet(9, b"??") + phone.packet(5, b"") + phone.video(b"\x41b", b"\x41c")
  items = [item for i in range(0, len(stream), 50) for item in reader.feed(stream[i:i + 50])]
  assert items == [START + b"\x65a", CodecConfig(Codec.H264, START + SPS + START + PPS, AVCC), START + b"\x41b" + START + b"\x41c"]


def test_video_shorter_than_a_tag_is_skipped_uncounted():
  phone, reader = Screen(42), ScreenReader(media_key(SHARED, 42))
  stream = phone.packet(0, b"") + phone.video(b"a") + phone.packet(0, bytes(15)) + phone.video(b"b")
  assert list(reader.feed(stream)) == [START + b"a", START + b"b"]
  with pytest.raises(ProtocolError):  # sixteen bytes could be a tag, so it counts and must be genuine
    list(reader.feed(phone.packet(0, bytes(16))))


def test_screen_header_is_authenticated():
  altered = bytearray(SPEC_PACKET)
  altered[60] = 1
  with pytest.raises(ProtocolError):
    list(ScreenReader(media_key(SHARED, 42)).feed(bytes(altered)))


@pytest.mark.parametrize("kind, size", [(0, MAX_SCREEN_BODY + 1), (1, MAX_CODEC_BODY + 1), (7, 2**32 - 1)])
def test_oversized_screen_packets_are_refused_from_the_header(kind, size):
  with pytest.raises(ProtocolError):
    list(ScreenReader(bytes(32)).feed(struct.pack("<IB", size, kind).ljust(128, b"\0")))


def test_bad_nal_lengths_skip_the_frame_but_not_the_stream():
  phone, reader = Screen(42), ScreenReader(media_key(SHARED, 42))
  plain = struct.pack(">I", 99) + b"short"
  header = phone.packet(0, bytes(len(plain) + 16))[:128]
  broken = header + ChaCha20Poly1305(media(42)).encrypt(nonce(0), plain, header)
  phone.count = 1
  assert list(reader.feed(broken + phone.video(b"ok"))) == [START + b"ok"]
  assert to_annex_b(b"\0\0") is None
  assert to_annex_b(bytes(4) + b"\0\0\0\1x") == START + b"x"


def test_codec_configurations():
  avc = parse_codec_config(box(b"avcC", AVCC))
  assert avc is not None and avc.annex_b == START + SPS + START + PPS
  embedded = box(b"avc1", bytes(78) + box(b"avcC", AVCC) + box(b"pasp", bytes(8)))
  assert parse_codec_config(embedded) == parse_codec_config(box(b"avcC", AVCC))
  hevc = parse_codec_config(box(b"hvcC", HVCC))
  assert hevc is not None
  assert (hevc.codec, hevc.annex_b, hevc.record) == (Codec.HEVC, START + VPS + START + SPS + START + PPS, HVCC)


def test_damaged_codec_configurations():
  for name, record in ((b"avcC", AVCC), (b"hvcC", HVCC)):
    for size in range(len(record)):
      assert parse_codec_config(box(name, record[:size])) is None
    assert parse_codec_config(box(name, b"\x02" + record[1:])) is None
    assert parse_codec_config(box(name, record)[:-1]) is None
    assert all(parse_codec_config(record[:size]) is None for size in range(len(record)))
  assert parse_codec_config(b"\x02" + AVCC[1:]) is None


def test_bare_records():
  assert parse_codec_config(AVCC) == parse_codec_config(box(b"avcC", AVCC))
  extended = AVCC + b"\xfd\xf8\xf8\0"  # high profiles add fields after the picture parameter sets
  found = parse_codec_config(extended)
  assert found is not None and found.annex_b == START + SPS + START + PPS
  assert parse_codec_config(HVCC) is None
  assert parse_codec_config(AVCC.replace(SPS, b"\x65" + SPS[1:])) is None  # laid out like avcC, but not parameter sets


def message(payload: bytes, tag: bytes = b"comm") -> bytes:
  return struct.pack(">I", 32 + len(payload)) + bytes(12) + tag + bytes(12) + payload


def test_data_messages():
  stream = message(b"one") + message(b"no", b"sync") + message(b"") + message(b"two")
  for step in (1, 40, 500):
    reader = DataReader()
    assert [item for i in range(0, len(stream), step) for item in reader.feed(stream[i:i + step])] == [b"one", b"two"]
  for total in (0, 31, MAX_DATA_MESSAGE + 1):
    with pytest.raises(ProtocolError):
      list(DataReader().feed(total.to_bytes(4, "big") + bytes(28)))
