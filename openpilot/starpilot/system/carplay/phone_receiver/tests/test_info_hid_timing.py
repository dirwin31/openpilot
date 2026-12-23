import re
import struct
from typing import Any

import pytest

from openpilot.starpilot.system.carplay.phone_receiver import Display, MediaKey, ReceiverConfig, hid
from openpilot.starpilot.system.carplay.phone_receiver.capabilities import describe
from openpilot.starpilot.system.carplay.phone_receiver.timing import TimingPeer, ntp_now


def config(**display) -> ReceiverConfig:
  size: dict[str, Any] = {"width": 800, "height": 480, "width_mm": 150, "height_mm": 90}
  return ReceiverConfig("Car", "02:00:00:00:00:01", Display(**(size | display)), ("02:00:00:00:00:02",))


def test_identity_and_modes():
  info = describe(config(), with_audio=True)
  expected = {
    "name": "Car", "manufacturer": "StarPilot", "model": "comma", "sourceVersion": "950.7.1", "deviceID": "02:00:00:00:00:01",
    "bluetoothIDs": ["02:00:00:00:00:02"], "statusFlags": 4, "features": 0x615653AEE2, "extendedFeatures": ["vocoderInfo", "enhancedRequestCarUI"],
    "rightHandDrive": False, "keepAliveLowPower": False, "keepAliveSendStatsAsBody": False,
  }
  assert {key: info[key] for key in expected} == expected
  assert set(info) - set(expected) == {"modes", "displays", "hidDevices", "audioFormats", "audioLatencies"}
  claim = {"transferType": 1, "transferPriority": 100, "takeConstraint": 100, "borrowConstraint": 100, "unborrowConstraint": 100}
  assert info["modes"]["resources"] == [{"resourceID": 1, **claim}, {"resourceID": 2, **claim}]
  assert info["modes"]["appStates"] == [{"appStateID": 1, "speechMode": -1}, {"appStateID": 2, "state": False}, {"appStateID": 3, "state": False}]


def test_without_audio():
  info = describe(config(), with_audio=False)
  assert info["features"] == 0x615203A4E2
  assert "audioFormats" not in info and "audioLatencies" not in info


def test_audio_tables():
  info = describe(config(), with_audio=True)
  rows = [(f["type"], f["audioType"], f["audioOutputFormats"], f.get("audioInputFormats")) for f in info["audioFormats"]]
  assert rows == [
    (100, "compatibility", 0xCFFC, 0x4554),
    (100, "default", 0x7000CFFC, 0x70004554),
    (100, "media", 0xCFFC, None),
    (100, "telephony", 0x70004554, 0x70004554),
    (100, "speechRecognition", 0x70004554, 0x70004554),
    (100, "alert", 0x7000CFFC, None),
    (101, "compatibility", 0xCFFC, None),
    (101, "default", 0x7000CFFC, None),
    (102, "media", 0xC00000, None),
  ]
  assert all(entry["inputLatencyMicros"] == entry["outputLatencyMicros"] == 0 for entry in info["audioLatencies"])
  assert [(entry["type"], entry.get("audioType")) for entry in info["audioLatencies"]] == [
    (100, None), (100, "default"), (100, "media"), (100, "telephony"), (100, "speechRecognition"), (100, "alert"),
    (101, None), (101, "default"), (102, "default"),
  ]


def test_display_entry():
  [display] = describe(config(), with_audio=False)["displays"]
  whole = {"widthPixels": 800, "heightPixels": 480, "originXPixels": 0, "originYPixels": 0}
  assert display.pop("uuid")
  assert display == {
    "type": 110, "features": 10, "maxFPS": 30, "primaryInputDevice": 1, "widthPixels": 800, "heightPixels": 480, "widthPhysical": 150,
    "heightPhysical": 90, "uiAppearanceMode": 0, "uiAppearanceSetting": 0, "mapAppearanceMode": 0, "mapAppearanceSetting": 0,
    "initialViewArea": 0, "viewAreas": [{**whole, "safeArea": {**whole, "drawUIOutsideSafeArea": True}}],
  }


