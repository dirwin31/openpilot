"""What we tell the phone about ourselves, and how that shrinks when it objects."""
from dataclasses import dataclass

from . import message as m
from .config import HandoffConfig
from .message import MessageId as Id

PROTOCOL_ID = 1
BLUETOOTH_COMPONENT = 1
WIRELESS_COMPONENT = 2
ROUTE_COMPONENT = 3

AUTHENTICATION = frozenset({Id.REQUEST_CERTIFICATE, Id.CERTIFICATE, Id.CHALLENGE, Id.SIGNATURE, Id.AUTH_FAILED, Id.AUTH_SUCCEEDED})


@dataclass(frozen=True, slots=True)
class Feature:
  """Updates we start and stop. Without its start or main update there is no point in it."""
  start: int
  update: int
  stop: int
  extras: frozenset[int] = frozenset()  # updates it can do without


NOW_PLAYING = Feature(Id.START_NOW_PLAYING, Id.NOW_PLAYING, Id.STOP_NOW_PLAYING)
ROUTE_GUIDANCE = Feature(Id.START_ROUTE_GUIDANCE, Id.ROUTE, Id.STOP_ROUTE_GUIDANCE, frozenset({Id.MANEUVER, Id.LANES}))
POWER = Feature(Id.START_POWER, Id.POWER, Id.STOP_POWER)
COMMUNICATIONS = Feature(Id.START_COMMUNICATIONS, Id.COMMUNICATIONS, Id.STOP_COMMUNICATIONS)
CALL_STATE = Feature(Id.START_CALL_STATE, Id.CALL_STATE, Id.STOP_CALL_STATE)
FEATURES = (NOW_PLAYING, ROUTE_GUIDANCE, POWER, COMMUNICATIONS, CALL_STATE)


@dataclass(frozen=True, slots=True)
class Capabilities:
  """Parameters 6 and 7. The identification messages themselves are not listed."""
  sends: frozenset[int] = frozenset({
    Id.CERTIFICATE, Id.SIGNATURE, Id.WIFI, Id.START_SESSION,
    *(feature.start for feature in FEATURES), *(feature.stop for feature in FEATURES),
  })
  receives: frozenset[int] = frozenset({
    Id.REQUEST_CERTIFICATE, Id.CHALLENGE, Id.AUTH_FAILED, Id.AUTH_SUCCEEDED,
    Id.WIRELESS_AVAILABILITY, Id.TRANSPORT_IDENTIFIER, Id.REQUEST_WIFI, Id.START_SESSION_AVAILABLE,
    Id.ACCESSORY_SESSION_STARTED, Id.ACCESSORY_SESSION_STOPPED,
    *(feature.update for feature in FEATURES), *ROUTE_GUIDANCE.extras,
  })

  def without(self, sends: frozenset[int], receives: frozenset[int]) -> "Capabilities | None":
    """What is left after a refusal, or None if asking again would be pointless."""
    if (sends | receives) & AUTHENTICATION or not (sends & self.sends or receives & self.receives):
      return None
    for feature in FEATURES:
      if {feature.start, feature.update} & (sends | receives):
        sends |= {feature.start, feature.stop}
        receives |= {feature.update} | feature.extras
    return Capabilities(self.sends - sends, self.receives - receives)


def identification(config: HandoffConfig, capabilities: Capabilities) -> m.Message:
  accessory = config.accessory
  parameters = [
    m.text(0, accessory.name),
    m.text(1, accessory.model),
    m.text(2, accessory.manufacturer),
    m.text(3, accessory.serial),
    m.text(4, accessory.firmware),
    m.text(5, accessory.hardware),
    m.u16(6, *sorted(capabilities.sends)),
    m.u16(7, *sorted(capabilities.receives)),
    m.u8(8, 0),
    m.u16(9, 20),
    m.group(10, m.u8(0, PROTOCOL_ID), m.text(1, accessory.protocol_name), m.u8(2, 0)),
    m.text(12, accessory.language),
    m.text(13, accessory.language),
    _bluetooth_component(accessory.name, accessory.bluetooth_address),
    _wireless_component(config.wifi.name),
  ]
  if Id.START_ROUTE_GUIDANCE in capabilities.sends:
    parameters.append(_route_component(accessory.name))
  return m.Message.of(Id.IDENTIFICATION, *parameters)


# The three components carry the spec's opaque values: known to work, meaning unconfirmed.

def _bluetooth_component(name: str, address: bytes) -> bytes:
  return m.group(17, m.u16(0, BLUETOOTH_COMPONENT), m.text(1, name), m.flag(2), m.raw(3, address), m.text(4, name), m.flag(5))


def _wireless_component(network: str) -> bytes:
  return m.group(24, m.u16(0, WIRELESS_COMPONENT), m.text(1, network), m.flag(2), m.u16(3, 1), m.flag(4), m.flag(5))


def _route_component(name: str) -> bytes:
  limits = {2: 64, 4: 64, 6: 8, 7: 64, 8: 8}
  return m.group(30, m.u16(0, ROUTE_COMPONENT), m.text(1, name), *(m.u16(ident, value) for ident, value in limits.items()))
