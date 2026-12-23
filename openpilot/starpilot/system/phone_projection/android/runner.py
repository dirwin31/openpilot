"""Wireless Android Auto for projectiond: the comma is the head unit, a paired Android phone projects into it."""
from __future__ import annotations

import socket
import threading
import time

from openpilot.starpilot.system.phone_projection.android.session import (
  KEY_NEXT, KEY_PAUSE, KEY_PLAY, KEY_PLAY_PAUSE, KEY_PREVIOUS, HeadUnitConfig, HeadUnitSession, POINTER_DOWN, POINTER_UP,
  TOUCH_CANCEL, TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP)
from openpilot.starpilot.system.phone_projection.android.wireless import WirelessSetup
from openpilot.starpilot.system.phone_projection.bluez import android_candidates
from openpilot.starpilot.system.phone_projection.guidance import HeadUnitGuidance
from openpilot.starpilot.system.phone_projection.guidance_log import GuidanceLog
from openpilot.starpilot.system.phone_projection.ipc import Touch
from openpilot.starpilot.system.phone_projection.microphone import MicrophoneFeed
from openpilot.starpilot.system.phone_projection.layout import android_crop, android_density, android_margins, android_mode
from openpilot.starpilot.system.phone_projection.runtime import HOTSPOT_ADDRESS, Context, NowPlayingState, TouchTracker, hotspot
from openpilot.starpilot.system.phone_projection.video import ANDROID_STREAM, VideoPipe
from openpilot.starpilot.system.starport.identity import IdentityError, load_identity

AAP_PORT = 5288
RETRY_SECONDS = 10.0
WAKE_SECONDS = 30.0
ACCEPT_SECONDS = 30.0
MEDIA_KEYS = {"play_pause": KEY_PLAY_PAUSE, "play": KEY_PLAY, "pause": KEY_PAUSE, "next": KEY_NEXT, "previous": KEY_PREVIOUS}


