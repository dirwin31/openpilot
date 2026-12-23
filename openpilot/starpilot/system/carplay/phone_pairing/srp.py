"""The accessory's half of SRP-6a, using the RFC 5054 3072-bit group and SHA-512."""

import hmac
import secrets
from hashlib import sha512

from .errors import ProtocolError

PRIME = int("""
  FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74
  020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437
  4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED
  EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05
  98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB
  9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B
  E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718
  3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33
  A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7
  ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864
  D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E2
  08E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF
""".replace("\n", "").replace(" ", ""), 16)
GENERATOR = 5
GROUP_SIZE = 384
SALT_SIZE = 16


def _hash(*parts: bytes) -> bytes:
  return sha512(b"".join(parts)).digest()


def _hash_int(*parts: bytes) -> int:
  return int.from_bytes(_hash(*parts))


def _pad(value: int) -> bytes:
  return value.to_bytes(GROUP_SIZE)


_MULTIPLIER = _hash_int(_pad(PRIME), _pad(GENERATOR))
_GROUP_HASH = bytes(n ^ g for n, g in zip(_hash(_pad(PRIME)), _hash(bytes([GENERATOR])), strict=True))


class SrpServer:
  """One SRP attempt. The salt and secret are random unless a test fixes them."""

  def __init__(self, username: str, password: str, *, salt: bytes | None = None, secret: int | None = None) -> None:
    self.salt = secrets.token_bytes(SALT_SIZE) if salt is None else salt
    self._username_hash = _hash(username.encode())
    self._secret = secrets.randbits(256) if secret is None else secret
    exponent = _hash_int(self.salt, _hash(f"{username}:{password}".encode()))
    self._verifier = pow(GENERATOR, exponent, PRIME)
    self.public_key = _pad((_MULTIPLIER * self._verifier + pow(GENERATOR, self._secret, PRIME)) % PRIME)

  def confirm(self, client_key: bytes, client_proof: bytes) -> tuple[bytes, bytes]:
    """Check the client's proof and return the session key and our own proof."""
    client_public = int.from_bytes(client_key)
    # Any multiple of the prime would force the shared secret to zero whatever the password.
    if not 0 < client_public < PRIME:
      raise ProtocolError("SRP public key out of range")
    padded_key = _pad(client_public)

    scrambler = _hash_int(padded_key, self.public_key)
    shared = pow(client_public * pow(self._verifier, scrambler, PRIME), self._secret, PRIME)
    session_key = _hash(shared.to_bytes((shared.bit_length() + 7) // 8))

    expected = _hash(_GROUP_HASH, self._username_hash, self.salt, padded_key, self.public_key, session_key)
    if not hmac.compare_digest(expected, client_proof):
      raise ProtocolError("SRP proof is wrong")
    return session_key, _hash(padded_key, expected, session_key)
