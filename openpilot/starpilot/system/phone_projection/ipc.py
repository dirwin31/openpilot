"""What projectiond tells the UIs (a status file) and what they send back (touches on a datagram socket)."""
from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import dataclass
from pathlib import Path

STATUS_PATH = Path("/tmp/starpilot-projection.json")
TARGET_PATH = Path("/tmp/starpilot-projection-target.json")  # the phone half of the car screen, in output pixels
TOUCH_SOCKET = "/tmp/starpilot-projection-touch.sock"
VIPC_NAME = "projectiond"
STATUS_MAX_AGE = 5.0
TARGET_MAX_AGE = 60.0  # the car renderer refreshes it; longer than a renderer restart, so only a gone car expires it
TOUCH_KINDS = ("down", "move", "up", "cancel")
MEDIA_PREFIX = b"media:"
MEDIA_ACTIONS = ("play_pause", "play", "pause", "next", "previous")  # what the now-playing card can ask the phone for


def write_status(status: dict, path: Path = STATUS_PATH) -> None:
  tmp = path.with_name(path.name + ".tmp")
  tmp.write_text(json.dumps({**status, "updated": time.monotonic()}, separators=(",", ":")))
  os.chmod(tmp, 0o644)
  os.replace(tmp, path)


def write_target(size: tuple[int, int], path: Path = TARGET_PATH) -> None:
  tmp = path.with_name(path.name + ".tmp")
  tmp.write_text(json.dumps({"width": int(size[0]), "height": int(size[1])}))
  os.chmod(tmp, 0o644)
  os.replace(tmp, path)


def touch_target(path: Path = TARGET_PATH) -> None:
  try:
    os.utime(path)
  except OSError:
    pass


def read_target(path: Path = TARGET_PATH, max_age: float = TARGET_MAX_AGE) -> tuple[int, int] | None:
  try:
    if time.time() - path.stat().st_mtime > max_age:  # noqa: TID251 file times are wall clock
      return None
    value = json.loads(path.read_text())
    width, height = int(value["width"]), int(value["height"])
  except (OSError, ValueError, KeyError, TypeError):
    return None
  if not (64 <= width <= 4096 and 64 <= height <= 4096) or width % 2 or height % 2:
    return None
  return width, height


def clear_target(path: Path = TARGET_PATH) -> None:
  try:
    path.unlink()
  except OSError:
    pass


class StatusReader:
  """Cheap per-frame status: re-reads the file only when it changes, and ignores a stale one."""

  def __init__(self, path: Path = STATUS_PATH, max_age: float = STATUS_MAX_AGE):
    self.path, self.max_age = path, max_age
    self.mtime = 0.0
    self.value: dict = {}
    self.checked = 0.0

  def read(self, now: float | None = None) -> dict:
    now = time.monotonic() if now is None else now
    if now - self.checked >= 0.25:
      self.checked = now
      try:
        mtime = self.path.stat().st_mtime
        if mtime != self.mtime:
          self.mtime = mtime
          self.value = json.loads(self.path.read_text())
      except (OSError, ValueError):
        self.value = {}
    if not self.value or now - float(self.value.get("updated", 0)) > self.max_age:
      return {}
    return self.value


@dataclass(frozen=True)
class Touch:
  kind: str
  pointer: int
  x: float  # 0..1 across the phone picture
  y: float


class TouchSender:
  def __init__(self, path: str = TOUCH_SOCKET):
    self.path = path
    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    self.sock.setblocking(False)

  def send(self, touch: Touch) -> None:
    try:
      self.sock.sendto(json.dumps([touch.kind, touch.pointer, round(touch.x, 5), round(touch.y, 5)]).encode(), self.path)
    except OSError:
      pass

  def send_media(self, action: str) -> None:
    if action in MEDIA_ACTIONS:
      try:
        self.sock.sendto(MEDIA_PREFIX + action.encode(), self.path)
      except OSError:
        pass

  def request_picture(self) -> None:
    try:
      self.sock.sendto(b"picture", self.path)
    except OSError:
      pass

  def close(self) -> None:
    self.sock.close()


def send_media(action: str, path: str = TOUCH_SOCKET) -> None:
  """Ask the projected phone to play, pause or skip (the now-playing card's buttons)."""
  sender = TouchSender(path)
  try:
    sender.send_media(action)
  finally:
    sender.close()


class TouchReceiver:
  def __init__(self, path: str = TOUCH_SOCKET):
    self.path = path
    try:
      os.unlink(path)
    except FileNotFoundError:
      pass
    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    self.sock.bind(path)
    os.chmod(path, 0o666)
    self.sock.setblocking(False)

  def fileno(self) -> int:
    return self.sock.fileno()

  def drain(self, on_picture=None, on_media=None) -> list[Touch]:
    touches = []
    while True:
      try:
        data = self.sock.recv(256)
      except (BlockingIOError, OSError):
        return touches
      if data == b"picture":
        if on_picture is not None:
          on_picture()
        continue
      if data.startswith(MEDIA_PREFIX):
        action = data[len(MEDIA_PREFIX):].decode(errors="replace")
        if on_media is not None and action in MEDIA_ACTIONS:
          on_media(action)
        continue
      try:
        kind, pointer, x, y = json.loads(data)
        if kind in TOUCH_KINDS:
          touches.append(Touch(kind, int(pointer), min(max(float(x), 0.0), 1.0), min(max(float(y), 0.0), 1.0)))
      except (ValueError, TypeError):
        continue

  def close(self) -> None:
    self.sock.close()
    try:
      os.unlink(self.path)
    except OSError:
      pass
