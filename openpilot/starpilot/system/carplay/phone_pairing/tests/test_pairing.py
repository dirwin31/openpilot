"""Both pairing conversations, driven by the independent phone."""

import logging
import random
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from openpilot.starpilot.system.carplay.phone_pairing.tests.phone_client import Phone, pack

from openpilot.starpilot.system.carplay.phone_pairing import PairSetup, PairVerify
from openpilot.starpilot.system.carplay.phone_pairing.pair_verify import Session

M1 = pack((6, b"\x01"))


def test_control_key_vectors():
  session = Session.derive("phone", bytes(range(32)))
  assert session.from_phone_key.hex() == "c3ca130c7033dbe5e7ff7f91d117ead869bac476994c7a48ca170c111136ed96"
  assert session.to_phone_key.hex() == "c09403ef8aa6c5045cbd8cf9bf3e665b2caed623af2be0e87c8f80f519914d3d"


def assert_failed(reply, state: int) -> None:
  assert reply.body == pack((6, bytes([state])), (7, b"\x02"))
  assert reply.failed and reply.outcome is None


# First pairing


def test_setup_saves_the_phone_and_presents_our_identity(identity, phones):
  phone, setup, replies = Phone(), PairSetup(identity, phones), []

  def send(body: bytes) -> bytes:
    assert phones.identifiers() == []
    replies.append(setup.handle(body))
    return replies[-1].body

  phone.pair(send)
  assert phone.accessory == (b"accessory-01", identity.public_key)
  assert [reply.outcome for reply in replies] == [None, None, phone.identifier.decode()]
  assert phones.get(phone.identifier.decode()) == phone.public


def test_setup_wrong_code(identity, phones):
  phone, setup = Phone(), PairSetup(identity, phones)
  assert_failed(setup.handle(phone.setup_proof(setup.handle(M1).body, code="1234")), 4)
  assert_failed(setup.handle(pack((6, b"\x05"), (5, bytes(64)))), 6)
  assert phones.identifiers() == []


@pytest.mark.parametrize("tampering", [
  {"signature": bytes(64)},
  {"signature": b"short"},
  {"public": bytes(31)},
  {"public": b"\xff" * 32},
  {"swapped_identifier": b"somebody else"},
  {"identifier": b""},
  {"identifier": b"\xff\xfe"},
  {"identifier": b"x" * 129},
])
def test_setup_bad_credentials_are_not_saved(identity, phones, tampering):
  phone, setup = Phone(), PairSetup(identity, phones)
  reply = setup.handle(phone.setup_proof(setup.handle(M1).body))
  assert_failed(setup.handle(phone.setup_exchange(reply.body, **tampering)), 6)
  assert phones.identifiers() == []


def test_setup_failure_ends_the_exchange(identity, phones):
  phone, setup = Phone(), PairSetup(identity, phones)
  reply = setup.handle(phone.setup_proof(setup.handle(M1).body))
  honest = phone.setup_exchange(reply.body)
  damaged = honest[:-1] + bytes([honest[-1] ^ 1])
  assert_failed(setup.handle(damaged), 6)
  assert_failed(setup.handle(honest), 6)
  assert phones.identifiers() == []


def test_setup_restart_uses_new_values(identity, phones):
  phone, setup = Phone(), PairSetup(identity, phones)
  first = setup.handle(M1).body
  assert setup.handle(M1).body != first
  assert_failed(setup.handle(phone.setup_proof(first)), 4)
  phone.pair(lambda body: setup.handle(body).body)
  assert phones.identifiers() == [phone.identifier.decode()]


def test_setup_replay_after_success(identity, phones):
  phone, setup, sent = Phone(), PairSetup(identity, phones), []

  def send(body: bytes) -> bytes:
    sent.append(body)
    return setup.handle(body).body

  phone.pair(send)
  phones.remove(phone.identifier.decode())
  assert_failed(setup.handle(sent[1]), 4)
  assert_failed(setup.handle(sent[2]), 6)
  assert phones.identifiers() == []


