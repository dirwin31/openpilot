"""Wireless CarPlay for projectiond: dial a paired iPhone over Bluetooth, hand it the hotspot, show its screen."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import threading
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from openpilot.starpilot.system.carplay.airplay.info import MEDIA_KEYS, ReceiverConfig
from openpilot.starpilot.system.carplay.airplay.pairing import PairingStore
from openpilot.starpilot.system.carplay.airplay.session import AirPlayServer, avcc_to_annexb
from openpilot.starpilot.system.carplay.iap2.control import Identification, WirelessControl, WirelessEndpoint
from openpilot.starpilot.system.carplay.iap2.now_playing import NOW_PLAYING_UPDATE, parse_update
from openpilot.starpilot.system.carplay.iap2.session import Iap2Session
from openpilot.starpilot.system.carplay.iap2.tunnel import TunnelLink
from openpilot.starpilot.system.carplay.mfi import MfiIdentity
from openpilot.starpilot.system.phone_projection.audio import is_guidance
from openpilot.starpilot.system.phone_projection.bluez import IAP2_UUID, pick_iphone
from openpilot.starpilot.system.phone_projection.guidance import LANE_GUIDANCE, ROUTE_GUIDANCE_MANEUVER_UPDATE, ROUTE_GUIDANCE_UPDATE, CarPlayGuidance
from openpilot.starpilot.system.phone_projection.guidance_log import GuidanceLog, nav_app
from openpilot.starpilot.system.phone_projection.ipc import Touch
from openpilot.starpilot.system.phone_projection.layout import carplay_size, carplay_width_mm
from openpilot.starpilot.system.phone_projection.microphone import MicrophoneFeed
from openpilot.starpilot.system.phone_projection.runtime import HOTSPOT_ADDRESS, STATE_DIR, Context, NowPlayingState, TouchTracker, hotspot
from openpilot.starpilot.system.phone_projection.video import CARPLAY_STREAM, VideoPipe

AIRPLAY_PORT = 7000
LEGACY_STATE = Path("/data/carplay")
RETRY_SECONDS = 10.0
IDLE_SECONDS = 2.0
BOOTSTRAP_TIMEOUT = 45.0
TUNNEL_TIMEOUT = 24 * 3600.0
NAME = "StarPilot"


class AirPlayIdentity:
  """Our own Ed25519 receiver identity (not the Apple accessory key), kept across runs."""

  def __init__(self, path: Path):
    try:
      saved = json.loads(path.read_text())
      self.private = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(saved["private"]))
      self.pairing_id = saved["pairing_id"]
    except (OSError, ValueError, KeyError):
      self.private = ed25519.Ed25519PrivateKey.generate()
      self.pairing_id = str(uuid.uuid4()).upper()
      raw = self.private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
      path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
      with os.fdopen(fd, "w") as f:
        json.dump({"private": raw.hex(), "pairing_id": self.pairing_id}, f)
    self.public = self.private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

  @property
  def device_id(self) -> str:
    digest = bytearray(hashlib.sha256(self.public).digest()[:6])
    digest[0] = (digest[0] & 0xFC) | 0x02
    return ":".join(f"{b:02X}" for b in digest)


def adopt_legacy_state(state: Path, legacy: Path = LEGACY_STATE) -> None:
  """Keep the identity the first test runs created, so the iPhone does not see a new car."""
  for name in ("airplay_identity.json", "pairings.json"):
    target = state / name
    if not target.exists() and os.access(legacy / name, os.R_OK):
      state.mkdir(mode=0o700, parents=True, exist_ok=True)
      shutil.copyfile(legacy / name, target)
      os.chmod(target, 0o600)


def iap2_socket(address: str, timeout: float = 15.0) -> socket.socket:
  from openpilot.starpilot.system.starport.sdp import SDP_PSM, build_request, parse_response, rfcomm_channel
  sdp = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
  sdp.settimeout(timeout)
  try:
    sdp.connect((address, SDP_PSM))
    collected, continuation = bytearray(), b""
    for _ in range(8):
      sdp.send(build_request(continuation, service=uuid.UUID(IAP2_UUID)))
      attributes, continuation = parse_response(sdp.recv(4096))
      collected += attributes
      if not continuation:
        break
  finally:
    sdp.close()
  channel = rfcomm_channel(bytes(collected))
  if channel is None:
    raise OSError("The iPhone does not offer CarPlay over Bluetooth")
  sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
  sock.settimeout(timeout)
  sock.connect((address, channel))
  sock.settimeout(None)
  return sock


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

  def __init__(self, ctx: Context, *, mfi_loader=MfiIdentity.load, connect=iap2_socket, hotspot_source=hotspot,
               server_factory=AirPlayServer, local_address=None, guidance_factory=None):
    self.ctx, self.mfi_loader, self.connect, self.hotspot_source = ctx, mfi_loader, connect, hotspot_source
    self.server_factory = server_factory
    self.local_address = local_address or ctx.bluez.adapter_address
    adopt_legacy_state(STATE_DIR)
    self.identity = AirPlayIdentity(STATE_DIR / "airplay_identity.json")
    self.pairings = PairingStore(STATE_DIR / "pairings.json")
    self.state, self.message, self.phone = "starting", "", ""
    self.address = ""
    self.server = None
    self.server_key = None
    self.session = None
    self.link = None
    self.tunnel: TunnelLink | None = None
    self.control: tuple | None = None  # (mfi, identification, endpoint) the tunnel's iAP2 link identifies with again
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
    sock = self.connect(iphone["address"])
    link = Iap2Session(sock, log=lambda m: None).start()
    self.link = link
    bt_mac = self.local_address()
    ident = Identification(name=NAME, model="comma", manufacturer="StarPilot", serial="SP-" + self.identity.device_id.replace(":", ""),
                           bluetooth_mac=bt_mac, ssid=spot.ssid)
    endpoint = WirelessEndpoint(ssid=spot.ssid, passphrase=spot.passphrase, channel=spot.channel, addresses=[HOTSPOT_ADDRESS],
                                port=AIRPLAY_PORT, device_id=self.identity.device_id, public_key_hex=self.identity.public.hex(),
                                bssid=spot.bssid)
    self.control = (mfi, ident, endpoint)
    try:
      WirelessControl(link, mfi, ident, endpoint, log=lambda m: None).run(BOOTSTRAP_TIMEOUT)
      deadline = time.monotonic() + BOOTSTRAP_TIMEOUT
      while time.monotonic() < deadline and not self.ctx.stop.is_set() and not self._session_alive():
        self.ctx.stop.wait(0.25)
      if not self._session_alive():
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
    self._set("retrying", "CarPlay disconnected.")
    return 3.0

  def _session_alive(self) -> bool:
    session = self.session
    return session is not None and not session.closed.is_set()

  def _ensure_server(self, spot, audio: bool, mfi) -> None:
    key = (spot.ssid, audio, self.ctx.panel)
    if self.server is not None and self.server_key == key:
      return
    if self.server is not None:
      self.server.close()
    width, height = carplay_size(self.ctx.panel)
    cfg = ReceiverConfig(name=NAME, device_id=self.identity.device_id, bluetooth_mac=self.local_address(), width=width,
                         height=height, width_mm=carplay_width_mm(self.ctx.panel), fps=self.ctx.fps, disable_audio=not audio)
    self.ctx.log(f"carplay: asking for {width}x{height} at {cfg.fps} fps, {cfg.width_mm} mm wide")
    self.server = self.server_factory(HOTSPOT_ADDRESS, AIRPLAY_PORT, cfg, self.identity, self.pairings, mfi, self, self._log)
    self.server_key = key

  def _log(self, message: str) -> None:
    if "frames" not in message:
      self.ctx.log(f"carplay: {message}")

  # ---- AirPlay sink --------------------------------------------------------------------------------------
  def on_session_active(self, session) -> None:
    with self.lock:
      self.session = session
      if self.trace is None:
        self.trace = self.trace_factory(self.phone)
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
      self.pipe.config(avcc_to_annexb(data))

  def on_video_frame(self, data: bytes) -> None:
    pipe = self.pipe
    if pipe is not None:
      pipe.submit(data)

  def on_iap_tunnel_open(self, session) -> None:
    """The iPhone moved iAP2 into the Wi-Fi session; identify on it again so route guidance keeps coming."""
    control = self.control
    trace = self.trace
    if control is None:
      if trace is not None:
        trace.event("tunnel_skipped", reason="no bootstrap identity")
      return
    seen: set[str] = set()

    def log(message: str) -> None:
      if trace is not None:
        if message.startswith("iap2 rx 0x"):
          trace.rx(int(message[8:14], 16))
        elif not message.startswith("iap2 tx") or message.startswith("iap2 tx 0x5200"):
          trace.event("iap2", message=message)
      key = message.split(" bytes=", 1)[0][:16]  # each message kind once, so periodic updates stay out of the log
      if key not in seen:
        seen.add(key)
        self._log(message)

    if trace is not None:
      trace.event("tunnel_open")

    tunnel = TunnelLink(session.send_iap, log=log)
    with self.lock:
      old, self.tunnel = self.tunnel, tunnel
    if old is not None:
      old.close()

    def run() -> None:
      state = WirelessControl(tunnel.session, *control, log=log, on_frame=self._route_frame).run(TUNNEL_TIMEOUT)
      if trace is not None:
        trace.event("tunnel_closed", reason=tunnel.session.dead_reason or "", identified=state.get("identified"),
                    authenticated=state.get("authenticated"))
      tunnel.close()
    threading.Thread(target=run, name="carplay-iap-tunnel-control", daemon=True).start()

  def on_iap_tunnel_data(self, data: bytes) -> None:
    tunnel = self.tunnel
    if tunnel is not None:
      tunnel.feed(data)

  def _route_frame(self, frame) -> None:
    trace = self.trace
    if trace is not None:
      trace.raw(frame.message_id, frame.payload)
    if frame.message_id == NOW_PLAYING_UPDATE:
      self.track.update(**parse_update(frame.payload))
      return
    if frame.message_id not in (ROUTE_GUIDANCE_UPDATE, ROUTE_GUIDANCE_MANEUVER_UPDATE, LANE_GUIDANCE):
      return
    with self.lock:
      if self.guidance is None:
        self.guidance = self.guidance_factory()
        self.guidance.trace = self.trace
      guidance = self.guidance
    guidance.handle_frame(frame.message_id, frame.payload)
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
    session, index = self.session, MEDIA_KEYS.get(action)
    if session is not None and index is not None:
      session.send_media_key(index)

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
