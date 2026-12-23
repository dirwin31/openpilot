"""The two long-lived identities: who the receiver is, and its accessory certificate."""

import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed, decode_dss_signature
from cryptography.hazmat.primitives.serialization import pkcs7

from .private_files import DamagedError, IdentityError, create_once, locked_directory, read_bounded

log = logging.getLogger(__name__)

KEY_FILE = "identity.pk8"
CERTIFICATE_FILE = "certificate.p7b"

_RECEIVER_FILE_LIMIT = 4096
_ACCESSORY_FILE_LIMIT = 16 * 1024

_UUID = re.compile(r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
_KEY_HEX = re.compile(r"[0-9A-Fa-f]{64}")


@dataclass(frozen=True)
class ReceiverIdentity:
  pairing_id: str = field(repr=False)
  private_key: Ed25519PrivateKey = field(repr=False)

  @property
  def public_key(self) -> bytes:
    return self.private_key.public_key().public_bytes_raw()

  @property
  def receiver_id(self) -> str:
    """MAC-style name. Phones remember it, so the derivation must never change."""
    octets = bytearray(hashlib.sha256(self.public_key).digest()[:6])
    octets[0] = octets[0] & 0b11111100 | 0b10
    return octets.hex(":").upper()

  @classmethod
  def load_or_create(cls, path: Path) -> "ReceiverIdentity":
    """Reads the identity, or makes a new one if it is missing or damaged; raises IdentityError if it cannot be read or saved."""
    try:
      return cls._read(path)
    except (FileNotFoundError, DamagedError):
      pass
    try:
      with locked_directory(path.parent):
        # Look again: another process may have repaired the file while this one waited.
        try:
          return cls._read(path)
        except FileNotFoundError:
          pass
        except DamagedError:
          os.replace(path, path.with_name(path.name + ".damaged"))
          log.warning("The receiver identity was damaged and is being replaced; phones must pair again")
        fresh = cls(str(uuid.uuid4()).upper(), Ed25519PrivateKey.generate())
        text = json.dumps({"pairing_id": fresh.pairing_id, "private": fresh.private_key.private_bytes_raw().hex()})
        return fresh if create_once(path, text.encode()) else cls._read(path)
    except OSError:
      raise IdentityError("The receiver identity cannot be saved.") from None

  @classmethod
  def _read(cls, path: Path) -> "ReceiverIdentity":
    data = read_bounded(path, _RECEIVER_FILE_LIMIT, "receiver identity", make_private=True)
    try:
      content = json.loads(data)
    except (ValueError, RecursionError):
      content = None
    if isinstance(content, dict):
      pairing_id, private = content.get("pairing_id"), content.get("private")
      if (isinstance(pairing_id, str) and _UUID.fullmatch(pairing_id)
          and isinstance(private, str) and _KEY_HEX.fullmatch(private)):
        return cls(pairing_id.upper(), Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private)))
    raise DamagedError("The receiver identity is damaged.")


@dataclass(frozen=True)
class AccessoryIdentity:
  certificate: bytes = field(repr=False)  # the PKCS#7 file, byte for byte
  _key: ec.EllipticCurvePrivateKey = field(repr=False)

  @classmethod
  def load(cls, directory: Path) -> "AccessoryIdentity":
    try:
      key = read_bounded(directory / KEY_FILE, _ACCESSORY_FILE_LIMIT, "accessory key")
      certificate = read_bounded(directory / CERTIFICATE_FILE, _ACCESSORY_FILE_LIMIT, "accessory certificate")
    except FileNotFoundError:
      raise IdentityError("The accessory key or certificate is missing.") from None
    return cls.from_bytes(key, certificate)

  @classmethod
  def from_bytes(cls, key: bytes, certificate: bytes) -> "AccessoryIdentity":
    """Checks the contents of the two files, which need not be installed yet."""
    if len(key) > _ACCESSORY_FILE_LIMIT:
      raise IdentityError("The accessory key is too large.")
    if len(certificate) > _ACCESSORY_FILE_LIMIT:
      raise IdentityError("The accessory certificate is too large.")

    try:
      private_key = serialization.load_der_private_key(key, password=None)
    except Exception:  # the library's own errors share no narrower base
      raise IdentityError("The accessory key is not usable.") from None
    if not isinstance(private_key, ec.EllipticCurvePrivateKey) or not isinstance(private_key.curve, ec.SECP256R1):
      raise IdentityError("The accessory key is not a P-256 key.")

    try:
      public_keys = [c.public_key() for c in pkcs7.load_der_pkcs7_certificates(certificate)]
    except Exception:
      raise IdentityError("The accessory certificate is not usable.") from None
    if len(public_keys) != 1:
      raise IdentityError("The accessory certificate file must hold exactly one certificate.")
    if public_keys[0] != private_key.public_key():
      raise IdentityError("The accessory key and certificate do not belong together.")
    return cls(bytes(certificate), private_key)

  def sign(self, digest: bytes) -> bytes:
    """Signs a 32-byte digest; returns r then s, each 32 bytes big-endian."""
    if len(digest) != 32:
      raise ValueError("a 32-byte digest is required")
    r, s = decode_dss_signature(self._key.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256()))))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")
