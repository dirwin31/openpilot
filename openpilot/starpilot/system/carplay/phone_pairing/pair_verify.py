"""Reconnection: a paired phone and the accessory authenticate a fresh X25519 agreement."""

from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from . import tlv8
from .errors import ProtocolError
from .exchange import Conversation, Exchange
from .identity import AccessoryIdentity, parse_phone_identifier
from .primitives import KEY_SIZE, SIGNATURE_SIZE, agree, check_signature, derive_key, seal, unseal
from .store import PairedPhones
from .tlv8 import Fields, Tag


@dataclass(frozen=True)
class Session:
  """What a verified connection needs. Secrets are kept out of the repr so it can be logged."""

  phone_identifier: str = field(repr=False)
  shared_secret: bytes = field(repr=False)
  from_phone_key: bytes = field(repr=False)
  to_phone_key: bytes = field(repr=False)

  @classmethod
  def derive(cls, phone_identifier: str, shared_secret: bytes) -> "Session":
    return cls(
      phone_identifier,
      shared_secret,
      from_phone_key=derive_key(shared_secret, "Control-Salt", "Control-Write-Encryption-Key"),
      to_phone_key=derive_key(shared_secret, "Control-Salt", "Control-Read-Encryption-Key"),
    )


class PairVerify(Exchange[Session]):
  """The outcome is the session. It is handed over once and not kept here."""

  _name = "pair-verify"

  def __init__(self, identity: AccessoryIdentity, phones: PairedPhones) -> None:
    super().__init__()
    self._identity = identity
    self._phones = phones

  def _converse(self, request: Fields) -> Conversation[Session]:
    phone_key = request.get(Tag.PUBLIC_KEY, size=KEY_SIZE)
    private_key = X25519PrivateKey.generate()
    our_key = private_key.public_key().public_bytes_raw()
    shared_secret = agree(private_key, phone_key)
    encryption_key = derive_key(shared_secret, "Pair-Verify-Encrypt-Salt", "Pair-Verify-Encrypt-Info")

    our_identifier = self._identity.identifier.encode()
    credentials = tlv8.encode([
      (Tag.IDENTIFIER, our_identifier),
      (Tag.SIGNATURE, self._identity.signing_key.sign(our_key + our_identifier + phone_key)),
    ])
    request = yield [
      (Tag.PUBLIC_KEY, our_key),
      (Tag.ENCRYPTED_DATA, seal(encryption_key, "PV-Msg02", credentials)),
    ], None

    phone = Fields(unseal(encryption_key, "PV-Msg03", request.get(Tag.ENCRYPTED_DATA)))
    raw_identifier = phone.get(Tag.IDENTIFIER)
    signature = phone.get(Tag.SIGNATURE, size=SIGNATURE_SIZE)
    identifier = parse_phone_identifier(raw_identifier)
    long_term_key = self._phones.get(identifier)
    if long_term_key is None:
      raise ProtocolError("phone is not paired")
    check_signature(long_term_key, signature, phone_key + raw_identifier + our_key)
    yield [], Session.derive(identifier, shared_secret)
