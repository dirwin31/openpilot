"""The encrypted RTP datagram format, and the per-stream keys that protect it."""

import itertools
import struct
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from openpilot.starpilot.system.carplay.phone_pairing.primitives import derive_key

FROM_PHONE = "DataStream-Output-Encryption-Key"
TO_PHONE = "DataStream-Input-Encryption-Key"

PLAIN_RTP = 0x80  # version 2; no padding, extension or CSRC list
VERSION_MASK = 0xC0
PADDING_FLAG = 0x20
EXTENSION_FLAG = 0x10
CSRC_COUNT_MASK = 0x0F
WORD = 4
RTP_HEADER = struct.Struct(">BBHII")
COUNTER_SIZE = 8
TAG_SIZE = 16
NONCE_PREFIX = bytes(4)


class BadPacket(Exception):
  """The datagram is malformed or fails authentication."""


def unsigned_id(connection_id: int) -> int:
  return connection_id % 2**64


def stream_key(shared_secret: bytes, connection_id: int, direction: str) -> bytes:
  return derive_key(shared_secret, f"DataStream-Salt{unsigned_id(connection_id)}", direction)


@dataclass(frozen=True)
class RtpPacket:
  payload_type: int
  sequence: int
  timestamp: int
  ssrc: int
  body: bytes = field(repr=False)


class PacketOpener:
  def __init__(self, key: bytes):
    self._cipher = ChaCha20Poly1305(key)

  def open(self, datagram: bytes) -> RtpPacket:
    if len(datagram) < RTP_HEADER.size + TAG_SIZE + COUNTER_SIZE:
      raise BadPacket("too short")
    first, second, sequence, timestamp, ssrc = RTP_HEADER.unpack_from(datagram)
    if first & VERSION_MASK != PLAIN_RTP:
      raise BadPacket("not RTP version 2")
    body = self._decrypt(datagram, _payload_offset(datagram))
    if first & PADDING_FLAG:
      body = _without_padding(body)
    return RtpPacket(second & 0x7F, sequence, timestamp, ssrc, body)

  def _decrypt(self, datagram: bytes, offset: int) -> bytes:
    nonce = NONCE_PREFIX + datagram[-COUNTER_SIZE:]
    # The header flags are not authenticated and may be wrong, but only the true start of the ciphertext passes the tag.
    for start in dict.fromkeys((offset, RTP_HEADER.size)):
      try:
        return self._cipher.decrypt(nonce, datagram[start:-COUNTER_SIZE], datagram[4:RTP_HEADER.size])
      except InvalidTag:
        pass
    raise BadPacket("not authentic")


def _payload_offset(datagram: bytes) -> int:
  """Where RFC 3550 puts the payload, after any CSRC list and header extension."""
  offset = RTP_HEADER.size + (datagram[0] & CSRC_COUNT_MASK) * WORD
  if datagram[0] & EXTENSION_FLAG:
    offset += WORD + int.from_bytes(datagram[offset + 2:offset + WORD], "big") * WORD
  return offset


def _without_padding(body: bytes) -> bytes:
  """The last byte of RTP padding counts the padding, itself included. An impossible count means there is none."""
  count = body[-1] if body else 0
  return body[:-count] if 0 < count <= len(body) else body


class PacketSealer:
  """Encrypts packets under one key. Everything sending with that key must share one sealer."""

  def __init__(self, key: bytes, first_counter: int = 0):
    self._cipher = ChaCha20Poly1305(key)
    # next() on itertools.count is a single C call, so concurrent senders cannot draw the same value.
    self._counters = itertools.count(first_counter)

  def seal(self, packet: RtpPacket) -> bytes:
    header = RTP_HEADER.pack(PLAIN_RTP, packet.payload_type, packet.sequence, packet.timestamp, packet.ssrc)
    counter = next(self._counters).to_bytes(COUNTER_SIZE, "little")
    return header + self._cipher.encrypt(NONCE_PREFIX + counter, packet.body, header[4:]) + counter
