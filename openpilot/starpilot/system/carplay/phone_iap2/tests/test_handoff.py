import struct
from dataclasses import replace

import pytest
from openpilot.starpilot.system.carplay.phone_iap2.tests.phone import ADDRESS, CHALLENGE, PASSPHRASE, SUBSCRIPTIONS, FakeSigner, make_config, param, params

from openpilot.starpilot.system.carplay.phone_iap2 import Accessory, End, Message, Progress, Receiver, WifiNetwork
from openpilot.starpilot.system.carplay.phone_iap2.handoff import MAX_REPLIES, MAX_SIGNATURES, Handoff


class Phone:
  def __init__(self, signer=None, on_message=None):
    self.handoff = Handoff(make_config(signer), on_message)

  def say(self, ident, body=b""):
    return [(reply.id, params(reply.body)) for reply in self.handoff.handle(Message(ident, body))]

  def ids(self, ident, body=b""):
    return [reply for reply, _ in self.say(ident, body)]

  def authenticate(self):
    assert self.ids(0xAA00) == [0xAA01]
    assert self.ids(0xAA02, param(0, CHALLENGE)) == [0xAA03]
    return self.ids(0xAA05)

  def identify(self):
    assert self.ids(0x1D00) == [0x1D01]
    return self.ids(0x1D02)


def id_list(*ids):
  return struct.pack(f">{len(ids)}H", *ids)


def test_identification_contents():
  ((ident, body),) = Phone().say(0x1D00)
  assert ident == 0x1D01
  assert [body[i] for i in range(6)] == [b"Car\0", b"Model\0", b"Maker\0", b"S1\0", b"1.0\0", b"1\0"]
  assert body[6] == id_list(0x4154, 0x4156, 0x4157, 0x4159, 0x4301, 0x5000, 0x5002, 0x5200, 0x5203, 0x5703,
                            0xAA01, 0xAA03, 0xAE00, 0xAE02)
  assert body[7] == id_list(0x4155, 0x4158, 0x4300, 0x4E0D, 0x4E0E, 0x5001, 0x5201, 0x5202, 0x5204, 0x5702,
                            0xAA00, 0xAA02, 0xAA04, 0xAA05, 0xAE01, 0xEA00, 0xEA01)
  assert (body[8], body[9], body[12], body[13]) == (b"\0", b"\0\x14", b"en\0", b"en\0")
  assert params(body[10]) == {0: b"\x01", 1: b"com.starpilot.projection\0", 2: b"\0"}
  bluetooth, wireless, route = params(body[17]), params(body[24]), params(body[30])
  assert bluetooth[3] == b"\x02\x00\x00\xaa\xbb\xcc" and bluetooth[2] == b"" and bluetooth[1] == b"Car\0"
  assert wireless[1] == b"CarNet\0" and wireless[3] == b"\0\x01" and wireless[2] == wireless[4] == wireless[5] == b""
  assert {i: route[i] for i in (2, 4, 6, 7, 8)} == {2: b"\0\x40", 4: b"\0\x40", 6: b"\0\x08", 7: b"\0\x40", 8: b"\0\x08"}
  assert len({component[0] for component in (bluetooth, wireless, route)}) == 3


@pytest.mark.parametrize("first,second", [("authenticate", "identify"), ("identify", "authenticate")])
def test_subscribes_once_when_both_halves_are_done(first, second):
  phone = Phone()
  assert getattr(phone, first)() == []
  assert getattr(phone, second)() == SUBSCRIPTIONS
  assert phone.ids(0xAA05) == phone.ids(0x1D02) == []


def test_subscription_contents():
  phone = Phone()
  phone.authenticate()
  phone.say(0x1D00)
  sent = dict(phone.say(0x1D02))
  playing = sent.pop(0x5000)
  assert params(playing[0]) == dict.fromkeys((1, 4, 6, 12, 26), b"") and params(playing[1]) == dict.fromkeys((0, 1, 7), b"")
  assert sent == {
    0x5200: {0: b"\0\x03", 1: b"", 2: b"", 3: b""},
    0xAE00: dict.fromkeys((4, 5, 6), b""),
    0x4157: dict.fromkeys((0, 4, 5), b""),
    0x4154: dict.fromkeys((0, 1, 2, 3, 4, 11), b""),
  }


def test_early_requests_wait_so_the_passphrase_does_not_leak():
  phone = Phone()
  assert phone.ids(0x4300) == phone.ids(0x5702) == phone.ids(0x4E0E) == []
  assert phone.identify() == []
  assert phone.ids(0x5702) == []
  assert phone.authenticate() == [*SUBSCRIPTIONS, 0x5703, 0x4301]


