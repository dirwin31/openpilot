import datetime
import hashlib
import json
import logging
import os
import random
import re
import stat
import threading
import uuid

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed, encode_dss_signature
from cryptography.hazmat.primitives.serialization import pkcs7

from openpilot.starpilot.system.carplay.phone_host import AccessoryIdentity, IdentityError, ReceiverIdentity, identity as identity_module, private_files

SECRET = "ab" * 32


@pytest.fixture
def path(tmp_path):
  return tmp_path / "state" / "receiver.json"


def store(path, content):
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())


# Receiver

def test_receiver_is_created_privately_and_kept(path):
  first = ReceiverIdentity.load_or_create(path)
  again = ReceiverIdentity.load_or_create(path)
  assert (first.pairing_id, first.public_key) == (again.pairing_id, again.public_key)
  assert first.pairing_id == str(uuid.UUID(first.pairing_id)).upper()
  assert stat.S_IMODE(path.stat().st_mode) == 0o600
  assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
  assert set(json.loads(path.read_bytes())) == {"pairing_id", "private"}
  assert os.listdir(path.parent) == [path.name]  # no draft left behind


def test_receiver_reads_an_existing_file(path):
  pairing_id = "0F8FAD5B-D9CB-469F-A165-70867728950E"
  store(path, {"pairing_id": pairing_id, "private": SECRET, "later": 1})
  path.chmod(0o644)
  before = path.read_bytes()
  identity = ReceiverIdentity.load_or_create(path)
  assert identity.pairing_id == pairing_id
  assert identity.private_key.private_bytes_raw().hex() == SECRET
  assert path.read_bytes() == before
  assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_receiver_id_derivation(path):
  # RFC 8032, section 7.1, test 1: a published key pair.
  private = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
  public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
  store(path, {"pairing_id": str(uuid.uuid4()).upper(), "private": private})
  identity = ReceiverIdentity.load_or_create(path)
  assert identity.public_key == public
  digest = hashlib.sha256(public).hexdigest().upper()
  assert identity.receiver_id[3:] == ":".join(digest[i:i + 2] for i in range(2, 12, 2))
  assert int(identity.receiver_id[:2], 16) >> 2 == int(digest[:2], 16) >> 2


def test_receiver_id_is_always_unicast_and_local():
  for _ in range(200):
    name = ReceiverIdentity("", ed25519.Ed25519PrivateKey.generate()).receiver_id
    assert re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", name)
    assert int(name[:2], 16) & 3 == 2


GOOD_ID = str(uuid.UUID(int=5)).upper()


@pytest.mark.parametrize("content", [
  b"", b"{", b"[" * 4000, b"\xff\xfe", b"null", b"[]", b" " * 5000, {},
  {"pairing_id": GOOD_ID}, {"private": SECRET},
  {"pairing_id": GOOD_ID, "private": SECRET[:-2]}, {"pairing_id": GOOD_ID, "private": SECRET + "\n"},
  {"pairing_id": GOOD_ID, "private": 7}, {"pairing_id": GOOD_ID, "private": "zz" * 32},
  {"pairing_id": "x", "private": SECRET}, {"pairing_id": None, "private": SECRET},
  {"pairing_id": GOOD_ID.replace("-", ""), "private": SECRET},
])
def test_damaged_receiver_file_is_moved_aside_and_replaced(path, content, caplog):
  caplog.set_level(logging.DEBUG)
  store(path, content)
  path.chmod(0o644)
  before = path.read_bytes()
  aside = path.with_name(path.name + ".damaged")
  aside.write_text("an older one")
  fresh = ReceiverIdentity.load_or_create(path)
  assert aside.read_bytes() == before
  assert stat.S_IMODE(aside.stat().st_mode) == stat.S_IMODE(path.stat().st_mode) == 0o600
  assert fresh.pairing_id != GOOD_ID and fresh.private_key.private_bytes_raw().hex() != SECRET
  assert ReceiverIdentity.load_or_create(path).public_key == fresh.public_key
  assert sorted(os.listdir(path.parent)) == sorted([path.name, aside.name])
  assert len(caplog.records) == 1 and "pair again" in caplog.text
  for private in (SECRET[:-2], GOOD_ID, fresh.pairing_id, str(path.parent)):
    assert private not in caplog.text


