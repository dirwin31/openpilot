"""A phone written from the spec alone. It deliberately imports nothing from phone_pairing."""

import hashlib
import hmac
import secrets

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305


def _pi_scaled(bits: int) -> int:
  """floor(pi * 2**bits), by Machin's formula."""
  guard = 64

  def arctan_inverse(n: int) -> int:
    term = (1 << (bits + guard)) // n
    total, divisor, sign = term, 3, -1
    while term:
      term //= n * n
      total += sign * (term // divisor)
      divisor, sign = divisor + 2, -sign
    return total

  return (4 * (4 * arctan_inverse(5) - arctan_inverse(239))) >> guard


# RFC 3526 defines the 3072-bit prime (which RFC 5054 reuses) by this formula.
N = 2**3072 - 2**3008 - 1 + 2**64 * (_pi_scaled(2942) + 1690314)
G = 5


def sha(*parts: bytes) -> bytes:
  return hashlib.sha512(b"".join(parts)).digest()


def number(data: bytes) -> int:
  return int.from_bytes(data, "big")


def pad(value: int) -> bytes:
  return value.to_bytes(384, "big")


def hkdf(secret: bytes, salt: str, info: str) -> bytes:
  extracted = hmac.new(salt.encode(), secret, "sha512").digest()
  return hmac.new(extracted, info.encode() + b"\x01", "sha512").digest()[:32]


def nonce(text: str) -> bytes:
  return bytes(4) + text.encode()


def pack(*items: tuple[int, bytes]) -> bytes:
  out = b""
  for kind, value in items:
    while len(value) > 255:
      out += bytes([kind, 255]) + value[:255]
      value = value[255:]
    out += bytes([kind, len(value)]) + value
  return out


def unpack(data: bytes) -> dict[int, bytes]:
  found: dict[int, bytes] = {}
  while data:
    kind, length = data[0], data[1]
    found[kind] = found.get(kind, b"") + data[2:2 + length]
    data = data[2 + length:]
  return found


class SrpClient:
  def __init__(self, username: str, password: str, secret: int | None = None) -> None:
    self.username, self.password = username.encode(), password.encode()
    self.a = secret or secrets.randbits(256)
    self.A = pad(pow(G, self.a, N))

  def answer(self, salt: bytes, server_key: bytes) -> bytes:
    k = number(sha(pad(N), pad(G)))
    x = number(sha(salt, sha(self.username + b":" + self.password)))
    self.u = number(sha(self.A, server_key))
    base = (number(server_key) - k * pow(G, x, N)) % N
    self.S = pow(base, self.a + self.u * x, N)
    self.K = sha(pad(self.S).lstrip(bytes(1)))
    mixed = bytes(p ^ q for p, q in zip(sha(pad(N)), sha(bytes([G])), strict=True))
    proof = sha(mixed, sha(self.username), salt, self.A, server_key, self.K)
    self.expected_server_proof = sha(self.A, proof, self.K)
    return proof


class Phone:
  """Builds each request and checks each reply. `send` is any bytes-to-bytes callable."""

  def __init__(self, identifier: str = "7C9D1C3E-6E0A-4E0B-9B7E-000000000001") -> None:
    self.identifier = identifier.encode()
    self.key = Ed25519PrivateKey.generate()
    self.public = self.key.public_key().public_bytes_raw()
    self.accessory: tuple[bytes, bytes] | None = None

  # First pairing

  def setup_proof(self, reply: bytes, code: str = "3939") -> bytes:
    """Consume M2 and build M3."""
    fields = unpack(reply)
    assert fields[6] == b"\x02" and len(fields[2]) == 16 and len(fields[3]) == 384
    self.srp = SrpClient("Pair-Setup", code)
    proof = self.srp.answer(fields[2], fields[3])
    return pack((6, b"\x03"), (3, self.srp.A), (4, proof))

  def setup_exchange(self, reply: bytes, **replacements: bytes) -> bytes:
    """Consume M4 and build M5, with optional tampering."""
    assert unpack(reply) == {6: b"\x04", 4: self.srp.expected_server_proof}
    self.setup_key = hkdf(self.srp.K, "Pair-Setup-Encrypt-Salt", "Pair-Setup-Encrypt-Info")
    x = hkdf(self.srp.K, "Pair-Setup-Controller-Sign-Salt", "Pair-Setup-Controller-Sign-Info")
    identifier = replacements.get("identifier", self.identifier)
    public = replacements.get("public", self.public)
    signature = replacements.get("signature", self.key.sign(x + identifier + public))
    sent_identifier = replacements.get("swapped_identifier", identifier)
    inner = pack((1, sent_identifier), (3, public), (10, signature))
    sealed = ChaCha20Poly1305(self.setup_key).encrypt(nonce("PS-Msg05"), inner, None)
    return pack((6, b"\x05"), (5, sealed))

  def setup_finish(self, reply: bytes) -> None:
    fields = unpack(reply)
    assert fields[6] == b"\x06" and set(fields) == {5, 6}
    inner = unpack(ChaCha20Poly1305(self.setup_key).decrypt(nonce("PS-Msg06"), fields[5], None))
    y = hkdf(self.srp.K, "Pair-Setup-Accessory-Sign-Salt", "Pair-Setup-Accessory-Sign-Info")
    Ed25519PublicKey.from_public_bytes(inner[3]).verify(inner[10], y + inner[1] + inner[3])
    self.accessory = inner[1], inner[3]

  def pair(self, send) -> None:
    # The extra items are ones the public HomeKit specification allows and the accessory must tolerate.
    reply = send(pack((0, bytes(1)), (6, b"\x01"), (0x13, b"\x10")))
    reply = send(self.setup_proof(reply))
    self.setup_finish(send(self.setup_exchange(reply)))

  # Reconnection

  def verify_start(self) -> bytes:
    self.ephemeral = X25519PrivateKey.generate()
    self.ephemeral_public = self.ephemeral.public_key().public_bytes_raw()
    return pack((6, b"\x01"), (3, self.ephemeral_public))

  def verify_finish(self, reply: bytes, **replacements: bytes) -> bytes:
    """Consume M2, authenticate the accessory, and build M3."""
    fields = unpack(reply)
    assert fields[6] == b"\x02" and set(fields) == {3, 5, 6}
    self.shared = self.ephemeral.exchange(X25519PublicKey.from_public_bytes(fields[3]))
    self.verify_key = hkdf(self.shared, "Pair-Verify-Encrypt-Salt", "Pair-Verify-Encrypt-Info")
    inner = unpack(ChaCha20Poly1305(self.verify_key).decrypt(nonce("PV-Msg02"), fields[5], None))
    if self.accessory is not None:
      assert inner[1] == self.accessory[0]
      Ed25519PublicKey.from_public_bytes(self.accessory[1]).verify(inner[10], fields[3] + inner[1] + self.ephemeral_public)
    signature = replacements.get("signature", self.key.sign(self.ephemeral_public + self.identifier + fields[3]))
    inner_reply = pack((1, self.identifier), (10, signature))
    sealed = ChaCha20Poly1305(self.verify_key).encrypt(nonce("PV-Msg03"), inner_reply, None)
    return pack((6, b"\x03"), (5, sealed))

  def reconnect(self, send) -> None:
    reply = send(self.verify_start())
    assert send(self.verify_finish(reply)) == pack((6, b"\x04"))
    self.write_key = hkdf(self.shared, "Control-Salt", "Control-Write-Encryption-Key")
    self.read_key = hkdf(self.shared, "Control-Salt", "Control-Read-Encryption-Key")
