"""What the receiver tells the phone about itself."""

import uuid
from dataclasses import dataclass
from typing import Any

from . import hid

SOURCE_VERSION = "950.7.1"

# Opaque: known to work together, but the meaning of each bit is unconfirmed.
FEATURES_WITH_AUDIO = 0x615653AEE2
FEATURES_AUDIO_BITS = 0x10004540A00
DISPLAY_FEATURES = 10
DISPLAY_TYPE = 110

PCM_ALL = 0xCFFC
PCM_VOICE = 0x4554
OPUS = 0x70000000
AAC_LC = 0xC00000

# (stream type, audio type, output formats, input formats)
_AUDIO_FORMATS: tuple[tuple[int, str, int, int], ...] = (
  (100, "compatibility", PCM_ALL, PCM_VOICE),
  (100, "default", PCM_ALL | OPUS, PCM_VOICE | OPUS),
  (100, "media", PCM_ALL, 0),
  (100, "telephony", PCM_VOICE | OPUS, PCM_VOICE | OPUS),
  (100, "speechRecognition", PCM_VOICE | OPUS, PCM_VOICE | OPUS),
  (100, "alert", PCM_ALL | OPUS, 0),
  (101, "compatibility", PCM_ALL, 0),
  (101, "default", PCM_ALL | OPUS, 0),
  (102, "media", AAC_LC, 0),
)


@dataclass(frozen=True)
class Display:
  width: int
  height: int
  width_mm: int
  height_mm: int
  max_fps: int = 30
  uuid: str = str(uuid.uuid5(uuid.NAMESPACE_DNS, "display.receiver.invalid"))

  def __post_init__(self) -> None:
    if not (1 <= self.width <= 0xFFFF and 1 <= self.height <= 0xFFFF):
      raise ValueError("display size must fit 16-bit touch coordinates")


@dataclass(frozen=True)
class ReceiverConfig:
  name: str
  receiver_id: str
  display: Display
  bluetooth_ids: tuple[str, ...] = ()
  right_hand_drive: bool = False
  host: str = "::"  # accepts IPv4 too
  port: int = 7000
  max_connections: int = 4
  handshake_timeout: float = 60.0  # seconds a connection may stay unverified

  def __post_init__(self) -> None:
    if self.max_connections < 2:
      raise ValueError("a reconnecting phone needs room next to its old connection")


def describe(config: ReceiverConfig, with_audio: bool) -> dict[str, Any]:
  """The /info reply."""
  info: dict[str, Any] = {
    "name": config.name,
    "manufacturer": "StarPilot",
    "model": "comma",
    "sourceVersion": SOURCE_VERSION,
    "deviceID": config.receiver_id,
    "bluetoothIDs": list(config.bluetooth_ids),
    "statusFlags": 4,
    "features": FEATURES_WITH_AUDIO if with_audio else FEATURES_WITH_AUDIO & ~FEATURES_AUDIO_BITS,
    "extendedFeatures": ["vocoderInfo", "enhancedRequestCarUI"],
    "rightHandDrive": config.right_hand_drive,
    "keepAliveLowPower": False,
    "keepAliveSendStatsAsBody": False,
    "modes": _modes(),
    "displays": [_display(config.display)],
    "hidDevices": [_hid_device(device, config.display) for device in hid.devices(config.display.width, config.display.height)],
  }
  if with_audio:
    info["audioFormats"] = [_audio_format(*row) for row in _AUDIO_FORMATS]
    info["audioLatencies"] = [_audio_latency(stream, kind) for stream, kind, _, _ in _AUDIO_FORMATS]
  return info


def _modes() -> dict[str, Any]:
  claim = {"transferType": 1, "transferPriority": 100, "takeConstraint": 100, "borrowConstraint": 100, "unborrowConstraint": 100}
  return {
    "resources": [{"resourceID": resource, **claim} for resource in (1, 2)],  # screen, main audio
    "appStates": [
      {"appStateID": 1, "speechMode": -1},
      {"appStateID": 2, "state": False},  # phone call
      {"appStateID": 3, "state": False},  # navigation
    ],
  }


def _display(display: Display) -> dict[str, Any]:
  whole = {"widthPixels": display.width, "heightPixels": display.height, "originXPixels": 0, "originYPixels": 0}
  return {
    "uuid": display.uuid,
    "type": DISPLAY_TYPE,
    "features": DISPLAY_FEATURES,
    "maxFPS": display.max_fps,
    "primaryInputDevice": 1,
    "widthPixels": display.width,
    "heightPixels": display.height,
    "widthPhysical": display.width_mm,
    "heightPhysical": display.height_mm,
    "uiAppearanceMode": 0,
    "uiAppearanceSetting": 0,
    "mapAppearanceMode": 0,
    "mapAppearanceSetting": 0,
    "initialViewArea": 0,
    "viewAreas": [{**whole, "safeArea": {**whole, "drawUIOutsideSafeArea": True}}],
  }


def _hid_device(device: hid.HidDevice, display: Display) -> dict[str, Any]:
  return {
    "uuid": device.uuid,
    "name": device.name,
    "displayUUID": display.uuid,
    "hidVendorID": 0,
    "hidProductID": device.product_id,
    "hidCountryCode": 0,
    "hidDescriptor": device.descriptor,
  }


def _audio_format(stream: int, kind: str, output: int, microphone: int) -> dict[str, Any]:
  entry: dict[str, Any] = {"type": stream, "audioType": kind, "audioOutputFormats": output}
  if microphone:
    entry["audioInputFormats"] = microphone
  return entry


def _audio_latency(stream: int, kind: str) -> dict[str, Any]:
  entry: dict[str, Any] = {"type": stream, "inputLatencyMicros": 0, "outputLatencyMicros": 0}
  if kind != "compatibility":
    entry["audioType"] = "default" if stream == 102 else kind
  return entry
