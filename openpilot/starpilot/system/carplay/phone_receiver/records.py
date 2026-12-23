"""Stream keys and length-framed ChaCha20-Poly1305 records."""

import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from openpilot.starpilot.system.carplay.phone_pairing.primitives import derive_key

from .errors import ProtocolError

TAG_SIZE = 16
MAX_RECORD = 16384


def media_key(shared_secret: bytes, stream_id: int) -> bytes:
  # The phone may write the ID as a signed number, but the salt always uses its unsigned form.
  return derive_key(shared_secret, f"DataStream-Salt{stream_id % 2**64}", "DataStream-Output-Encryption-Key")


class Opener:
  """Decrypts one direction of messages numbered from zero."""

  def __init__(self, key: bytes) -> None:
    self._cipher = ChaCha20Poly1305(key)
    self._count = 0

  def open(self, sealed: bytes | memoryview, associated: bytes | memoryview) -> bytes:
    nonce = struct.pack("<4xQ", self._count)
    self._count += 1
    try:
      return self._cipher.decrypt(nonce, sealed, associated)
    except InvalidTag:
      raise ProtocolError("authentication failed") from None


class RecordReader:
  """Turns arbitrary chunks of an encrypted byte stream back into plaintext."""

  def __init__(self, key: bytes) -> None:
    self._opener = Opener(key)
    self._buffer = bytearray()

  def feed(self, data: bytes) -> bytes:
    self._buffer += data
    plain = bytearray()
    while len(self._buffer) >= 2:
      prefix = bytes(self._buffer[:2])
      length = int.from_bytes(prefix, "little")
      if length > MAX_RECORD:
        raise ProtocolError("record too large")
      end = 2 + length + TAG_SIZE
      if len(self._buffer) < end:
        break
      plain += self._opener.open(bytes(self._buffer[2:end]), prefix)
      del self._buffer[:end]
    return bytes(plain)


class RecordWriter:
  def __init__(self, key: bytes) -> None:
    self._cipher = ChaCha20Poly1305(key)
    self._count = 0

  def seal(self, data: bytes) -> bytes:
    sealed = bytearray()
    for start in range(0, len(data), MAX_RECORD):
      chunk = data[start:start + MAX_RECORD]
      prefix = len(chunk).to_bytes(2, "little")
      sealed += prefix + self._cipher.encrypt(struct.pack("<4xQ", self._count), chunk, prefix)
      self._count += 1
    return bytes(sealed)
