import random

import pytest

from openpilot.starpilot.system.carplay.phone_audio import parse_now_playing

VECTOR = bytes.fromhex(
  "001e000000090001536f6e670000080004000347d80009000c42616e64000011000100050000010008000100001068")


def record(number, value):
  return (len(value) + 4).to_bytes(2, "big") + number.to_bytes(2, "big") + value


def test_vector():
  assert parse_now_playing(VECTOR) == {
    "title": "Song", "artist": "Band", "durationMs": 215000, "status": "playing", "elapsedMs": 4200}


def test_partial_updates_report_only_what_is_present():
  assert parse_now_playing(record(0, record(6, "Ünï\0".encode()))) == {"album": "Ünï"}
  assert parse_now_playing(record(0, record(1, b"\0"))) == {"title": ""}
  assert parse_now_playing(record(1, b"")) == {}
  assert parse_now_playing(b"") == {}


def test_unknown_duration_is_none():
  assert parse_now_playing(record(0, record(4, bytes(4)))) == {"durationMs": None}


@pytest.mark.parametrize("status, name", [(0, ""), (1, "playing"), (2, "paused"), (3, "playing"), (4, "playing")])
def test_status(status, name):
  assert parse_now_playing(record(1, record(0, bytes([status])))) == {"status": name}


def test_unknown_ids_and_statuses_are_ignored():
  known = record(1, record(99, b"?") + record(0, b"\x09") + record(1, b"\x05"))
  assert parse_now_playing(record(7, b"not a list") + known) == {"elapsedMs": 5}


@pytest.mark.parametrize("bad", [
  b"\0", b"\0\x04\0", record(1, b"\0\x03\0\0"), b"\0\0\0\0", b"\0\x09\0\0", record(1, record(0, b"")),
  record(1, record(1, bytes(9))), record(0, record(1, b"no end")), record(0, record(1, b"a\0b\0")),
  record(0, record(1, b"\xff\0")), record(0, record(4, b"")),
])
def test_malformed_payload_yields_nothing_even_after_good_records(bad):
  good = record(1, record(1, b"\x05"))
  assert parse_now_playing(good) == {"elapsedMs": 5}
  assert parse_now_playing(good + bad) == {}


def test_every_truncation_of_the_vector_is_safe():
  for size in range(len(VECTOR)):
    assert parse_now_playing(VECTOR[:size]) in ({}, {"title": "Song", "artist": "Band", "durationMs": 215000})


def test_random_bytes_are_safe():
  generator = random.Random(1)
  for _ in range(3000):
    damaged = bytearray(VECTOR)
    damaged[generator.randrange(len(damaged))] = generator.randrange(256)
    parse_now_playing(bytes(damaged))
    parse_now_playing(generator.randbytes(generator.randrange(40)))


def test_updates_captured_from_an_iphone():
  item = bytes.fromhex("001000015761697420666f72204d65000008000400033359000a0006416c62756d000009000c42616e6400")
  playback = bytes.fromhex("000500000100080001000015b3")
  assert parse_now_playing(record(0, item) + record(1, playback)) == {
    "title": "Wait for Me", "durationMs": 209753, "album": "Album", "artist": "Band", "status": "playing", "elapsedMs": 5555}
  nothing_playing = bytes.fromhex("0005000100000800040000000000050006000005000c00")
  assert parse_now_playing(record(0, nothing_playing)) == {"title": "", "durationMs": None, "album": "", "artist": ""}
