"""Car-only phones: left alone while the car is off, so they stay on home Wi-Fi."""
from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.starpilot.galaxy.hotspot import INTERFACE, hold_phones
from openpilot.starpilot.system.phone_projection.bluez import HFP_AG_UUID, HSP_AG_UUID, IAP2_UUID
from openpilot.starpilot.system.phone_projection.runtime import STATE_DIR

OFF_GRACE_S = 30.0
TICK_S = 1.0
PHONES_S = 5.0
ARP = Path("/proc/net/arp")


class Ignition:
  """Car on from panda ignition, not onroad."""

  def __init__(self, messages=None, clock: Callable[[], float] = time.monotonic, grace: float = OFF_GRACE_S):
    self.messages, self.clock, self.grace = messages, clock, grace
    self.last_on = float("-inf")
    self.lock = threading.Lock()

  def on(self) -> bool:
    with self.lock:
      try:
        if self.messages is None:
          from openpilot.cereal import messaging
          self.messages = messaging.SubMaster(["pandaStates"])
          for _ in range(3):  # a restart mid-drive must not read as car off
            self.messages.update(1000)
            if self.messages.seen["pandaStates"]:
              break
        sm = self.messages
        sm.update(0)
        if sm.alive["pandaStates"] and any(p.ignitionLine or p.ignitionCan for p in sm["pandaStates"]):
          self.last_on = self.clock()
      except Exception:
        pass
      return self.clock() - self.last_on < self.grace


def wifi_address(ip: str, arp: Path = ARP, interface: str = INTERFACE) -> str:
  try:
    for line in arp.read_text().splitlines()[1:]:
      fields = line.split()
      if len(fields) >= 6 and fields[0] == ip and fields[5] == interface and fields[3] != "00:00:00:00:00:00":
        return fields[3].lower()
  except OSError:
    pass
  return ""


def _load(path: Path):
  try:
    return json.loads(path.read_text())
  except (OSError, ValueError):
    return None


def _save(path: Path, value) -> None:
  path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  tmp = path.with_suffix(".tmp")
  tmp.write_text(json.dumps(value))
  os.replace(tmp, path)


def phone_kind(device: dict) -> str:
  if IAP2_UUID in device["uuids"]:
    return "iphone"
  if HFP_AG_UUID in device["uuids"] or HSP_AG_UUID in device["uuids"]:
    return "android"
  return ""


class CarOnlyKeeper:
  """Blocks car-only phones in Bluetooth and on the hotspot while the car is off."""

  def __init__(self, bluez, settings, log: Callable[[str], None] = print, ignition: Ignition | None = None,
               state_dir: Path = STATE_DIR, hold: Callable[[list[str]], None] = hold_phones,
               clock: Callable[[], float] = time.monotonic):
    self.bluez, self.settings, self.log, self.hold, self.clock = bluez, settings, log, hold, clock
    self.ignition = ignition or Ignition()
    self.blocked_path, self.wifi_path = state_dir / "car_only_blocked.json", state_dir / "car_only_wifi.json"
    saved = _load(self.blocked_path)
    self.blocked: set[str] = {str(a) for a in saved} if isinstance(saved, list) else set()
    wifi = _load(self.wifi_path)
    self.wifi: dict[str, str] = {str(k): str(v) for k, v in wifi.items()} if isinstance(wifi, dict) else {}
    self.held: frozenset[str] = frozenset()
    self.car_on = True
    self.phones: list[dict] = []
    self.phones_at = float("-inf")
    self.stopped = False
    self.lock = threading.RLock()

  def held_back(self) -> frozenset[str]:
    return self.held

  def remember_wifi(self, address: str, ip: str) -> None:
    mac = wifi_address(ip) if ip else ""
    if not address or not mac:
      return
    with self.lock:
      if self.wifi.get(address) != mac:
        self.wifi[address] = mac
        _save(self.wifi_path, self.wifi)
        self.log(f"car only: {address} uses {mac} on the hotspot")

  def tick(self) -> None:
    with self.lock:
      if not self.stopped:
        self._tick()

  def _tick(self) -> None:
    settings = self.settings()
    self.car_on = self.ignition.on()
    held = frozenset() if self.car_on else frozenset(settings.car_only)
    if held != self.held:
      self.log(f"car only: car {'on' if self.car_on else 'off'}, holding back {sorted(held) or 'no phones'}")
    self.held = held
    devices = None
    if held != self.blocked or self.clock() - self.phones_at >= PHONES_S:
      devices = self.bluez.devices()
      self.phones = [{"address": d["address"], "name": d["name"], "kind": kind} for d in devices
                     if d["paired"] and (kind := phone_kind(d))]
      self.phones_at = self.clock()
    if held != self.blocked and devices is not None:
      self._block(held, {d["address"]: d["path"] for d in devices})
    self.hold(sorted({self.wifi[a] for a in held if a in self.wifi}))

  def _block(self, held: frozenset[str], paths: dict[str, str]) -> None:
    before = set(self.blocked)
    for address in sorted(self.blocked | held):
      want = address in held
      if (address in self.blocked) == want:
        continue
      path = paths.get(address)
      try:
        if path is not None:
          self.bluez.set_blocked(path, want)
        if want and path is not None:
          self.blocked.add(address)
        elif not want:
          self.blocked.discard(address)
      except Exception as error:
        self.log(f"car only: could not {'block' if want else 'unblock'} {address}: {error}")
    if self.blocked != before:
      _save(self.blocked_path, sorted(self.blocked))

  def run(self, stop: threading.Event) -> None:
    while not stop.is_set():
      try:
        self.tick()
      except Exception as error:
        self.log(f"car only: {type(error).__name__}: {error}")
      stop.wait(TICK_S)

  def start(self, stop: threading.Event) -> CarOnlyKeeper:
    try:
      self.tick()  # before the runners start
    except Exception as error:
      self.log(f"car only: {type(error).__name__}: {error}")
    threading.Thread(target=self.run, args=(stop,), name="projection-car-only", daemon=True).start()
    return self

  def release(self) -> None:
    with self.lock:
      self.stopped, self.held = True, frozenset()
      try:
        self.hold([])
      except OSError:
        pass
      if self.blocked:
        try:
          self._block(frozenset(), {d["address"]: d["path"] for d in self.bluez.devices()})
        except Exception as error:
          self.log(f"car only: could not release phones: {error}")