def test_wifi_and_start_contents():
  phone = Phone()
  phone.authenticate()
  phone.identify()
  secret = PASSPHRASE.encode() + b"\0"
  wifi = {0: b"\x02\x00\x00\x11\x22\x33", 1: b"CarNet\0", 2: secret, 3: b"\x02", 4: b"\x24"}
  assert phone.say(0x5702) == phone.say(0x4E0E) == [(0x5703, wifi)]
  ((ident, start),) = phone.say(0x4300)
  assert ident == 0x4301
  assert params(start[1]) == {0: b"CarNet\0", 1: secret, 2: b"\x24", 3: ADDRESS.encode() + b"\0", 4: b"\x02"}
  assert start[2] == struct.pack(">I", 7000) and start[3] == b"02:00:00:11:22:33\0"
  assert start[4] == bytes(range(32)).hex().encode() + b"\0" and start[5] == b"950.7.1\0"


def test_repeats_are_answered_up_to_a_cap():
  signer = FakeSigner()
  phone = Phone(signer)
  phone.authenticate()
  phone.identify()
  assert sum(len(phone.say(0x5702)) + len(phone.say(0x4E0E)) for _ in range(100)) == MAX_REPLIES
  assert sum(len(phone.say(0x4300)) for _ in range(100)) == MAX_REPLIES
  for _ in range(100):
    phone.say(0xAA02, param(0, CHALLENGE))
  assert signer.signatures == MAX_SIGNATURES
  assert phone.handoff.end is None


def test_rejection_drops_only_what_was_refused_and_never_sends_it():
  phone = Phone()
  phone.authenticate()
  phone.say(0x1D00)
  ((ident, retry),) = phone.say(0x1D03, param(6, id_list(0x5000)) + param(7, id_list(0x5204)))
  assert ident == 0x1D01
  assert retry[6] == id_list(0x4154, 0x4156, 0x4157, 0x4159, 0x4301, 0x5200, 0x5203, 0x5703, 0xAA01, 0xAA03, 0xAE00, 0xAE02)
  assert not {0x5001, 0x5204} & set(struct.unpack(f">{len(retry[7]) // 2}H", retry[7]))
  sent = dict(phone.say(0x1D02))
  assert list(sent) == SUBSCRIPTIONS[1:] and 3 not in sent[0x5200]


def test_refused_route_guidance_takes_its_component_along():
  phone = Phone()
  phone.authenticate()
  phone.say(0x1D00)
  ((_, retry),) = phone.say(0x1D03, param(6, id_list(0x5200)))
  assert 30 not in retry and 24 in retry
  assert phone.ids(0x1D02) == [0x5000, 0xAE00, 0x4157, 0x4154]


@pytest.mark.parametrize("start,stop", [(0xAE00, 0xAE02), (0x4157, 0x4159), (0x4154, 0x4156)])
def test_a_refused_extra_subscription_is_left_out(start, stop):
  phone = Phone()
  phone.authenticate()
  phone.say(0x1D00)
  ((_, retry),) = phone.say(0x1D03, param(6, id_list(start)))
  assert not {start, stop} & set(struct.unpack(f">{len(retry[6]) // 2}H", retry[6]))
  assert phone.ids(0x1D02) == [ident for ident in SUBSCRIPTIONS if ident != start]


@pytest.mark.parametrize("refused,lost", [
  (0x5001, 0x5000), (0x5201, 0x5200), (0xAE01, 0xAE00), (0x4158, 0x4157), (0x4155, 0x4154),
  (0x5202, None), (0x5204, None), (0xEA00, None),
])
def test_updates_the_phone_will_not_send_are_not_subscribed_to(refused, lost):
  subscriptions = [ident for ident in SUBSCRIPTIONS if ident != lost]
  phone = Phone()
  phone.authenticate()
  phone.say(0x1D00)
  ((_, retry),) = phone.say(0x1D03, param(7, id_list(refused)))
  assert (30 in retry) == (0x5200 in subscriptions)
  assert phone.ids(0x1D02) == subscriptions


@pytest.mark.parametrize("reasons", [
  b"", param(6), param(6, id_list(0xAA03, 0x5000)), param(7, id_list(0xAA02)), param(17), param(6, id_list(0x5000)) + param(17),
  param(6, id_list(0x1234)), param(6, id_list(0x1D01)),
])
def test_other_rejections_are_final(reasons):
  phone = Phone()
  phone.say(0x1D00)
  assert phone.say(0x1D03, reasons) == []
  assert phone.handoff.end is End.REJECTED


