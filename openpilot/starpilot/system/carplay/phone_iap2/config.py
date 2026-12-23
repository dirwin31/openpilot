"""What the host supplies. Sensitive fields stay out of repr() and out of error text."""
import ipaddress
from dataclasses import dataclass, field
from typing import Protocol

WPA2 = 2
MAX_TEXT_BYTES = 255


class Signer(Protocol):
  """Called on the thread that runs the session, never while a lock is held."""

  def certificate(self) -> bytes: ...

  def sign(self, digest: bytes) -> bytes:
    """Signs the 32 bytes as they are; they already are a digest."""
    ...


def _check(valid: bool, what: str) -> None:
  if not valid:
    raise ValueError(f"invalid {what}")


def _is_text(value: str, least: int = 1, most: int = MAX_TEXT_BYTES) -> bool:
  try:
    return least <= len(value.encode()) <= most and "\0" not in value
  except UnicodeEncodeError:
    return False


@dataclass(frozen=True, slots=True)
class Accessory:
  name: str
  model: str
  manufacturer: str
  serial: str = field(repr=False)
  firmware: str
  hardware: str
  bluetooth_address: bytes = field(repr=False)
  protocol_name: str = "com.starpilot.projection"
  language: str = "en"

  def __post_init__(self) -> None:
    for what in ("name", "model", "manufacturer", "serial", "firmware", "hardware", "protocol_name", "language"):
      _check(_is_text(getattr(self, what)), what)
    _check(len(self.bluetooth_address) == 6, "Bluetooth address")


@dataclass(frozen=True, slots=True)
class WifiNetwork:
  name: str = field(repr=False)
  passphrase: str = field(repr=False)
  channel: int
  access_point: bytes | None = field(default=None, repr=False)
  security: int = WPA2

  def __post_init__(self) -> None:
    _check(_is_text(self.name, most=32), "network name")
    _check(0 <= self.security <= 255, "security")
    _check(_is_text(self.passphrase, least=8 if self.security == WPA2 else 0, most=64), "passphrase")
    _check(0 <= self.channel <= 255, "channel")  # 0 means unknown
    _check(self.access_point is None or len(self.access_point) == 6, "access point address")


@dataclass(frozen=True, slots=True)
class Receiver:
  address: str = field(repr=False)
  port: int
  identifier: str = field(repr=False)
  public_key: bytes = field(repr=False)
  source_version: str = "950.7.1"

  def __post_init__(self) -> None:
    try:
      ipaddress.ip_address(self.address)
    except ValueError:
      raise ValueError("invalid receiver address") from None
    _check(1 <= self.port <= 65535, "port")
    _check(_is_text(self.identifier), "receiver identifier")
    _check(len(self.public_key) == 32, "public key")
    _check(_is_text(self.source_version), "source version")


@dataclass(frozen=True, slots=True)
class HandoffConfig:
  accessory: Accessory
  wifi: WifiNetwork
  receiver: Receiver
  signer: Signer = field(repr=False)
