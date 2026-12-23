import plistlib

import pytest

from openpilot.starpilot.system.carplay.phone_receiver import wire
from openpilot.starpilot.system.carplay.phone_receiver.errors import ProtocolError, Refused


def parse(data: bytes):
  parser = wire.MessageParser()
  parser.feed(data)
  return parser.next()


def test_split_and_pipelined_messages():
  stream = (b"GET /info?x=1 HTTP/1.1\r\nX-Any:  a b \r\n\r\n" + b"POST rtsp://car/pair-verify RTSP/1.0\r\ncseq: 7\r\ncontent-length: 5\r\n\r\nhello"
            + b"RTSP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nhi" + b"RTSP/1.0 204\r\n\r\ntail")
  for step in (1, 3, len(stream)):
    parser, found = wire.MessageParser(), []
    for start in range(0, len(stream), step):
      parser.feed(stream[start:start + step])
      while message := parser.next():
        found.append(message)
    info, verify, ok, bare = found
    assert (info.method, info.action, info.version, info.headers["x-any"]) == ("GET", "info", "HTTP/1.1", "a b")
    assert (verify.action, verify.headers["cseq"], verify.body) == ("pair-verify", "7", b"hello")
    assert (ok.status, ok.body, bare.status) == (200, b"hi", 204)
    assert parser.take_rest() == b"tail"


@pytest.mark.parametrize("head", [
  b"nonsense", b"GET /a", b"GET /a RTSP/2.0", b"get /a RTSP/1.0", b"GET /a b RTSP/1.0", b"",
  b"GET /a RTSP/1.0\r\nNoColon", b"GET /a RTSP/1.0\r\n: x", b"GET /a RTSP/1.0\r\nA: x\ny", b"GET /a RTSP/1.0\r\nA : x",
  *(b"GET /a RTSP/1.0\r\nContent-Length: " + value for value in (b"-1", b"+5", b"1_0", b"0x10", b"", b"\xb2", b"1048577", b"9" * 40)),
  b"GET /a RTSP/1.0\r\nContent-Length: 1\r\ncontent-length: 1", b"GET /a RTSP/1.0\r\nTransfer-Encoding: chunked",
  b"GET /a RTSP/1.0\r\nCSeq: 1 2", b"GET /a RTSP/1.0\r\nCSeq: 1\r\nCSeq: 2",
  b"GET /a RTSP/1.0" + b"\r\nA: b" * 65,
])
def test_malformed_heads(head):
  with pytest.raises(ProtocolError):
    parse(head + b"\r\n\r\n")


def test_endless_head():
  with pytest.raises(ProtocolError):
    parse(b"GET /a RTSP/1.0\r\nA: " + b"b" * wire.MAX_HEAD)


def test_plist_round_trip():
  value = {"a": [1, True, b"x", {"b": "c"}], "big": 2**64 - 1, "negative": -5}
  assert wire.load_plist(wire.dump_plist(value)) == value


def raw_plist(*objects: bytes) -> bytes:
  """A binary plist from hand-made objects, with one-byte references and offsets."""
  body, offsets = b"bplist00", []
  for item in objects:
    offsets.append(len(body))
    body += item
  return body + bytes(offsets) + bytes(6) + bytes([1, 1]) + len(objects).to_bytes(8, "big") + bytes(8) + len(body).to_bytes(8, "big")


def nested(depth: int) -> dict:
  value: dict = {}
  for _ in range(depth):
    value = {"a": value}
  return value


@pytest.mark.parametrize("body", [
  b"", b"bplist00", b"junk" * 20,
  plistlib.dumps({"a": 1}),  # XML
  wire.dump_plist({"a": 1})[:-3],
  plistlib.dumps([1], fmt=plistlib.FMT_BINARY),
  wire.dump_plist(nested(40)),
  wire.dump_plist({"a": [0] * wire.MAX_PLIST_NODES}),
  raw_plist(b"\xd1\x01\x00", b"\x51a"),  # a dictionary that contains itself
  raw_plist(b"\xd1\x01\x02", b"\x51a", *(bytes([0xA2, i, i]) for i in range(3, 30)), b"\xa0"),  # 2**27 leaves in 100 bytes
  raw_plist(b"\xd1\x01\x01", b"\x10\x05"),  # integer key
])
def test_hostile_plists(body):
  with pytest.raises(Refused):
    wire.load_plist(body)


def test_raw_plist_helper_builds_valid_files():
  assert wire.load_plist(raw_plist(b"\xd1\x01\x02", b"\x51a", b"\x10\x05")) == {"a": 5}


def test_integer_rejects_lookalikes():
  assert wire.integer({"n": 5}, "n", 0, 5) == 5
  for value in (True, 5.0, "5", 6, -1, None):
    with pytest.raises(Refused):
      wire.integer({"n": value}, "n", 0, 5)