@pytest.mark.parametrize("content", ["{oops", "", '{"other phone": "bad key"}'])
def test_damaged_store_does_not_stop_pairing_or_reconnection(identity, phones, tmp_path, content):
  (tmp_path / "phones.json").write_text(content)
  phone, setup, verify = Phone(), PairSetup(identity, phones), PairVerify(identity, phones)
  assert_failed(verify.handle(phone.verify_finish(verify.handle(phone.verify_start()).body)), 4)
  phone.pair(lambda body: setup.handle(body).body)
  phone.reconnect(lambda body: verify.handle(body).body)


def test_paired_phone_survives_damage_to_another_entry(identity, phones, paired, tmp_path):
  path = tmp_path / "phones.json"
  path.write_text(path.read_text().replace("{", '{"other phone": 7,', 1))
  verify = PairVerify(identity, phones)
  paired.reconnect(lambda body: verify.handle(body).body)


def test_setup_fails_when_the_store_cannot_be_used(identity, phones, tmp_path):
  (tmp_path / "phones.json").mkdir()
  phone, setup = Phone(), PairSetup(identity, phones)
  reply = setup.handle(phone.setup_proof(setup.handle(M1).body))
  assert_failed(setup.handle(phone.setup_exchange(reply.body)), 6)


# Reconnection


def test_verify_gives_both_sides_the_same_keys(identity, phones, paired):
  verify, replies = PairVerify(identity, phones), []

  def send(body: bytes) -> bytes:
    replies.append(verify.handle(body))
    return replies[-1].body

  paired.reconnect(send)
  session = replies[1].outcome
  assert replies[0].outcome is None
  assert session == Session(paired.identifier.decode(), paired.shared, paired.write_key, paired.read_key)
  assert repr(session) == "Session()"


def test_verify_unknown_phone(identity, phones, paired):
  stranger, verify = Phone("stranger"), PairVerify(identity, phones)
  assert_failed(verify.handle(stranger.verify_finish(verify.handle(stranger.verify_start()).body)), 4)


def test_verify_impostor_using_a_paired_identifier(identity, phones, paired):
  impostor, verify = Phone(paired.identifier.decode()), PairVerify(identity, phones)
  assert_failed(verify.handle(impostor.verify_finish(verify.handle(impostor.verify_start()).body)), 4)


def test_verify_removed_phone(identity, phones, paired):
  verify = PairVerify(identity, phones)
  message = paired.verify_finish(verify.handle(paired.verify_start()).body)
  phones.remove(paired.identifier.decode())
  assert_failed(verify.handle(message), 4)


def test_verify_failure_cannot_be_retried_or_replayed(identity, phones, paired):
  verify = PairVerify(identity, phones)
  reply = verify.handle(paired.verify_start())
  good, bad = paired.verify_finish(reply.body), paired.verify_finish(reply.body, signature=bytes(64))
  assert_failed(verify.handle(bad), 4)
  assert_failed(verify.handle(good), 4)
  paired.reconnect(lambda body: verify.handle(body).body)
  assert_failed(verify.handle(good), 4)


def test_a_state_cannot_be_skipped(identity, phones):
  phone, setup = Phone(), PairSetup(identity, phones)
  m3 = phone.setup_proof(setup.handle(M1).body)
  relabelled = m3.replace(b"\x06\x01\x03", b"\x06\x01\x05", 1)
  assert_failed(setup.handle(relabelled), 6)
  assert_failed(setup.handle(m3), 4)


def test_nothing_is_kept_after_an_exchange_ends(identity, phones, paired):
  verify = PairVerify(identity, phones)
  verify.handle(paired.verify_start())
  assert verify._conversation is not None
  verify.handle(pack((6, b"\x05")))
  assert verify._conversation is None
  paired.reconnect(lambda body: verify.handle(body).body)
  assert verify._conversation is None


def test_verify_new_m1_restarts(identity, phones, paired):
  verify = PairVerify(identity, phones)
  stale = paired.verify_finish(verify.handle(paired.verify_start()).body)
  assert not verify.handle(paired.verify_start()).failed
  assert_failed(verify.handle(stale), 4)