def test_a_read_error_is_not_damage(path, monkeypatch, caplog):
  store(path, {"pairing_id": GOOD_ID, "private": SECRET})
  before = path.read_bytes()

  def broken(*args, **kwargs):
    raise OSError(5, SECRET)
  monkeypatch.setattr(private_files, "open", broken, raising=False)
  with pytest.raises(IdentityError) as caught:
    ReceiverIdentity.load_or_create(path)
  monkeypatch.undo()
  assert SECRET not in str(caught.value) and str(path) not in str(caught.value)
  assert path.read_bytes() == before and os.listdir(path.parent) == [path.name] and not caplog.records
  assert ReceiverIdentity.load_or_create(path).pairing_id == GOOD_ID


def test_failure_to_save_a_replacement_is_an_error_and_later_heals(path, monkeypatch):
  store(path, b"{")
  monkeypatch.setattr(identity_module, "create_once", lambda *_: (_ for _ in ()).throw(OSError(28, "full")))
  with pytest.raises(IdentityError):
    ReceiverIdentity.load_or_create(path)
  monkeypatch.undo()
  assert ReceiverIdentity.load_or_create(path)


def test_a_repair_by_another_process_is_not_undone(path, monkeypatch):
  """Both see the damage, but the second gets its turn only after the first has finished."""
  store(path, b"{")
  repaired = []
  lock = identity_module.locked_directory

  def late(directory):
    monkeypatch.undo()
    repaired.append(ReceiverIdentity.load_or_create(path).public_key)
    return lock(directory)
  monkeypatch.setattr(identity_module, "locked_directory", late)
  assert ReceiverIdentity.load_or_create(path).public_key == repaired[0]
  assert path.with_name(path.name + ".damaged").read_bytes() == b"{"


def test_receiver_path_that_is_not_a_file(path):
  path.mkdir(parents=True)
  with pytest.raises(IdentityError):
    ReceiverIdentity.load_or_create(path)
  path.rmdir()
  os.mkfifo(path)
  with pytest.raises(IdentityError):  # and must not hang
    ReceiverIdentity.load_or_create(path)
  path.unlink()
  path.symlink_to(path.parent / "nowhere")
  with pytest.raises(IdentityError):
    ReceiverIdentity.load_or_create(path)


def test_receiver_that_cannot_be_saved(tmp_path):
  (tmp_path / "file").write_text("")
  with pytest.raises(IdentityError):
    ReceiverIdentity.load_or_create(tmp_path / "file" / "receiver.json")


@pytest.mark.parametrize("damaged", [False, True])
def test_simultaneous_starts_yield_one_identity(path, damaged):
  if damaged:
    store(path, b"")
  gate, seen = threading.Barrier(8), []

  def create():
    gate.wait(5)
    seen.append(ReceiverIdentity.load_or_create(path).public_key)
  threads = [threading.Thread(target=create) for _ in range(8)]
  for t in threads:
    t.start()
  for t in threads:
    t.join(10)
  assert len(seen) == 8 and len(set(seen)) == 1
  assert ReceiverIdentity.load_or_create(path).public_key == seen[0]


# Accessory

def make_certificate(key, signer=None):
  name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
  now = datetime.datetime(2026, 1, 1)
  signer = signer or ec.generate_private_key(ec.SECP256R1())
  return (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=9))
          .sign(signer, hashes.SHA256()))


def write_accessory(directory, key, certificates, encryption=None):
  directory.mkdir(exist_ok=True)
  (directory / "identity.pk8").write_bytes(key.private_bytes(
    serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, encryption or serialization.NoEncryption()))
  (directory / "certificate.p7b").write_bytes(pkcs7.serialize_certificates(certificates, serialization.Encoding.DER))


@pytest.fixture
def p256():
  return ec.generate_private_key(ec.SECP256R1())


