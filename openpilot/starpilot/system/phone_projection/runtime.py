"""What the CarPlay and Android Auto runners share with projectiond."""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from openpilot.starpilot.system.phone_projection.audio import MusicOutput
from openpilot.starpilot.system.phone_projection.ipc import Touch
from openpilot.starpilot.system.phone_projection.settings import ROOT, Settings

STATE_DIR = ROOT / "state"
HOTSPOT_STATUS = Path("/tmp/starpilot-galaxy-hotspot-status.json")
HOTSPOT_INTERFACE = "galaxy0"
HOTSPOT_ADDRESS = "172.31.254.1"
MAX_TOUCHES = 2


@dataclass
class Context:
  publisher: object
  panel: tuple[int, int]
  settings: Callable[[], Settings]
  audio: MusicOutput
  bluez: object
  log: Callable[[str], None] = print
  fps: int = 30  # what CarPlay is asked for: the rate of the screen that shows it
  showing: str = ""  # the runner kind on screen right now, so the other one stops polling
  held_back: Callable[[], frozenset[str]] = frozenset  # car-only phones to leave alone while the car is off
  phone_joined: Callable[[str, str], None] = lambda address, ip: None  # a phone's Bluetooth address and hotspot IP
  stop: threading.Event = field(default_factory=threading.Event)


class NowPlayingState:
  """What the projected phone says is playing, merged from its partial updates; read by projectiond's status."""

  def __init__(self, clock: Callable[[], float] = time.time):  # noqa: TID251 epoch-ms anchors, like Spotify's
    self.clock = clock
    self.lock = threading.Lock()
    self.value: dict = {}

  def update(self, **fields) -> None:
    """title, artist, album, durationMs, status ('playing', 'paused' or ''), elapsedMs; None leaves a field as it was."""
    with self.lock:
      if fields.get("title") is not None and fields["title"] != self.value.get("title"):
        self.value = {"status": self.value.get("status", "")}  # a new song: drop the old one's artist, album and times
      self.value.update({key: value for key, value in fields.items() if value is not None})
      if fields.get("elapsedMs") is not None or fields.get("status") is not None:
        self.value["at"] = int(self.clock() * 1000)

  def clear(self) -> None:
    with self.lock:
      self.value = {}

  def raw(self, device: str) -> dict | None:
    with self.lock:
      return {**self.value, "device": device} if self.value.get("title") else None


@dataclass(frozen=True)
class Hotspot:
  ssid: str
  passphrase: str
  channel: int
  bssid: bytes

  @property
  def bssid_text(self) -> str:
    return ":".join(f"{b:02x}" for b in self.bssid)


def hotspot(status_path: Path = HOTSPOT_STATUS, settings_source=None, interface: str = HOTSPOT_INTERFACE) -> Hotspot | None:
  """The Galaxy hotspot phones join, or None while it is off."""
  try:
    status = json.loads(status_path.read_text())
    if not status.get("active") or time.monotonic() - float(status.get("updated", 0)) > 30:
      return None
    if settings_source is None:
      from openpilot.starpilot.galaxy.hotspot import HotspotSettings
      settings_source = HotspotSettings()
    config = settings_source.read()
    mac = Path(f"/sys/class/net/{interface}/address").read_text().strip()
    return Hotspot(config["ssid"], config["password"], int(status.get("channel") or 0), bytes.fromhex(mac.replace(":", "")))
  except (OSError, ValueError, KeyError, TypeError):
    return None


class TouchTracker:
  """Pointer ids from the screen mapped onto a phone's touch slots, with each slot's last position."""

  def __init__(self, slots: int = MAX_TOUCHES):
    self.slots: dict[int, int] = {}
    self.positions: dict[int, tuple[float, float]] = {}
    self.count = slots

  def apply(self, touch: Touch) -> tuple[int, bool] | None:
    """(slot, down) for this touch, or None when every slot is busy."""
    slot = self.slots.get(touch.pointer)
    if slot is None:
      if touch.kind != "down":
        return None
      free = [s for s in range(self.count) if s not in self.slots.values()]
      if not free:
        return None
      slot = self.slots[touch.pointer] = free[0]
    down = touch.kind in ("down", "move")
    self.positions[slot] = (touch.x, touch.y)
    if not down:
      self.slots.pop(touch.pointer, None)
    return slot, down

  def active(self) -> dict[int, tuple[float, float]]:
    return {slot: self.positions[slot] for slot in self.slots.values() if slot in self.positions}

  def reset(self) -> None:
    self.slots.clear()
    self.positions.clear()
