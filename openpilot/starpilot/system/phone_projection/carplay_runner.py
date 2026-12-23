"""Wireless CarPlay for projectiond: dial a paired iPhone over Bluetooth, hand it the hotspot, show its screen."""
from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path

from openpilot.starpilot.system.carplay.connection import (MEDIA_KEYS, CarPlayReceiver, CarPlaySession, forward_logs, handoff_config,
                                                           receiver_config)
from openpilot.starpilot.system.carplay.key_import import PRIVATE_DIR
from openpilot.starpilot.system.carplay.phone_audio import parse_now_playing
from openpilot.starpilot.system.carplay.phone_host.bluetooth_stream import open_iap2_stream
from openpilot.starpilot.system.carplay.phone_host.identity import AccessoryIdentity, ReceiverIdentity
from openpilot.starpilot.system.carplay.phone_iap2 import BluetoothSession, HandoffConfig, Message, MessageId, Progress, TunnelSession
from openpilot.starpilot.system.carplay.phone_pairing import PairedPhones
from openpilot.starpilot.system.phone_projection.audio import is_guidance
from openpilot.starpilot.system.phone_projection.bluez import pick_iphone
from openpilot.starpilot.system.phone_projection.guidance import LANE_GUIDANCE, ROUTE_GUIDANCE_MANEUVER_UPDATE, ROUTE_GUIDANCE_UPDATE, CarPlayGuidance
from openpilot.starpilot.system.phone_projection.guidance_log import GuidanceLog, nav_app
from openpilot.starpilot.system.phone_projection.ipc import Touch
from openpilot.starpilot.system.phone_projection.layout import carplay_size, carplay_width_mm
from openpilot.starpilot.system.phone_projection.microphone import MicrophoneFeed
from openpilot.starpilot.system.phone_projection.runtime import HOTSPOT_ADDRESS, STATE_DIR, Context, NowPlayingState, TouchTracker, hotspot
from openpilot.starpilot.system.phone_projection.video import CARPLAY_STREAM, VideoPipe

RETRY_SECONDS = 10.0
IDLE_SECONDS = 2.0
BLUETOOTH_TIMEOUT = 30.0
BOOTSTRAP_TIMEOUT = 45.0
NAME = "StarPilot"
LEGACY_STATE = Path("/data/carplay")
IAP2_MILESTONES: dict[int, str] = {
  MessageId.IDENTIFICATION_ACCEPTED: "identification accepted", MessageId.IDENTIFICATION_REJECTED: "identification rejected",
  MessageId.AUTH_SUCCEEDED: "authentication succeeded", MessageId.AUTH_FAILED: "authentication FAILED"}


def adopt_legacy_state(state: Path, legacy: Path = LEGACY_STATE) -> None:
  """Keep the identity the first test runs created, so the iPhone does not see a new car."""
  for name in ("airplay_identity.json", "pairings.json"):
    target = state / name
    if not target.exists() and os.access(legacy / name, os.R_OK):
      state.mkdir(mode=0o700, parents=True, exist_ok=True)
      shutil.copyfile(legacy / name, target)
      os.chmod(target, 0o600)


SPEECH_APP_STATE, SPEECH_SPEAKING, ENTITY_CONTROLLER = 1, 1, 1
SPEECH_STREAM = "carplay-speech"


def phone_speaking(params) -> bool | None:
  """Whether a modesChanged says the iPhone is speaking (a navigation prompt or Siri); None when it does not say."""
  states = params.get("appStates") if isinstance(params, dict) else None
  for state in states if isinstance(states, list) else []:
    if isinstance(state, dict) and state.get("appStateID") == SPEECH_APP_STATE:
      return state.get("entity") == ENTITY_CONTROLLER and state.get("speechMode") == SPEECH_SPEAKING
  return None


def speech_stream(name: str, speaking: bool) -> str:
  """Media audio sent while the iPhone says it is speaking is a prompt."""
  return SPEECH_STREAM if speaking and name == "media" else f"carplay-{name}"


