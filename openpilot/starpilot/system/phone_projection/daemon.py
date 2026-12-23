"""projectiond: CarPlay and Android Auto phones shown beside the comma's own screen.

Runs while phone projection is turned on. Phones reach the comma over Bluetooth, then join the Galaxy
hotspot for video. Pictures are decoded in hardware and published on VisionIPC; the 3X UI and the
StarPort car renderer draw them in half the screen and send touches back.
"""
from __future__ import annotations

import os
import select
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

from openpilot.starpilot.system.phone_projection import ipc, settings as projection_settings
from openpilot.starpilot.system.phone_projection.audio import MusicOutput, music_library_dir
from openpilot.starpilot.system.phone_projection.layout import android_crop, android_mode, carplay_size, panel_size, phone_fps
from openpilot.starpilot.system.phone_projection.runtime import Context
from openpilot.starpilot.system.phone_projection.video import ANDROID_STREAM, CARPLAY_STREAM, VideoPublisher

STATUS_INTERVAL = 1.0
SETTINGS_INTERVAL = 0.5  # the show/hide toggle should feel immediate
SHUTDOWN_TIMEOUT = 5.0


LOG_PATH = projection_settings.ROOT / "logs" / "projectiond.log"
LOG_ROTATE_BYTES = 256 << 10  # one older file is kept as projectiond.1.log
_log_lock = threading.Lock()


def append_log(line: str, path: Path = LOG_PATH, rotate_bytes: int = LOG_ROTATE_BYTES) -> None:
  """Keep the daemon's lines on disk for the StarPort log bundle; a full or read-only disk never stops projection."""
  with _log_lock:
    try:
      path.parent.mkdir(parents=True, exist_ok=True)
      if path.exists() and path.stat().st_size >= rotate_bytes:
        os.replace(path, path.with_name(f"{path.stem}.1{path.suffix}"))
      with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    except OSError:
      pass