@pytest.mark.parametrize("bad", [{"width": 0}, {"width": 65536}, {"height": 0}, {"height": 65536}])
def test_impossible_displays(bad):
  with pytest.raises(ValueError):
    config(**bad)


def inputs(descriptor: bytes) -> list[dict]:
  """A minimal HID report descriptor parser: one entry per input field, in report order."""
  state, usages, fields, depth, at = {}, [], [], 0, 0
  while at < len(descriptor):
    prefix = descriptor[at]
    size = (0, 1, 2, 4)[prefix & 3]
    raw = descriptor[at + 1:at + 1 + size]
    assert len(raw) == size
    at += 1 + size
    tag, unsigned, signed = prefix & 0xFC, int.from_bytes(raw, "little"), int.from_bytes(raw, "little", signed=True)
    match tag:
      case 0x04 | 0x74 | 0x94:
        state[tag] = unsigned
      case 0x14 | 0x24:
        state[tag] = signed
      case 0x08:
        usages.append(unsigned)
      case 0x80:
        fields.append({"page": state[0x04], "usages": usages, "low": state[0x14], "high": state[0x24], "bits": state[0x74] * state[0x94], "flags": unsigned})
        usages = []
      case 0xA0:
        depth, usages = depth + 1, []
      case 0xC0:
        depth -= 1
      case _:
        raise AssertionError(f"unexpected item {prefix:#x}")
  assert depth == 0
  return fields


@pytest.mark.parametrize("width, height", [(800, 480), (40000, 65535), (100, 1)])
def test_touch_descriptor_matches_the_report(width, height):
  fields = inputs(hid.touch_descriptor(width, height))
  contact = [(0x0D, [0x38], 1, 8), (0x0D, [0x33], 1, 8), (0x01, [0x30], width - 1, 16), (0x01, [0x31], height - 1, 16)]
  assert [(f["page"], f["usages"], f["high"], f["bits"]) for f in fields] == contact * 2
  assert all(f["low"] == 0 and f["flags"] == 2 for f in fields)
  assert sum(f["bits"] for f in fields) == 8 * len(hid.TouchPanel(width, height).report())


def test_touch_reports():
  panel = hid.TouchPanel(800, 480)
  assert panel.report((10, 300)) == struct.pack("<BBHHBBHH", 0, 1, 10, 300, 1, 0, 0, 0)
  assert panel.report((5, 6), (900, -3)) == struct.pack("<BBHHBBHH", 0, 1, 5, 6, 1, 1, 799, 0)
  assert panel.report(None, (7, 8)) == struct.pack("<BBHHBBHH", 0, 0, 5, 6, 1, 1, 7, 8)
  assert panel.report() == struct.pack("<BBHHBBHH", 0, 0, 5, 6, 1, 0, 7, 8)


def test_media_keys_select_their_usage():
  [field] = inputs(hid.media_descriptor())
  assert (field["page"], field["low"], field["high"], field["bits"], field["flags"]) == (0x0C, 0, 5, 8, 0)
  wanted = {MediaKey.PLAY: 0xB0, MediaKey.PAUSE: 0xB1, MediaKey.PLAY_PAUSE: 0xCD, MediaKey.NEXT: 0xB5, MediaKey.PREVIOUS: 0xB6}
  for key, usage in wanted.items():
    press, release = hid.media_reports(key)
    assert field["usages"][press[0]] == usage
    assert field["usages"][release[0]] == 0