class AndroidAutoRunner:
  kind = "android"

  def __init__(self, ctx: Context, *, hotspot_source=hotspot, listen_address: str = HOTSPOT_ADDRESS, port: int = AAP_PORT,
               session_factory=HeadUnitSession, guidance_factory=None, microphone_factory=None, identity_loader=load_identity):
    self.ctx, self.hotspot_source, self.listen_address, self.port = ctx, hotspot_source, listen_address, port
    self.session_factory = session_factory
    self.identity_loader = identity_loader
    self.guidance_factory = guidance_factory or (lambda: HeadUnitGuidance(log=self.ctx.log))
    self.guidance: HeadUnitGuidance | None = None
    self.microphone_factory = microphone_factory or (lambda send: MicrophoneFeed(send, log=self.ctx.log))
    self.microphone: MicrophoneFeed | None = None
    self.trace: GuidanceLog | None = None
    self.trace_factory = lambda phone: GuidanceLog(phone, prefix="android", first_rx_event="nav_first_rx",
                                                   guidance_messages=("0x8004", "0x8005", "0x8006", "0x8007"))
    self.state, self.message, self.phone = "starting", "", ""
    self.address = ""
    self.session: HeadUnitSession | None = None
    self.pipe: VideoPipe | None = None
    self.setup: WirelessSetup | None = None
    self.listener: socket.socket | None = None
    self.touches = TouchTracker()
    self.track = NowPlayingState()
    self.lock = threading.Lock()
    self.connection_lock = threading.Lock()
    self.woken: dict[str, float] = {}
    self.registered = False
    self.thread = threading.Thread(target=self._run, name="projection-android", daemon=True)

  def start(self) -> AndroidAutoRunner:
    self.thread.start()
    return self

  @property
  def active(self) -> bool:
    return self.state == "active"

  def status(self) -> dict:
    return {"state": self.state, "message": self.message, "phone": self.phone}

  def _set(self, state: str, message: str = "") -> None:
    if (state, message) != (self.state, self.message):
      self.ctx.log(f"android: {state} {message}".rstrip())
    self.state, self.message = state, message

  # ---- connection loop -------------------------------------------------------------------------------------
  def _run(self) -> None:
    while not self.ctx.stop.is_set():
      try:
        wait = self._attempt()
      except Exception as error:  # one failed attempt never ends Android Auto
        self._set("retrying", f"{type(error).__name__}: {error}")
        wait = RETRY_SECONDS
      self.ctx.stop.wait(wait)
    self.close()

  def _attempt(self) -> float:
    held = self.ctx.held_back()
    session = self.session
    if session is not None and not session.closed.is_set():
      if self.address in held:
        session.close()
        self._set("waiting_car", f"{self.phone or 'The phone'} connects again once the car is on.")
        return RETRY_SECONDS
      return 1.0
    if self.ctx.showing not in ("", self.kind):
      return RETRY_SECONDS  # CarPlay has the screen; stop waking Android phones until it is done
    try:
      self.identity_loader()
    except IdentityError as error:
      self._set("unavailable", str(error))
      return RETRY_SECONDS
    if self.hotspot_source() is None:
      self._set("waiting_hotspot", "Turn on the Galaxy hotspot so the phone can connect.")
      return RETRY_SECONDS
    if not self.registered:
      self.ctx.bluez.register_android_auto(self._on_bluetooth)
      self.registered = True
    devices = self.ctx.bluez.devices()
    preferred = self.ctx.settings().android
    phones = android_candidates([d for d in devices if d["address"] not in held], preferred)
    if not phones:
      if android_candidates(devices, preferred):
        self._set("waiting_car", "Your phone connects once the car is on.")
      else:
        self._set("waiting_phone", "Pair your Android phone with the comma over Bluetooth.")
      return RETRY_SECONDS
    if self.state not in ("connecting",):
      self._set("waiting_projection", f"Waiting for Android Auto on {phones[0]['name']}…")
    for phone in phones:
      if not phone["connected"] and time.monotonic() - self.woken.get(phone["address"], 0) > WAKE_SECONDS:
        self.woken[phone["address"]] = time.monotonic()
        try:
          self.ctx.bluez.connect(phone["path"])
        except Exception as error:
          self.ctx.log(f"android: could not reach {phone['name']}: {error}")
    return 3.0

  def _on_bluetooth(self, address: str, sock: socket.socket) -> None:
    """The phone opened our Android Auto service: hand it the hotspot and wait for it on TCP."""
    if not self.connection_lock.acquire(blocking=False):
      sock.close()
      return
    try:
      self._connect(address, sock)
    except (OSError, ValueError, RuntimeError) as error:
      self._set("retrying", f"Android Auto connection failed ({type(error).__name__}).")
    finally:
      sock.close()
      self.connection_lock.release()

  def _connect(self, address: str, sock: socket.socket) -> None:
    spot = self.hotspot_source()
    settings = self.ctx.settings()
    busy = self.session is not None and not self.session.closed.is_set()
    if self.ctx.stop.is_set() or busy or spot is None or address in self.ctx.held_back() or not settings.accepts_android(address):
      return
    names = {d["address"]: d["name"] for d in self.ctx.bluez.devices()}
    self.phone, self.address = names.get(address) or "Android phone", address
    self._set("connecting", f"Connecting to {self.phone}…")
    listener = self._listen()
    setup = WirelessSetup(sock, HOTSPOT_ADDRESS, self.port, spot.ssid, spot.passphrase, spot.bssid_text, log=self.ctx.log)
    self.setup = setup
    tcp_ready = threading.Event()
    accepted: list[socket.socket] = []

    def accept():
      listener.settimeout(ACCEPT_SECONDS)
      try:
        conn, _ = listener.accept()
        accepted.append(conn)
        tcp_ready.set()
      except OSError:
        pass

    acceptor = threading.Thread(target=accept, daemon=True)
    acceptor.start()
    try:
      setup.run(tcp_ready)
    except Exception as error:
      self.ctx.log(f"android: setup channel: {error}")
    acceptor.join(ACCEPT_SECONDS)
    if not accepted:
      setup.close()
      self._set("retrying", f"{self.phone} did not connect over Wi-Fi.")
      return
    conn = accepted[0]
    if self.ctx.stop.is_set() or address in self.ctx.held_back() or not self.ctx.settings().accepts_android(address):
      conn.close()
      self._set("waiting_phone")
      return
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
      self.ctx.phone_joined(address, conn.getpeername()[0])
    except OSError:
      pass
    self._serve(conn, setup)

  def _listen(self) -> socket.socket:
    if self.listener is None:
      listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
      listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      listener.bind((self.listen_address, self.port))
      listener.listen(1)
      self.listener = listener
    return self.listener

  def _serve(self, conn: socket.socket, setup: WirelessSetup) -> None:
    margin_w, margin_h = android_margins(self.ctx.panel)
    index, (width, height) = android_mode(self.ctx.panel)
    cfg = HeadUnitConfig(resolution=index, width=width, height=height, margin_width=margin_w,
                         margin_height=margin_h, density=android_density(self.ctx.panel), audio=self.ctx.settings().audio == "music",
                         bluetooth_address=self.ctx.bluez.adapter_address())
    try:
      identity = self.identity_loader()
    except IdentityError as error:
      conn.close()
      setup.close()
      self._set("unavailable", str(error))
      return
    session = self.session_factory(conn, cfg, self, log=self.ctx.log, certificate=identity.cert, private_key=identity.key)
    try:
      trace = self.trace_factory(self.phone)
    except Exception as error:  # the drive log never costs the session
      self.ctx.log(f"android: no guidance log: {error}")
      trace = None
    with self.lock:
      self.session = session
      old, self.trace = self.trace, trace
    threading.Thread(target=setup.hold, args=(session.closed.is_set,), daemon=True).start()
    if old is not None:
      old.close("replaced")
    try:
      session.handshake()
    except Exception as error:
      self._set("retrying", f"Android Auto handshake failed: {error}")
      session.close()
      return
    session.run()

  # ---- head-unit sink ----------------------------------------------------------------------------------------
  def on_video_start(self, session) -> None:
    with self.lock:
      if self.pipe is None:
        width, height = android_mode(self.ctx.panel)[1]
        self.pipe = VideoPipe(self.ctx.publisher, ANDROID_STREAM, width, height, request_keyframe=self._keyframe, log=self.ctx.log,
                              shown=self.ctx.settings().show_screen)
    self.ctx.audio.request(self.ctx.settings().audio == "music")
    self._set("active", f"{self.phone or 'Android phone'} connected")

  def on_video_config(self, data: bytes) -> None:
    pipe = self.pipe
    if pipe is not None:
      pipe.config(data)

  def on_video_frame(self, data: bytes) -> None:
    pipe = self.pipe
    if pipe is not None:
      pipe.submit(data)

  def on_audio(self, name: str, rate: int, channels: int, pcm: bytes) -> None:
    self.ctx.audio.write(f"android-{name}", rate, channels, pcm)

  def on_audio_stopped(self, name: str) -> None:
    self.ctx.audio.stop(f"android-{name}")

  def on_navigation(self, session, kind: int, data: bytes) -> None:
    """Turn-by-turn from the phone, forwarded as phone guidance (navigationd still gates it on its setting)."""
    with self.lock:
      if self.session is not session:
        return
      if self.guidance is None:
        self.guidance = self.guidance_factory()
        self.guidance.trace = self.trace
      guidance = self.guidance
    guidance.handle(kind, data)

  def on_playback_status(self, session, status: str, seconds: int | None) -> None:
    if self.session is session:
      self.track.update(status=status, elapsedMs=seconds * 1000 if isinstance(seconds, int) else None)

  def on_playback_metadata(self, session, title: str, artist: str, album: str, seconds: int | None) -> None:
    if self.session is session and title:
      self.track.update(title=title, artist=artist, album=album, durationMs=seconds * 1000 if seconds else None)

  def now_playing(self) -> dict | None:
    """The phone's song for the now-playing card while it is the music source."""
    return self.track.raw("Android Auto")

  def media(self, action: str) -> None:
    session, code = self.session, MEDIA_KEYS.get(action)
    if session is not None and code is not None:
      session.send_key(code)

  def on_microphone(self, session, open_: bool) -> None:
    """The phone opened or closed its mic (voice, calls): feed it the comma's microphone while open."""
    with self.lock:
      if self.session is not session:
        return
      old, self.microphone = self.microphone, (self.microphone_factory(session.send_microphone).start() if open_ else None)
    if old is not None:
      old.stop()

  def on_session_note(self, session, event: str, /, **fields) -> None:
    """Session events worth having in the drive log: the phone's name, the navigation channel, navigation focus."""
    trace = self.trace
    if trace is not None and self.session is session:
      trace.event(event, **fields)

  def on_session_closed(self, session) -> None:
    with self.lock:
      if self.session is not session:
        return
      pipe, self.pipe, self.session = self.pipe, None, None
      guidance, self.guidance = self.guidance, None
      trace, self.trace = self.trace, None
      microphone, self.microphone = self.microphone, None
    self.track.clear()
    if microphone is not None:
      microphone.stop()
    if guidance is not None:
      guidance.close()
    if trace is not None:
      trace.close("Android Auto disconnected", **(guidance.summary() if guidance is not None else {}))
    if pipe is not None:
      threading.Thread(target=pipe.close, daemon=True).start()
    self.ctx.audio.stop_all()
    self.ctx.audio.request(False)
    self.touches.reset()
    setup, self.setup = self.setup, None
    if setup is not None:
      setup.close()
    if self.state in ("active", "connecting"):
      self._set("retrying", "Android Auto disconnected.")

  def _keyframe(self) -> None:
    session = self.session
    if session is not None:
      session.request_keyframe()

  # ---- input -------------------------------------------------------------------------------------------------
  def touch(self, touches: list[Touch]) -> None:
    session = self.session
    if session is None:
      return
    _, _, cw, ch = android_crop(self.ctx.panel)

    def px(x: float, y: float) -> tuple[int, int]:  # touchscreen pixels are the picture's, margins excluded
      return int(round(x * (cw - 1))), int(round(y * (ch - 1)))

    for touch in touches:
      if touch.kind == "cancel":
        contacts = [(*px(x, y), slot) for slot, (x, y) in self.touches.active().items()]
        self.touches.reset()
        if contacts:
          session.send_touch(TOUCH_CANCEL, contacts)
        continue
      before = dict(self.touches.active())
      result = self.touches.apply(touch)
      if result is None:
        continue
      slot, down = result
      after = self.touches.active()
      if touch.kind == "move":
        session.send_touch(TOUCH_MOVE, [(*px(x, y), s) for s, (x, y) in after.items()])
      elif down:
        contacts = [(*px(x, y), s) for s, (x, y) in after.items()]
        index = next(i for i, c in enumerate(contacts) if c[2] == slot)
        session.send_touch(TOUCH_DOWN if len(after) == 1 else POINTER_DOWN, contacts, index)
      else:
        contacts = [(*px(x, y), s) for s, (x, y) in before.items() if s != slot] + [(*px(touch.x, touch.y), slot)]
        session.send_touch(TOUCH_UP if not after else POINTER_UP, contacts, len(contacts) - 1)

  def show_picture(self, shown: bool) -> None:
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
    session = self.session
    if session is not None:
      session.close()
    if self.listener is not None:
      try:
        self.listener.close()
      except OSError:
        pass
      self.listener = None
    if self.registered:
      self.ctx.bluez.unregister_android_auto()
      self.registered = False
    pipe, self.pipe = self.pipe, None
    if pipe is not None:
      pipe.close()