@pytest.mark.parametrize("key", [bytes(32), b"\x01" + bytes(31), bytes(31), bytes(33), b""])
def test_verify_unusable_phone_key(identity, phones, key):
  assert_failed(PairVerify(identity, phones).handle(pack((6, b"\x01"), (3, key))), 2)


# Behavior common to both


@pytest.fixture(params=[PairSetup, PairVerify])
def exchange(request, identity, phones):
  return request.param(identity, phones)


@pytest.mark.parametrize(("body", "state"), [
  (b"", 2),
  (b"\x06", 2),
  (pack((3, bytes(32))), 2),
  (pack((6, b"")), 2),
  (pack((6, b"\x02")), 2),
  (pack((6, b"\xff")), 2),
  (pack((6, b"\x03"), (3, bytes(384)), (4, bytes(64))), 4),
  (pack((6, b"\x05"), (5, bytes(100))), 6),
  (bytes(5000), 2),
])
def test_unexpected_first_message(exchange, body, state):
  assert_failed(exchange.handle(body), state)


def test_random_bodies_only_fail_cleanly(exchange):
  source = random.Random(2)
  start = pack((6, b"\x01"), (3, b"\x09" + bytes(31)))
  for _ in range(100):
    assert not exchange.handle(start).failed
    junk = (source.randrange(1, 6), source.randbytes(source.randrange(300)))
    assert exchange.handle(pack((6, b"\x03"), junk)).failed
    assert exchange.handle(source.randbytes(source.randrange(60))).failed


def test_closed_exchange_refuses_everything(exchange):
  assert not exchange.handle(pack((6, b"\x01"), (3, b"\x09" + bytes(31)))).failed
  exchange.close()
  exchange.close()
  assert_failed(exchange.handle(M1), 2)


def test_unexpected_exception_also_ends_the_exchange(identity, phones, paired, monkeypatch):
  verify = PairVerify(identity, phones)
  message = paired.verify_finish(verify.handle(paired.verify_start()).body)
  with monkeypatch.context() as patch:
    patch.setattr(phones, "get", lambda _: 1 / 0)
    with pytest.raises(ZeroDivisionError):
      verify.handle(message)
  assert_failed(verify.handle(message), 4)
  paired.reconnect(lambda body: verify.handle(body).body)


def test_only_one_concurrent_m3_wins(identity, phones, paired):
  verify = PairVerify(identity, phones)
  with ThreadPoolExecutor(4) as pool:
    for _ in range(20):
      message = paired.verify_finish(verify.handle(paired.verify_start()).body)
      replies = list(pool.map(verify.handle, [message] * 4, timeout=10))
      assert sum(reply.outcome is not None for reply in replies) == 1


def test_close_racing_the_last_message(identity, phones, paired):
  with ThreadPoolExecutor(1) as pool:
    for _ in range(30):
      verify = PairVerify(identity, phones)
      message = paired.verify_finish(verify.handle(paired.verify_start()).body)
      barrier = threading.Barrier(2)

      def submit(verify=verify, message=message, barrier=barrier):
        barrier.wait(5)
        return verify.handle(message)

      future = pool.submit(submit)
      barrier.wait(5)
      verify.close()
      reply = future.result(5)
      assert reply.failed == (reply.outcome is None)
      assert verify.handle(paired.verify_start()).failed


def test_logs_hold_no_identifiers_or_keys(identity, phones, paired, caplog):
  caplog.set_level(logging.DEBUG)
  verify = PairVerify(identity, phones)
  verify.handle(paired.verify_finish(verify.handle(paired.verify_start()).body, signature=bytes(64)))
  setup = PairSetup(identity, phones)
  setup.handle(paired.setup_proof(setup.handle(M1).body, code="8642"))
  assert len(caplog.records) == 2
  for private in (paired.identifier.decode(), paired.shared.hex(), paired.public.hex(), "3939", "8642", identity.identifier):
    assert private not in caplog.text
  assert all(record.exc_info is None for record in caplog.records)
