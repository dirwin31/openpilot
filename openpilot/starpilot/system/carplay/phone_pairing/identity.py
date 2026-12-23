"""Who we are to the phone, and what a phone may call itself."""

from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .errors import ProtocolError

MAX_IDENTIFIER = 128


@dataclass(frozen=True)
class AccessoryIdentity:
  """Our long-term identity. Phones remember it, so the host must keep it across restarts."""

  identifier: str
  signing_key: Ed25519PrivateKey

  def __post_init__(self) -> None:
    if not 0 < len(self.identifier.encode()) <= MAX_IDENTIFIER:
      raise ValueError(f"identifier must be 1 to {MAX_IDENTIFIER} bytes")

  @property
  def public_key(self) -> bytes:
    return self.signing_key.public_key().public_bytes_raw()


def parse_phone_identifier(raw: bytes) -> str:
  if not 0 < len(raw) <= MAX_IDENTIFIER:
    raise ProtocolError("phone identifier has a bad length")
  try:
    return raw.decode()
  except UnicodeDecodeError:
    raise ProtocolError("phone identifier is not UTF-8") from None