def test_accessory_signs_and_returns_the_original_certificate(tmp_path, p256):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  identity = AccessoryIdentity.load(tmp_path)
  assert identity.certificate == (tmp_path / "certificate.p7b").read_bytes()
  # Enough signatures to meet r or s values with leading zero bytes.
  for i in range(600):
    digest = hashlib.sha256(bytes([i % 256, i // 256])).digest()
    signature = identity.sign(digest)
    assert len(signature) == 64
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    p256.public_key().verify(encode_dss_signature(r, s), digest, ec.ECDSA(Prehashed(hashes.SHA256())))


@pytest.mark.parametrize("size", [0, 20, 31, 33, 64])
def test_accessory_signs_only_32_byte_digests(tmp_path, p256, size):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  with pytest.raises(ValueError):
    AccessoryIdentity.load(tmp_path).sign(bytes(size))


def test_accessory_does_not_show_its_contents(tmp_path, p256):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  assert repr(AccessoryIdentity.load(tmp_path)) == "AccessoryIdentity()"


def test_accessory_refuses_the_wrong_things(tmp_path, p256):
  mine = make_certificate(p256)
  other = make_certificate(ec.generate_private_key(ec.SECP256R1()))
  p384 = ec.generate_private_key(ec.SECP384R1())
  rsa_key = rsa.generate_private_key(65537, 2048)
  cases = {
    "mismatch": (p256, [other]),
    "two": (p256, [mine, other]),
    "p384": (p384, [make_certificate(p384)]),
    "rsa": (rsa_key, [make_certificate(rsa_key)]),
    "rsa-certificate": (p256, [make_certificate(rsa_key)]),
    "encrypted": (p256, [mine], serialization.BestAvailableEncryption(b"x")),
  }
  for name, case in cases.items():
    write_accessory(tmp_path / name, *case)
    with pytest.raises(IdentityError):
      AccessoryIdentity.load(tmp_path / name)


@pytest.mark.parametrize("name", ["identity.pk8", "certificate.p7b"])
@pytest.mark.parametrize("damage", [
  lambda data: None, lambda data: b"", lambda data: data[:-5], lambda data: b"junk" * 9, lambda data: data + bytes(20000),
])
def test_accessory_refuses_damaged_files(tmp_path, p256, name, damage):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  target = tmp_path / name
  data = damage(target.read_bytes())
  if data is None:
    target.unlink()
  else:
    target.write_bytes(data)
  with pytest.raises(IdentityError) as caught:
    AccessoryIdentity.load(tmp_path)
  assert isinstance(caught.value, ValueError)
  assert str(tmp_path) not in str(caught.value)
  assert str(caught.value).startswith("The accessory ") and str(caught.value).endswith(".")


def test_accessory_can_be_checked_before_it_is_installed(tmp_path, p256):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  key, certificate = ((tmp_path / name).read_bytes() for name in ("identity.pk8", "certificate.p7b"))
  identity = AccessoryIdentity.from_bytes(key, certificate)
  assert identity.certificate == certificate and len(identity.sign(bytes(32))) == 64
  other = ec.generate_private_key(ec.SECP256R1())
  write_accessory(tmp_path, other, [make_certificate(other)])
  for bad in [(b"", certificate), (key, b""), (certificate, key), (key, (tmp_path / "certificate.p7b").read_bytes()),
              (key + bytes(16384), certificate), (key, certificate + bytes(16384))]:
    with pytest.raises(ValueError):
      AccessoryIdentity.from_bytes(*bad)


def test_accessory_with_an_impossible_certificate_version(tmp_path, p256):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  key, certificate = ((tmp_path / name).read_bytes() for name in ("identity.pk8", "certificate.p7b"))
  version_3 = bytes.fromhex("a003020102")
  assert certificate.count(version_3) == 1
  with pytest.raises(IdentityError, match="certificate is not usable"):
    AccessoryIdentity.from_bytes(key, certificate.replace(version_3, bytes.fromhex("a003020107")))


@pytest.mark.filterwarnings("ignore")  # cryptography remarks on some of the damage
def test_corrupt_accessory_bytes_raise_nothing_else(tmp_path, p256):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  originals = [(tmp_path / name).read_bytes() for name in ("identity.pk8", "certificate.p7b")]
  rng, refused = random.Random(6), 0
  for _ in range(4000):
    files = [bytearray(data) for data in originals]
    target = rng.choice(files)
    target[rng.randrange(len(target))] ^= rng.randrange(1, 256)
    try:
      AccessoryIdentity.from_bytes(*map(bytes, files))
    except IdentityError:
      refused += 1
  assert refused > 1000


@pytest.mark.parametrize("name,what", [("identity.pk8", "key"), ("certificate.p7b", "certificate")])
def test_accessory_size_limit_is_16_kib(tmp_path, p256, name, what):
  write_accessory(tmp_path, p256, [make_certificate(p256)])
  # Neither size is usable content, so the text tells which check was reached.
  (tmp_path / name).write_bytes(bytes(16384))
  with pytest.raises(IdentityError, match=f"The accessory {what} is not usable"):
    AccessoryIdentity.load(tmp_path)
  (tmp_path / name).write_bytes(bytes(16385))
  with pytest.raises(IdentityError, match=f"The accessory {what} is too large"):
    AccessoryIdentity.load(tmp_path)
