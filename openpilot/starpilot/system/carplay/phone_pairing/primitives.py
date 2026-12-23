"""Thin wrappers that give the cryptography package one failure type and one set of conventions."""

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.hashes import SHA512
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import ProtocolError

KEY_SIZE = 32
SIGNATURE_SIZE = 64


def derive_key(secret: bytes, salt: str, info: str) -> bytes:
  return HKDF(SHA512(), KEY_SIZE, salt.encode(), info.encode()).derive(secret)


def _nonce(label: str) -> bytes:
  return bytes(4) + label.encode("ascii")


def seal(key: bytes, label: str, plaintext: bytes) -> bytes:
  return ChaCha20Poly1305(key).encrypt(_nonce(label), plaintext, None)


def unseal(key: bytes, label: str, ciphertext: bytes) -> bytes:
  try:
    return ChaCha20Poly1305(key).decrypt(_nonce(label), ciphertext, None)
  except InvalidTag:
    raise ProtocolError("encrypted data is not authentic") from None


def check_signature(public_key: bytes, signature: bytes, message: bytes) -> None:
  try:
    Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
  except (InvalidSignature, ValueError):
    raise ProtocolError("signature is not valid") from None


def agree(private_key: X25519PrivateKey, peer_key: bytes) -> bytes:
  try:
    # exchange() raises ValueError when the result is all zero, i.e. for a low-order peer key.
    return private_key.exchange(X25519PublicKey.from_public_bytes(peer_key))
  except ValueError:
    raise ProtocolError("unusable X25519 public key") from None