def test_a_second_rejection_is_final():
  phone = Phone()
  phone.say(0x1D00)
  assert phone.ids(0x1D03, param(6, id_list(0x5000))) == [0x1D01]
  phone.say(0x1D03, param(6, id_list(0x5200)))
  assert phone.handoff.end is End.REJECTED


@pytest.mark.parametrize("ident,body", [
  (0xAA02, b""), (0xAA02, param(0, bytes(31))), (0xAA02, param(0, bytes(33))), (0xAA02, param(0, bytes(32)) * 2),
  (0xAA02, b"\xff\xff"), (0x1D03, param(6, b"\x01")), (0x1D03, b"\0"),
])
def test_malformed_requests_end_the_handoff(ident, body):
  signer = FakeSigner()
  phone = Phone(signer)
  phone.say(0x1D00)
  assert phone.say(ident, body) == []
  assert phone.handoff.end is End.PROTOCOL_ERROR and signer.signatures == 0


def test_verdicts_nobody_asked_for_are_ignored():
  phone = Phone()
  assert phone.ids(0xAA05) == phone.ids(0x1D02) == phone.ids(0x1D03) == []
  assert phone.handoff.progress is Progress.NONE and phone.handoff.end is None


def test_failed_authentication_ends_the_handoff():
  phone = Phone()
  phone.say(0xAA04)
  assert phone.handoff.end is End.AUTH_FAILED


@pytest.mark.parametrize("value", [b"", bytes(65532), None])
def test_bad_signer_output(value):
  signer = FakeSigner(value)
  phone = Phone(signer)
  assert phone.say(0xAA00) == []
  assert phone.handoff.end is End.SIGNER_FAILED


def test_exceptions_from_the_host_are_contained_and_not_quoted(caplog, monkeypatch):
  caplog.set_level("DEBUG")

  def explode(_):
    raise RuntimeError(PASSPHRASE)

  signer = FakeSigner()
  phone = Phone(signer, explode)
  assert phone.say(0x5001) == [] and phone.handoff.end is None
  monkeypatch.setattr(signer, "sign", explode)
  phone.say(0xAA02, param(0, CHALLENGE))
  assert phone.handoff.end is End.SIGNER_FAILED
  assert "RuntimeError" in caplog.text and PASSPHRASE not in caplog.text


def test_host_sees_what_the_handoff_does_not_handle():
  seen = []
  phone = Phone(on_message=seen.append)
  unhandled = [0x4E0D, 0x5001, 0x5201, 0xAE01, 0x4158, 0x4155, 0xEA00, 0xEA01, 0x9999]
  for ident in unhandled:
    assert phone.say(ident) == []
  phone.authenticate()
  assert [message.id for message in seen] == unhandled


def test_unknown_channel_is_sent_as_it_is():
  config = make_config()
  phone = Phone()
  phone.handoff = Handoff(replace(config, wifi=replace(config.wifi, channel=0)), None)
  phone.authenticate()
  phone.identify()
  ((_, wifi),) = phone.say(0x5702)
  ((_, start),) = phone.say(0x4300)
  assert wifi[4] == params(start[1])[2] == b"\0"


def test_config_hides_and_validates_secrets():
  config = make_config()
  for secret in (PASSPHRASE, ADDRESS, "CarNet", str(config.receiver.public_key), str(config.accessory.bluetooth_address)):
    assert secret not in repr(config)
  bad = [
    (WifiNetwork, config.wifi, {"passphrase": "short"}), (WifiNetwork, config.wifi, {"passphrase": "x" * 65}),
    (WifiNetwork, config.wifi, {"name": "n" * 33}), (WifiNetwork, config.wifi, {"channel": 256}),
    (WifiNetwork, config.wifi, {"channel": -1}),
    (WifiNetwork, config.wifi, {"access_point": b"12345"}), (WifiNetwork, config.wifi, {"name": chr(0xD800)}),
    (Receiver, config.receiver, {"address": "10.9.8.7.6"}), (Receiver, config.receiver, {"port": 65536}),
    (Receiver, config.receiver, {"public_key": bytes(31)}), (Accessory, config.accessory, {"name": "a\0b"}),
    (Accessory, config.accessory, {"bluetooth_address": b""}),
  ]
  for _, value, change in bad:
    with pytest.raises(ValueError) as caught:
      replace(value, **change)
    assert str(*change.values()) not in str(caught.value)
