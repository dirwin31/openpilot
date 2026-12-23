"""Decoders for the phone's screen and data streams. No sockets here, only bytes in and values out."""

import enum
import struct
from collections.abc import Iterator
from dataclasses import dataclass

from .errors import ProtocolError
from .records import TAG_SIZE, Opener

SCREEN_HEADER = 128
MAX_SCREEN_BODY = 8 * 1024 * 1024
MAX_CODEC_BODY = 64 * 1024
DATA_HEADER = 32
MAX_DATA_MESSAGE = 1024 * 1024
START_CODE = b"\x00\x00\x00\x01"

_KIND_VIDEO, _KIND_CODEC = 0, 1


class Codec(enum.Enum):
  H264 = b"avcC"
  HEVC = b"hvcC"


@dataclass(frozen=True)
class CodecConfig:
  codec: Codec
  annex_b: bytes  # parameter sets, ready to put in front of a key frame
  record: bytes  # the original ISO/IEC 14496-15 decoder configuration record


class ScreenReader:
  """Yields a CodecConfig or the Annex B bytes of a frame for each useful packet."""

  def __init__(self, key: bytes) -> None:
    self._opener = Opener(key)
    self._buffer = bytearray()

  def feed(self, data: bytes) -> Iterator[CodecConfig | bytes]:
    self._buffer += data
    while len(self._buffer) >= SCREEN_HEADER:
      length, kind = struct.unpack_from("<IB", self._buffer)
      if length > (MAX_CODEC_BODY if kind == _KIND_CODEC else MAX_SCREEN_BODY):
        raise ProtocolError("screen packet too large")
      end = SCREEN_HEADER + length
      if len(self._buffer) < end:
        return
      item: CodecConfig | bytes | None = None
      # Read in place: a copy of every frame would cost about as much as decrypting it. The buffer cannot shrink until the views are gone.
      with memoryview(self._buffer) as packet, packet[:SCREEN_HEADER] as header, packet[SCREEN_HEADER:end] as body:
        if kind == _KIND_VIDEO and length >= TAG_SIZE:  # the phone does not count shorter ones
          item = to_annex_b(self._opener.open(body, header))
        elif kind == _KIND_CODEC:
          item = parse_codec_config(bytes(body))
      del self._buffer[:end]
      if item:
        yield item


def to_annex_b(sample: bytes) -> bytes | None:
  """Replace 4-byte NAL lengths with start codes; None if the lengths do not add up."""
  units, offset = [], 0
  while offset < len(sample):
    unit = _take(sample, offset, 4)
    if unit is None:
      return None
    offset += 4 + len(unit)
    if unit:
      units.append(unit)
  return _join(units)


def parse_codec_config(body: bytes) -> CodecConfig | None:
  """Read an avcC or hvcC box, alone or inside a larger sample description, or a bare avcC record."""
  # No box can start with 1 here, as its length would be over 16 MiB. The NAL types (7 SPS, 8 PPS) tell avcC from hvcC.
  if body[:1] == b"\x01":
    units = _avc_units(body)
    if units and all(unit[0] & 0x1F in (7, 8) for unit in units):
      return CodecConfig(Codec.H264, _join(units), body)
    return None
  for codec, parse in ((Codec.H264, _avc_units), (Codec.HEVC, _hevc_units)):
    name_at = body.find(codec.value, 4)
    while name_at >= 0:
      size = int.from_bytes(body[name_at - 4:name_at], "big")
      if 8 < size <= len(body) - (name_at - 4):
        record = body[name_at + 4:name_at - 4 + size]
        if units := parse(record):
          return CodecConfig(codec, _join(units), record)
      name_at = body.find(codec.value, name_at + 1)
  return None


def _join(units: list[bytes]) -> bytes:
  return b"".join(START_CODE + unit for unit in units)


def _take(data: bytes, offset: int, prefix: int) -> bytes | None:
  """The length-prefixed unit at offset, or None if it is cut short."""
  start = offset + prefix
  if start > len(data):
    return None
  end = start + int.from_bytes(data[offset:start], "big")
  return data[start:end] if end <= len(data) else None


def _take_units(record: bytes, offset: int, count: int) -> tuple[list[bytes], int] | None:
  units = []
  for _ in range(count):
    unit = _take(record, offset, 2)
    if not unit:
      return None
    units.append(unit)
    offset += 2 + len(unit)
  return units, offset


def _avc_units(record: bytes) -> list[bytes] | None:
  # AVCDecoderConfigurationRecord: version, profile, compatibility, level, length size, then SPS and PPS lists.
  if len(record) < 7 or record[0] != 1:
    return None
  sequence = _take_units(record, 6, record[5] & 0x1F)
  if sequence is None or not sequence[0] or sequence[1] >= len(record):
    return None
  picture = _take_units(record, sequence[1] + 1, record[sequence[1]])
  if picture is None or not picture[0]:
    return None
  return sequence[0] + picture[0]


def _hevc_units(record: bytes) -> list[bytes] | None:
  # HEVCDecoderConfigurationRecord: 22 fixed bytes, an array count, then typed arrays of NAL units.
  if len(record) < 23 or record[0] != 1:
    return None
  units: list[bytes] = []
  offset = 23
  for _ in range(record[22]):
    if offset + 3 > len(record):
      return None
    array = _take_units(record, offset + 3, int.from_bytes(record[offset + 1:offset + 3], "big"))
    if array is None:
      return None
    units += array[0]
    offset = array[1]
  return units


class DataReader:
  """Yields the iAP2 bytes of each wanted message in a decrypted data stream."""

  def __init__(self) -> None:
    self._buffer = bytearray()

  def feed(self, data: bytes) -> Iterator[bytes]:
    self._buffer += data
    while len(self._buffer) >= DATA_HEADER:
      total = int.from_bytes(self._buffer[:4], "big")
      if not DATA_HEADER <= total <= MAX_DATA_MESSAGE:
        raise ProtocolError("bad data message length")
      if len(self._buffer) < total:
        return
      wanted = self._buffer[16:20] == b"comm"
      payload = bytes(self._buffer[DATA_HEADER:total])
      del self._buffer[:total]
      if wanted and payload:
        yield payload