def test_knob_descriptor():
  descriptor = hid.knob_descriptor()
  assert descriptor[:6] == bytes([0x05, 0x01, 0x09, 0x08, 0xA1, 0x01])  # Generic Desktop, Multi-axis Controller, Application
  assert bytes([0x09, 0x01, 0xA1, 0x00]) in descriptor  # Pointer, Physical
  assert [(f["page"], f["usages"], f["low"], f["high"], f["bits"], f["flags"]) for f in inputs(descriptor)] == [
    (0x09, [1], 0, 1, 1, 2),
    (0x0C, [0x223, 0x224], 0, 1, 2, 2),
    (0x0C, [], 0, 1, 5, 3),
    (0x01, [0x30, 0x31], -127, 127, 16, 2),
    (0x01, [0x38], -127, 127, 8, 6),
  ]


def test_telephony_descriptor():
  descriptor = hid.telephony_descriptor()
  assert descriptor[:6] == bytes([0x05, 0x0B, 0x09, 0x07, 0xA1, 0x01])  # Telephony, Programmable Button, Application
  [field] = inputs(descriptor)
  assert (field["page"], field["low"], field["high"], field["bits"], field["flags"]) == (0x0B, 0, 17, 8, 0)
  assert field["usages"] == [0, 0x20, 0x21, 0x26, 0x2F, *range(0xB0, 0xBC), 0x0007002A]


def test_advertised_devices():
  info = describe(config(), with_audio=False)
  devices = info["hidDevices"]
  assert [device["name"] for device in devices] == ["Touchscreen", "Media Keys", "Knob", "Telephony"]
  assert [device["hidDescriptor"] for device in devices] == [
    hid.touch_descriptor(800, 480), hid.media_descriptor(), hid.knob_descriptor(), hid.telephony_descriptor()]
  assert len({device["uuid"] for device in devices}) == len({device["hidProductID"] for device in devices}) == 4
  assert all(re.fullmatch("[0-9a-f]{1,8}", device["uuid"]) for device in devices)
  assert devices[0]["uuid"] == hid.TOUCH_ID and devices[1]["uuid"] == hid.MEDIA_KEYS_ID  # what hidSendReport names
  assert len(info["displays"][0]["uuid"]) == 36
  assert all(device["displayUUID"] == info["displays"][0]["uuid"] for device in devices)
  assert all(set(device) == {"uuid", "name", "displayUUID", "hidVendorID", "hidProductID", "hidCountryCode", "hidDescriptor"} for device in devices)


def test_timing_reply_layout():
  readings = iter([1000, 2000])
  request = bytes([0x80, 210, 0, 7]) + bytes(20) + bytes(range(8))
  reply = TimingPeer(lambda: next(readings)).receive(request)
  assert reply == bytes([0x80, 211, 0, 7]) + bytes(4) + bytes(range(8)) + (1000).to_bytes(8, "big") + (2000).to_bytes(8, "big")


def test_timing_offset():
  clock = [100 << 32]
  peer = TimingPeer(lambda: clock[0])
  request = peer.request()
  assert request == bytes([0x80, 210, 0, 7]) + bytes(20) + (100 << 32).to_bytes(8, "big")
  clock[0] = 102 << 32
  reply = struct.pack(">BBHIQQQ", 0x80, 211, 7, 0, 100 << 32, 51 << 32, 51 << 32)
  assert peer.receive(struct.pack(">BBHIQQQ", 0x80, 211, 7, 0, 5, 0, 0)) is None and peer.offset is None  # not our question
  assert peer.receive(reply) is None and peer.offset == -50.0
  peer.offset = None
  assert peer.receive(reply) is None and peer.offset is None  # answered already


@pytest.mark.parametrize("packet", [b"", bytes(32), bytes([0x80, 210, 0, 7]), bytes([0x80, 210, 0, 7]) + bytes(29), bytes([0x80, 99, 0, 7]) + bytes(28)])
def test_timing_ignores_other_packets(packet):
  assert TimingPeer().receive(packet) is None


def test_clock_is_ntp_and_steady():
  import time
  assert abs((ntp_now() >> 32) - 2_208_988_800 - time.time()) < 5  # noqa: TID251 - wall time is the point
  assert ntp_now() <= ntp_now()
