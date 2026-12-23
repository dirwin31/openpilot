import hashlib

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from openpilot.starpilot.system.carplay.phone_pairing import ProtocolError, SignerError, answer_challenge
from openpilot.starpilot.system.carplay.phone_pairing.accessory_auth import _cipher_parameters


class FakeSigner:
  def __init__(self, certificate=b"certificate" * 90, signature=b"s" * 128) -> None:
    self.certificate, self.signature, self.digests = certificate, signature, []

  def sign(self, digest: bytes) -> bytes:
    self.digests.append(digest)
    if isinstance(self.signature, Exception):
      raise self.signature
    return self.signature


def test_key_and_iv_vectors():
  key, iv = _cipher_parameters(bytes(range(32)))
  assert key.hex() == "8aff92634f0a103a75aa5dc3d24438c0"
  assert iv.hex() == "95f4f8637bdaaf2d1042c9281b541d24"


def test_phone_can_read_the_reply():
  phone, signer = X25519PrivateKey.generate(), FakeSigner()
  phone_key = phone.public_key().public_bytes_raw()
  reply = answer_challenge(b"\x01" + phone_key, signer)

  our_key, rest = reply[:32], reply[32:]
  size = int.from_bytes(rest[:4])
  certificate, rest = rest[4:4 + size], rest[4 + size:]
  assert certificate == signer.certificate
  assert int.from_bytes(rest[:4]) == len(rest) - 4 == 128
  shared = phone.exchange(X25519PublicKey.from_public_bytes(our_key))
  key, iv = (hashlib.sha1(name + shared).digest()[:16] for name in (b"AES-KEY", b"AES-IV"))
  decryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
  assert decryptor.update(rest[4:]) + decryptor.finalize() == signer.signature
  assert signer.digests == [hashlib.sha256(our_key + phone_key).digest()]


def test_each_reply_uses_a_new_key():
  request = b"\x01" + X25519PrivateKey.generate().public_key().public_bytes_raw()
  assert answer_challenge(request, FakeSigner())[:32] != answer_challenge(request, FakeSigner())[:32]


@pytest.mark.parametrize("request_body", [
  b"",
  b"\x01",
  b"\x01" + b"\x09" * 31,
  b"\x01" + b"\x09" * 33,
  b"\x02" + b"\x09" * 32,
  # Low-order points: zero, one, and a point of order 8.
  b"\x01" + bytes(32),
  b"\x01\x01" + bytes(31),
  b"\x01" + bytes.fromhex("e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"),
])
def test_bad_requests_never_reach_the_signer(request_body):
  signer = FakeSigner()
  with pytest.raises(ProtocolError):
    answer_challenge(request_body, signer)
  assert signer.digests == []


@pytest.mark.parametrize("signer", [
  FakeSigner(certificate=b""),
  FakeSigner(certificate="text"),
  FakeSigner(signature=b""),
  FakeSigner(signature=None),
  FakeSigner(signature=bytes(70000)),
])
def test_unusable_signer_output(signer):
  with pytest.raises(SignerError):
    answer_challenge(b"\x01\x09" + bytes(31), signer)


def test_signer_exception_text_is_withheld():
  with pytest.raises(SignerError, match="RuntimeError") as caught:
    answer_challenge(b"\x01\x09" + bytes(31), FakeSigner(signature=RuntimeError("/private/path")))
  assert "/private/path" not in str(caught.value)
  assert caught.value.__suppress_context__
