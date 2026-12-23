"""First pairing: prove the setup code with SRP, then swap long-term Ed25519 keys."""

from . import tlv8
from .exchange import Conversation, Exchange
from .identity import AccessoryIdentity, parse_phone_identifier
from .primitives import KEY_SIZE, SIGNATURE_SIZE, check_signature, derive_key, seal, unseal
from .srp import SrpServer
from .store import PairedPhones
from .tlv8 import Fields, Tag

USERNAME = "Pair-Setup"
# Fixed by the transport and therefore public: it authenticates nobody.
SETUP_CODE = "3939"


class PairSetup(Exchange[str]):
  """The outcome is the identifier of the phone that was just saved."""

  _name = "pair-setup"

  def __init__(self, identity: AccessoryIdentity, phones: PairedPhones) -> None:
    super().__init__()
    self._identity = identity
    self._phones = phones

  def _converse(self, request: Fields) -> Conversation[str]:
    srp = SrpServer(USERNAME, SETUP_CODE)
    request = yield [(Tag.SALT, srp.salt), (Tag.PUBLIC_KEY, srp.public_key)], None

    session_key, server_proof = srp.confirm(request.get(Tag.PUBLIC_KEY), request.get(Tag.PROOF))
    request = yield [(Tag.PROOF, server_proof)], None

    encryption_key = derive_key(session_key, "Pair-Setup-Encrypt-Salt", "Pair-Setup-Encrypt-Info")
    phone = Fields(unseal(encryption_key, "PS-Msg05", request.get(Tag.ENCRYPTED_DATA)))
    raw_identifier = phone.get(Tag.IDENTIFIER)
    phone_key = phone.get(Tag.PUBLIC_KEY, size=KEY_SIZE)
    phone_binding = derive_key(session_key, "Pair-Setup-Controller-Sign-Salt", "Pair-Setup-Controller-Sign-Info")
    check_signature(phone_key, phone.get(Tag.SIGNATURE, size=SIGNATURE_SIZE), phone_binding + raw_identifier + phone_key)
    identifier = parse_phone_identifier(raw_identifier)
    self._phones.add(identifier, phone_key)

    our_identifier = self._identity.identifier.encode()
    our_key = self._identity.public_key
    our_binding = derive_key(session_key, "Pair-Setup-Accessory-Sign-Salt", "Pair-Setup-Accessory-Sign-Info")
    credentials = tlv8.encode([
      (Tag.IDENTIFIER, our_identifier),
      (Tag.PUBLIC_KEY, our_key),
      (Tag.SIGNATURE, self._identity.signing_key.sign(our_binding + our_identifier + our_key)),
    ])
    yield [(Tag.ENCRYPTED_DATA, seal(encryption_key, "PS-Msg06", credentials))], identifier
