"""Accessory authentication: prove possession of the certificate the host's signer holds."""

from hashlib import sha1, sha256
from typing import Protocol

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers import Cipher
from cryptography.hazmat.primitives.ciphers.algorithms import AES128
from cryptography.hazmat.primitives.ciphers.modes import CTR

from .errors import ProtocolError, SignerError
from .primitives import KEY_SIZE, agree

REQUEST_VERSION = 1
AES_BLOCK = 16
MAX_SIGNER_OUTPUT = 65536


class Signer(Protocol):
  @property
  def certificate(self) -> bytes: ...

  def sign(self, digest: bytes) -> bytes: ...


def answer_challenge(request: bytes, signer: Signer) -> bytes:
  """Build the reply to one authentication request."""
  if len(request) != 1 + KEY_SIZE or request[0] != REQUEST_VERSION:
    raise ProtocolError("malformed authentication request")
  phone_key = request[1:]
  private_key = X25519PrivateKey.generate()
  our_key = private_key.public_key().public_bytes_raw()
  # Agreeing first means an unusable phone key never reaches the signer, which may be slow hardware.
  key, iv = _cipher_parameters(agree(private_key, phone_key))

  certificate, signature = _use_signer(signer, sha256(our_key + phone_key).digest())
  encryptor = Cipher(AES128(key), CTR(iv)).encryptor()
  encrypted_signature = encryptor.update(signature) + encryptor.finalize()
  return our_key + _length_prefixed(certificate) + _length_prefixed(encrypted_signature)


def _cipher_parameters(shared_secret: bytes) -> tuple[bytes, bytes]:
  # SHA-1 is what the protocol prescribes; it only spreads an already strong secret.
  key = sha1(b"AES-KEY" + shared_secret).digest()[:AES_BLOCK]
  iv = sha1(b"AES-IV" + shared_secret).digest()[:AES_BLOCK]
  return key, iv


def _use_signer(signer: Signer, digest: bytes) -> tuple[bytes, bytes]:
  try:
    certificate, signature = signer.certificate, signer.sign(digest)
  except Exception as error:
    # The original text comes from host hardware or files, so only its type is passed on.
    raise SignerError(f"signer raised {type(error).__name__}") from None
  for output in (certificate, signature):
    if not isinstance(output, bytes) or not 0 < len(output) <= MAX_SIGNER_OUTPUT:
      raise SignerError("signer returned an unusable value")
  return certificate, signature


def _length_prefixed(value: bytes) -> bytes:
  return len(value).to_bytes(4) + value