class CarPlayRunner:
  kind = "carplay"
  waze = None  # WazeReader while Waze is the iPhone's navigation app
  waze_lock = threading.Lock()

  def __init__(self, ctx: Context, *, mfi_loader=lambda: AccessoryIdentity.load(PRIVATE_DIR), connect=None, hotspot_source=hotspot,
               server_factory=CarPlayReceiver, local_address=None, guidance_factory=None):
    self.ctx, self.mfi_loader, self.hotspot_source = ctx, mfi_loader, hotspot_source
    self.connect = connect or self._connect_bluetooth
    self.server_factory = server_factory
    self.local_address = local_address or ctx.bluez.adapter_address
    adopt_legacy_state(STATE_DIR)
    forward_logs(self._log)
    self.identity = ReceiverIdentity.load_or_create(STATE_DIR / "airplay_identity.json")
    self.pairings = PairedPhones(STATE_DIR / "pairings.json")
    self.state, self.message, self.phone = "starting", "", ""
    self.address = ""
    self.server = None
    self.server_key = None
    self.session: CarPlaySession | None = None
    self.link: BluetoothSession | None = None
    self.tunnel: TunnelSession | None = None
    self.handoff: HandoffConfig | None = None  # what Bluetooth identified with; the Wi-Fi tunnel identifies with it again
    self.guidance_factory = guidance_factory or (lambda: CarPlayGuidance(log=self.ctx.log))
    self.guidance: CarPlayGuidance | None = None
    self.trace: GuidanceLog | None = None
    self.trace_factory = GuidanceLog
    self.pipe: VideoPipe | None = None
    self.touches = TouchTracker()
    self.track = NowPlayingState()
    self.speaking = False
    self.audio_routes: dict[str, str] = {}
    self.lock = threading.Lock()
    self.joined = threading.Event()  # a session has started since the last Bluetooth connection
    self.thread = threading.Thread(target=self._run, name="projection-carplay", daemon=True)

  def start(self) -> CarPlayRunner:
    self.thread.start()
    return self

  @property
  def active(self) -> bool:
    return self.state == "active"

  def status(self) -> dict:
    return {"state": self.state, "message": self.message, "phone": self.phone}

  def _set(self, state: str, message: str = "") -> None:
    if (state, message) != (self.state, self.message):
      self.ctx.log(f"carplay: {state} {message}".rstrip())
    self.state, self.message = state, message

  # ---- connection loop ---------------------------------------------------------------------------------
  def _run(self) -> None:
    stop = self.ctx.stop
    while not stop.is_set():
      try:
        wait = self._attempt()
      except Exception as error:  # one failed attempt never ends CarPlay
        self._set("retrying", f"{type(error).__name__}: {error}")
        wait = RETRY_SECONDS
      stop.wait(wait)
    self.close()

  def _attempt(self) -> float:
    held = self.ctx.held_back()
    if self._session_alive() and self.address in held:
      session = self.session
      if session is not None:
        session.close()
      self._set("waiting_car", f"{self.phone or 'The iPhone'} connects again once the car is on.")
      return RETRY_SECONDS
    if self._session_alive() and self.server_key is not None and self.server_key[1] == (self.ctx.settings().audio == "music"):
      return IDLE_SECONDS  # showing already: skip the key, hotspot and Bluetooth lookups
    if self.ctx.showing not in ("", self.kind):
      return RETRY_SECONDS  # Android Auto has the screen; leave the iPhone alone until it is done
    try:
      mfi = self.mfi_loader()
    except (OSError, ValueError) as error:
      self._set("unavailable", "Add the CarPlay key in Galaxy under Phone Screen.")
      self.ctx.log(f"carplay: key unavailable: {error}")
      return 15.0
    spot = self.hotspot_source()
    if spot is None:
      self._set("waiting_hotspot", "Turn on the Galaxy hotspot so the iPhone can connect.")
      return RETRY_SECONDS
    settings = self.ctx.settings()
    devices = self.ctx.bluez.devices()
    iphone = pick_iphone([d for d in devices if d["address"] not in held], settings.iphone)
    if iphone is None:
      if pick_iphone(devices, settings.iphone) is not None:
        self._set("waiting_car", "Your iPhone connects once the car is on.")
      else:
        self._set("waiting_phone", "Pair your iPhone with the comma over Bluetooth.")
      return RETRY_SECONDS
    self.phone, self.address = iphone["name"], iphone["address"]
    self._ensure_server(spot, settings.audio == "music", mfi)
    if self._session_alive():
      return IDLE_SECONDS
    self._set("connecting", f"Connecting to {iphone['name']}…")
    self.handoff = handoff_config(NAME, self.identity, mfi, self.local_address(), spot, HOTSPOT_ADDRESS)
    self.joined.clear()
    link = BluetoothSession(self.connect(iphone["address"]), self.handoff)
    self.link = link
    bluetooth = threading.Thread(target=link.run, args=(BOOTSTRAP_TIMEOUT,), name="carplay-bluetooth", daemon=True)
    try:
      bluetooth.start()
      if not self._wait_for_session(bluetooth):
        self._set("retrying", f"{iphone['name']} did not join the hotspot.")
        return RETRY_SECONDS
      while (session := self.session) is not None and not self.ctx.stop.is_set():
        if session.closed.wait(0.5):
          break
        if self.address in self.ctx.held_back():
          session.close()
          self._set("waiting_car", f"{self.phone or 'The iPhone'} connects again once the car is on.")
          return RETRY_SECONDS
    finally:
      self.link = None
      link.close()
      if bluetooth.is_alive():
        bluetooth.join(2.0)
    self._set("retrying", "CarPlay disconnected.")
    return 3.0

  def _connect_bluetooth(self, address: str):
    from openpilot.starpilot.system.starport import sdp
    return open_iap2_stream(address, BLUETOOTH_TIMEOUT, self.ctx.stop, sdp)

  def _wait_for_session(self, bluetooth: threading.Thread) -> bool:
    """The iPhone gets one BOOTSTRAP_TIMEOUT to finish on Bluetooth and another, from its end, to arrive over Wi-Fi."""
    deadline = time.monotonic() + 2 * BOOTSTRAP_TIMEOUT
    while not self._session_alive() and time.monotonic() < deadline and not self.ctx.stop.is_set():
      if not bluetooth.is_alive():
        if self.joined.is_set():
          return True  # it came and went between two looks: try again soon rather than wait for it
        deadline = min(deadline, time.monotonic() + BOOTSTRAP_TIMEOUT)
      self.ctx.stop.wait(0.25)
    return self._session_alive()

  def _session_alive(self) -> bool:
    session = self.session
    return session is not None and not session.closed.is_set()

  def _ensure_server(self, spot, audio: bool, mfi) -> None:
    key = (spot.ssid, audio, self.ctx.panel)
    if self.server is not None and self.server_key == key:
      return
    if self.server is not None:
      self.server.close()
    size, width_mm = carplay_size(self.ctx.panel), carplay_width_mm(self.ctx.panel)
    config = receiver_config(NAME, self.identity, self.local_address(), size, width_mm, self.ctx.fps, HOTSPOT_ADDRESS)
    self.ctx.log(f"carplay: asking for {size[0]}x{size[1]} at {self.ctx.fps} fps, {width_mm} mm wide")
    self.server = self.server_factory(config, self.identity, self.pairings, mfi, self, self._log, audio=audio)
    self.server_key = key

  def _log(self, message: str) -> None:
    if "frames" not in message:
      self.ctx.log(f"carplay: {message}")

  # ---- receiver sink --------------------------------------------------------------------------------------
  def on_session_active(self, session) -> None:
    with self.lock:
      self.session = session
      if self.trace is None:
        self.trace = self.trace_factory(self.phone)
    self.joined.set()
    self.ctx.audio.request(not session.in_call and self.ctx.settings().audio == "music")
    self._set("active", f"{self.phone or 'iPhone'} connected")
    self.ctx.phone_joined(self.address, str(getattr(session, "peer", "") or ""))

  def on_event_ready(self, session) -> None:
    with self.lock:
      self.session = session
    session.request_keyframe()

  def on_video_config(self, codec: str, data: bytes) -> None:
    if codec != "h264":
      self.ctx.log(f"carplay: unsupported video codec {codec}")
      return
    with self.lock:
      if self.pipe is None:
        width, height = carplay_size(self.ctx.panel)
        self.pipe = VideoPipe(self.ctx.publisher, CARPLAY_STREAM, width, height, request_keyframe=self._keyframe, log=self.ctx.log,
                              shown=self.ctx.settings().show_screen)
      self.pipe.config(data)

  def on_video_frame(self, data: bytes) -> None:
    pipe = self.pipe
    if pipe is not None:
      pipe.submit(data)

  def on_iap_tunnel_open(self, session) -> None:
    """The iPhone moved iAP2 into the Wi-Fi session; identify on it again so route guidance keeps coming."""
    handoff = self.handoff
    trace = self.trace
    if handoff is None:
      if trace is not None:
        trace.event("tunnel_skipped", reason="no bootstrap identity")
      return
    seen: set[tuple[str, int]] = set()

    def traffic(direction: str, message_id: int, size: int) -> None:
      line = f"iap2 {direction} 0x{message_id:04x} bytes={size}"
      if trace is not None:
        if direction == "rx":
          trace.rx(message_id)
        elif message_id == MessageId.START_ROUTE_GUIDANCE:
          trace.event("iap2", message=line)
        if direction == "rx" and message_id in IAP2_MILESTONES:
          trace.event("iap2", message=f"iap2 {IAP2_MILESTONES[message_id]}")
      if (direction, message_id) not in seen:  # each message kind once, so periodic updates stay out of the log
        seen.add((direction, message_id))
        self._log(line)

    if trace is not None:
      trace.event("tunnel_open")

    tunnel = TunnelSession(session.send_iap, handoff, self._route_message, on_traffic=traffic)
    with self.lock:
      old, self.tunnel = self.tunnel, tunnel
    if old is not None:
      old.close()

    def run() -> None:
      result = tunnel.run()
      if trace is not None:
        trace.event("tunnel_closed", reason=result.end.value, identified=Progress.IDENTIFIED in result.progress,
                    authenticated=Progress.AUTHENTICATED in result.progress)
    threading.Thread(target=run, name="carplay-iap-tunnel-control", daemon=True).start()

  def on_iap_tunnel_data(self, data: bytes) -> None:
    tunnel = self.tunnel
    if tunnel is not None:
      tunnel.receive(data)

  def _route_message(self, message: Message) -> None:
    trace = self.trace
    if trace is not None:
      trace.raw(message.id, message.body)
    if message.id == MessageId.NOW_PLAYING:
      self.track.update(**parse_now_playing(message.body))
      return
    if message.id not in (ROUTE_GUIDANCE_UPDATE, ROUTE_GUIDANCE_MANEUVER_UPDATE, LANE_GUIDANCE):
      return
    with self.lock:
      if self.guidance is None:
        self.guidance = self.guidance_factory()
        self.guidance.trace = self.trace
      guidance = self.guidance
    guidance.handle_frame(message.id, message.body)
    self._follow_app(nav_app(guidance.app))

  def _follow_app(self, app: str) -> None:
    """Waze sends no route guidance, so its steps are read off its picture until another app takes over."""
    with self.waze_lock:   # an old and a new tunnel can both be delivering for a moment
      if not app or (app == "waze") == (self.waze is not None):
        return
      reader, self.waze = self.waze, None
      if reader is not None:
        reader.close()
        return
      try:
        from openpilot.starpilot.system.phone_projection.waze_screen import WazeGuidance, WazeReader
        self.waze = WazeReader(WazeGuidance(log=self.ctx.log, trace=self.trace), log=self.ctx.log).start()
        self.ctx.log("waze: reading its turns from the CarPlay picture")
      except Exception as error:
        self.ctx.log(f"waze: not reading: {type(error).__name__}: {error}")

  def now_playing(self) -> dict | None:
    """The iPhone's song for the now-playing card while it is the music source."""
    return self.track.raw("CarPlay")

  def media(self, action: str) -> None:
    session, key = self.session, MEDIA_KEYS.get(action)
    if session is not None and key is not None:
      session.send_media_key(key)

  def _end_tunnel(self) -> None:
    self.track.clear()
    with self.lock:
      tunnel, self.tunnel = self.tunnel, None
      guidance, self.guidance = self.guidance, None
      trace, self.trace = self.trace, None
    if tunnel is not None:
      tunnel.close()
    with self.waze_lock:   # after the tunnel, whose last message could still start one
      waze, self.waze = self.waze, None
    if waze is not None:
      waze.close()
    if guidance is not None:
      guidance.close()
    if trace is not None:
      trace.close("CarPlay disconnected")

  def on_call(self, session, active: bool) -> None:
    with self.lock:
      if session is not self.session:
        return
      self.ctx.audio.request(not active and self.ctx.settings().audio == "music")
      self.ctx.log("carplay: audio released for call" if active else "carplay: call ended")

  def on_command(self, kind: str, params) -> None:
    trace = self.trace
    if trace is not None:
      trace.event("airplay_command", type=kind, params=params)  # modesChanged shows when the phone runs turn-by-turn
    if kind in ("duckAudio", "unduckAudio"):
      self.ctx.audio.duck_audio(kind == "duckAudio")
    if kind == "modesChanged":
      speaking = phone_speaking(params)
      if speaking is not None and speaking != self.speaking:
        self.speaking = speaking
        if trace is not None:
          trace.event("audio_speaking", speaking=speaking)
    if kind.lower() in ("disablebluetooth", "disable-bluetooth"):
      link = self.link
      if link is not None:
        self.ctx.log("carplay: Wi-Fi took over; closing the Bluetooth link")
        threading.Thread(target=link.close, daemon=True).start()

  def on_audio(self, name: str, rate: int, channels: int, pcm: bytes) -> None:
    stream = speech_stream(name, self.speaking)
    if self.audio_routes.get(name) != stream:
      self.audio_routes[name] = stream
      trace = self.trace
      if trace is not None:
        trace.event("audio_route", stream=name, to=stream, rate=rate, channels=channels, guidance=is_guidance(stream))
    self.ctx.audio.write(stream, rate, channels, pcm)

  def open_microphone(self, send):
    """The comma's microphone (micd, 16 kHz mono) for Siri and dictation; the stream that asked stops it."""
    return MicrophoneFeed(send, log=self.ctx.log).start()

  def on_audio_stopped(self, name: str) -> None:
    self.audio_routes.pop(name, None)
    self.ctx.audio.stop(f"carplay-{name}")
    if name == "media":
      self.ctx.audio.stop(SPEECH_STREAM)

  def on_session_closed(self, session=None) -> None:
    with self.lock:
      if session is not None and self.session is not None and self.session is not session:
        return  # a stale connection ending; the newer session keeps its picture
      pipe, self.pipe, self.session = self.pipe, None, None
    self._end_tunnel()
    if pipe is not None:
      threading.Thread(target=pipe.close, daemon=True).start()
    self.ctx.audio.request(False)
    self.touches.reset()
    if self.state == "active":
      self._set("retrying", "CarPlay disconnected.")

  def _keyframe(self) -> None:
    session = self.session
    if session is not None:
      session.request_keyframe()

  # ---- input -----------------------------------------------------------------------------------------------
  def touch(self, touches: list[Touch]) -> None:
    session = self.session
    if session is None:
      return
    width, height = carplay_size(self.ctx.panel)
    for touch in touches:
      if touch.kind == "cancel":
        contacts = [(slot, x * width, y * height, False) for slot, (x, y) in self.touches.active().items()]
        self.touches.reset()
        if contacts:
          session.send_touch(contacts)
        continue
      result = self.touches.apply(touch)
      if result is None:
        continue
      slot, down = result
      contacts = [(s, x * width, y * height, True) for s, (x, y) in self.touches.active().items() if s != slot]
      session.send_touch(contacts + [(slot, touch.x * width, touch.y * height, down)])

  def show_picture(self, shown: bool) -> None:
    waze = self.waze
    if waze is not None:
      waze.paused = not shown  # nothing is decoded while hidden, so there are no turns to read
    pipe = self.pipe
    if pipe is not None:
      pipe.show(shown)

  def frames(self) -> int:
    pipe = self.pipe
    return pipe.published if pipe is not None else 0

  def problem(self) -> str:
    pipe = self.pipe
    return pipe.error if pipe is not None else ""

  def close(self) -> None:
    self._end_tunnel()
    if self.server is not None:
      self.server.close()
      self.server = None
    pipe, self.pipe = self.pipe, None
    if pipe is not None:
      pipe.close()
