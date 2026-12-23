import sys

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.dont_write_bytecode = True

from openpilot.starpilot.system.carplay.phone_pairing.tests.phone_client import Phone

from openpilot.starpilot.system.carplay.phone_pairing import AccessoryIdentity, PairedPhones, PairSetup


@pytest.fixture
def identity() -> AccessoryIdentity:
  return AccessoryIdentity("accessory-01", Ed25519PrivateKey.generate())


@pytest.fixture
def phones(tmp_path) -> PairedPhones:
  return PairedPhones(tmp_path / "phones.json")


@pytest.fixture
def paired(identity, phones) -> Phone:
  phone = Phone()
  setup = PairSetup(identity, phones)
  phone.pair(lambda body: setup.handle(body).body)
  return phone