def log(message: str) -> None:
  print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)
  append_log(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {message}")


def forward_input(send, *args) -> None:
  """Send a touch or media key to the phone. The phone can drop mid-send (Wi-Fi loss, its projection app dying), and
  the session's own reader closes that session; a failed send here must never take projectiond down with it."""
  try:
    send(*args)
  except Exception as error:
    log(f"phone input not sent: {type(error).__name__}: {error}")


def route_touches(active, pending: list, shown: bool, show: bool) -> None:
  """Forward touches while the picture shows. Hiding lifts every finger, and touches the screens still send are dropped."""
  if pending and shown:
    forward_input(active.touch, pending)
  if shown and not show:
    forward_input(active.touch, [ipc.Touch("cancel", 0, 0, 0)])
  forward_input(active.show_picture, show)


def ensure_audio_libraries() -> None:
  """The music server's client library ships in the Spotify bundle; load it like the music relays do."""
  library = str(music_library_dir())
  current = os.environ.get("LD_LIBRARY_PATH", "")
  if library not in current.split(":") and os.path.isdir(library):
    os.environ["LD_LIBRARY_PATH"] = ":".join(filter(None, (library, current)))
    os.execv(sys.executable, [sys.executable, "-m", "openpilot.starpilot.system.phone_projection.daemon"])


def device_type() -> str:
  try:
    from openpilot.common.hardware import HARDWARE
    return HARDWARE.get_device_type()
  except Exception:
    return "tici"


class SettingsCache:
  def __init__(self):
    self.value = projection_settings.load()
    self.loaded = time.monotonic()

  def __call__(self) -> projection_settings.Settings:
    if time.monotonic() - self.loaded > SETTINGS_INTERVAL:
      self.value = projection_settings.load()
      self.loaded = time.monotonic()
    return self.value


def build_status(settings, panel, runners, active) -> dict:
  status = {"enabled": settings.enabled, "shown": settings.show_screen, "side": settings.side, "audio": settings.audio, "panel": list(panel),
            "kind": "", "state": "waiting", "message": "", "phone": ""}
  carplay, android = runners.get("carplay"), runners.get("android")
  for runner in (carplay, android):
    if runner is not None:
      status[f"{runner.kind}"] = runner.status()
  if active is not None:
    status.update(kind=active.kind, state="active", phone=active.status()["phone"], message=active.problem())
    now_playing = getattr(active, "now_playing", None)
    if now_playing is not None and (track := now_playing()) is not None:
      status["nowPlaying"] = track
    if active.kind == "carplay":
      status.update(stream=CARPLAY_STREAM, frame=list(carplay_size(panel)), crop=[0, 0, *carplay_size(panel)], frames=active.frames())
    else:
      status.update(stream=ANDROID_STREAM, frame=list(android_mode(panel)[1]), crop=list(android_crop(panel)), frames=active.frames())
  else:
    waiting = [r.status() for r in (carplay, android) if r is not None]
    connecting = next((s for s in waiting if s["state"] == "connecting"), None)
    status["state"] = "connecting" if connecting else "waiting"
    status["message"] = (connecting or {}).get("message") or "Connect your iPhone or Android phone."
  if not runners and settings.preferred_kind == "android":
    status["message"] = "Android Auto is unavailable on this build."
    status["android"] = {"state": "unavailable", "message": status["message"]}
  return status


def main() -> int:
  ensure_audio_libraries()
  settings = SettingsCache()
  device = device_type()
  panel = ipc.read_target() or panel_size(device)
  from openpilot.starpilot.system.phone_projection.decoder import nv12_layout
  publisher = VideoPublisher({CARPLAY_STREAM: nv12_layout(*carplay_size(panel)), ANDROID_STREAM: nv12_layout(*android_mode(panel)[1])})
  from msgq.visionipc import VisionIpcClient
  pictures = {stream: VisionIpcClient(ipc.VIPC_NAME, stream, conflate=True) for stream in publisher.layouts}
  from openpilot.starpilot.system.phone_projection.bluez import Bluez
  ctx = Context(publisher=publisher, panel=panel, settings=settings, audio=MusicOutput(log=log), bluez=Bluez(), log=log,
                fps=phone_fps(device))
  from openpilot.starpilot.system.phone_projection.car_only import CarOnlyKeeper
  keeper = CarOnlyKeeper(ctx.bluez, settings, log=log)
  ctx.held_back, ctx.phone_joined = keeper.held_back, keeper.remember_wifi
  keeper.start(ctx.stop)
  signal.signal(signal.SIGTERM, lambda *_: ctx.stop.set())
  signal.signal(signal.SIGINT, lambda *_: ctx.stop.set())
  touches = ipc.TouchReceiver()
  runners = {}
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner
  preferred = settings().preferred_kind
  if preferred != "android":
    runners["carplay"] = CarPlayRunner(ctx).start()
  try:
    if preferred != "iphone":
      from openpilot.starpilot.system.phone_projection.android.runner import AndroidAutoRunner
      runners["android"] = AndroidAutoRunner(ctx).start()
  except ImportError as error:
    log(f"android auto unavailable: {error}")
  log(f"projectiond started panel={panel[0]}x{panel[1]} side={settings().side} audio={settings().audio}")
  last_status = 0.0
  active = None
  shown = settings().show_screen

  def media(action: str) -> None:
    control = getattr(active, "media", None)
    if control is not None:
      forward_input(control, action)

  def replay_picture():
    if active is not None and active.frames():
      stream = CARPLAY_STREAM if active.kind == "carplay" else ANDROID_STREAM
      publisher.replay(stream, pictures[stream])

  try:
    while not ctx.stop.is_set():
      active = next((r for r in runners.values() if r.active), None)
      ctx.showing = active.kind if active is not None else ""
      pending = touches.drain(replay_picture, media)
      show = settings().show_screen
      if active is not None:
        route_touches(active, pending, shown, show)
      if show != shown:
        shown = show
        last_status = 0.0  # tell the screens now
        log(f"phone picture {'shown' if shown else 'hidden'}")
      now = time.monotonic()
      if now - last_status >= STATUS_INTERVAL:
        last_status = now
        ipc.write_status({**build_status(settings(), panel, runners, active), "carOn": keeper.car_on, "phones": keeper.phones})
        if not settings().enabled:
          log("phone projection turned off")
          break
        if active is None and preferred != settings().preferred_kind:
          break  # manager restarts the daemon with the selected phone protocol
        target = ipc.read_target() or panel_size(device)
        if target != panel:
          log(f"phone half is now {target[0]}x{target[1]}; restarting at that size")
          break
      try:
        select.select([touches], [], [], max(0.0, min(0.25, last_status + STATUS_INTERVAL - time.monotonic())))
      except (OSError, ValueError):
        ctx.stop.wait(0.01)
  finally:
    ctx.stop.set()
    for runner in runners.values():
      threading.Thread(target=runner.close, daemon=True).start()
    try:
      ipc.STATUS_PATH.unlink()
    except OSError:
      pass
    cleanup = threading.Thread(target=shutdown, args=(ctx, touches, keeper), daemon=True)
    cleanup.start()
    cleanup.join(SHUTDOWN_TIMEOUT)
  return 0


def shutdown(ctx, touches, keeper) -> None:
  keeper.release()
  ctx.audio.close()
  touches.close()
  ctx.bluez.close()


if __name__ == "__main__":
  # ensure_audio_libraries re-executes this module outside the manager's launcher, so nothing else records a crash
  try:
    sys.exit(main())
  except Exception:
    log("projectiond crashed:\n" + traceback.format_exc().rstrip())
    raise
