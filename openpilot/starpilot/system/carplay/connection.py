"""Joins the CarPlay protocol packages to projectiond: what an iPhone does becomes calls on a sink, which is the runner."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path

from openpilot.starpilot.system.carplay import phone_pairing
from openpilot.starpilot.system.carplay.phone_audio import AudioSession, CodecError, CodecLibraries, StreamInfo, StreamRefused
from openpilot.starpilot.system.carplay.phone_audio.setup import ALTERNATE, AUDIO_TYPES, log_name
from openpilot.starpilot.system.carplay.phone_host.identity import AccessoryIdentity, ReceiverIdentity
from openpilot.starpilot.system.carplay.phone_iap2 import Accessory, HandoffConfig, WifiNetwork
from openpilot.starpilot.system.carplay.phone_iap2 import Receiver as Destination
from openpilot.starpilot.system.carplay.phone_receiver import (AudioContext, Codec, CodecConfig, Display, Host, MediaKey, Receiver,
                                                               ReceiverConfig, Session, SessionKeys, VerifyResult)
from openpilot.starpilot.system.carplay.phone_receiver.errors import Refused

AIRPLAY_PORT = 7000
MEDIA_KEYS = {"play": MediaKey.PLAY, "pause": MediaKey.PAUSE, "play_pause": MediaKey.PLAY_PAUSE, "next": MediaKey.NEXT,
              "previous": MediaKey.PREVIOUS}
LOGGERS = ("phone_receiver", "phone_iap2", __package__)  # the last one covers the packages that log under their module name


class _LogForwarder(logging.Handler):
  def __init__(self, write: Callable[[str], None]):
    super().__init__(logging.INFO)
    self.write = write

  def emit(self, record: logging.LogRecord) -> None:
    self.write(record.getMessage())


def forward_logs(write: Callable[[str], None]) -> None:
  """Send what the protocol packages log to projectiond's log; a later call replaces the earlier one."""
  for name in LOGGERS:
    logger = logging.getLogger(name)
    logger.handlers = [h for h in logger.handlers if not isinstance(h, _LogForwarder)] + [_LogForwarder(write)]
    logger.setLevel(logging.INFO)


def codec_libraries() -> CodecLibraries:
  """The comma's FFmpeg comes in a Python package, outside the system's library path."""
  package = find_spec("ffmpeg")
  for folder in (package.submodule_search_locations or ()) if package else ():
    bundled = Path(folder, "install", "lib", CodecLibraries.avcodec)
    if bundled.is_file():
      return CodecLibraries(avcodec=str(bundled))
  return CodecLibraries()


class _HandoffSigner:
  def __init__(self, accessory: AccessoryIdentity):
    self.accessory = accessory

  def certificate(self) -> bytes:
    return self.accessory.certificate

  def sign(self, digest: bytes) -> bytes:
    return self.accessory.sign(digest)


def handoff_config(name: str, identity: ReceiverIdentity, accessory: AccessoryIdentity, bluetooth_address: str, spot,
                   address: str) -> HandoffConfig:
  """What the iPhone is told over Bluetooth: who we are, which hotspot to join, and where the receiver listens."""
  return HandoffConfig(
    Accessory(name=name, model="comma", manufacturer="StarPilot", serial="SP-" + identity.receiver_id.replace(":", ""),
              firmware="0.1.0", hardware="1.0", bluetooth_address=bytes.fromhex(bluetooth_address.replace(":", ""))),
    WifiNetwork(name=spot.ssid, passphrase=spot.passphrase, channel=spot.channel, access_point=spot.bssid or None),
    Destination(address=address, port=AIRPLAY_PORT, identifier=identity.receiver_id, public_key=identity.public_key),
    _HandoffSigner(accessory),
  )


def receiver_config(name: str, identity: ReceiverIdentity, bluetooth_address: str, size: tuple[int, int], width_mm: int, fps: int,
                    address: str) -> ReceiverConfig:
  width, height = size
  display = Display(width, height, width_mm, max(1, round(width_mm * height / width)), max_fps=fps)
  return ReceiverConfig(name, identity.receiver_id, display, bluetooth_ids=(bluetooth_address,), host=address, port=AIRPLAY_PORT)


class CarPlaySession:
  """One iPhone connected over Wi-Fi."""

  def __init__(self, session: Session):
    self.session = session
    self.peer = str(session.phone_address[0])
    self.in_call = False
    self.closed = threading.Event()

  def send_touch(self, contacts: list[tuple[int, float, float, bool]]) -> bool:
    """contacts: every finger as (slot, x, y, down) in CarPlay pixels; one that is not listed is not touching."""
    down = {slot: (round(x), round(y)) for slot, x, y, touching in contacts if touching}
    return self.session.send_touch(down.get(0), down.get(1))

  def send_media_key(self, key: MediaKey) -> bool:
    return self.session.press_media_key(key)

  def send_iap(self, data: bytes) -> bool:
    return self.session.send_tunnel(data)

  def request_keyframe(self) -> bool:
    return self.session.request_key_frame()

  def close(self) -> None:
    """The sink hears on_session_closed before this returns, unless the session is stuck."""
    self.session.close()
    self.closed.set()


class _Pairing:
  """Pairing and accessory authentication for one connection."""

  def __init__(self, identity: phone_pairing.AccessoryIdentity, phones: phone_pairing.PairedPhones, accessory: AccessoryIdentity):
    self.setup = phone_pairing.PairSetup(identity, phones)
    self.verify = phone_pairing.PairVerify(identity, phones)
    self.accessory = accessory

  def pair_setup(self, body: bytes) -> bytes:
    return self.setup.handle(body).body

  def pair_verify(self, body: bytes) -> VerifyResult:
    reply = self.verify.handle(body)
    verified = reply.outcome
    if verified is None:
      return VerifyResult(reply.body)
    return VerifyResult(reply.body, SessionKeys(verified.shared_secret, verified.from_phone_key, verified.to_phone_key))

  def auth_setup(self, body: bytes) -> bytes:
    try:
      return phone_pairing.answer_challenge(body, self.accessory)
    except phone_pairing.ProtocolError:
      raise Refused(400) from None


def describe_stream(stream: dict) -> str:
  """What the phone asked for, in numbers and known words only: its own text and the stream's key material stay out of the log."""
  def number(name: str, form: str = "d") -> str:
    value = stream.get(name)
    return "none" if value is None else format(value, form) if type(value) is int else "invalid"
  purpose = stream.get("audioType")
  known = purpose if purpose in AUDIO_TYPES else "none" if purpose is None else "unlisted"
  listens = "yes" if "input" in stream and stream["input"] else "no"
  return f"type {number('type')}, {known}, format {number('audioFormat', '#x')}, input {listens}, microphone port {'dataPort' in stream}"


class _SessionAudio:
  """The audio streams of one session. A call silences them all until it ends."""

  def __init__(self, phone: CarPlaySession, context: AudioContext, sink, log: Callable[[str], None]):
    self.phone, self.sink, self.log = phone, sink, log
    self.heard: dict[StreamInfo, int] = {}  # blocks of sound played, by stream
    self.streams = AudioSession(context.shared_secret, phone.peer, self, log, codec_libraries(), bind_address=str(context.local[0]))

  # Called by Receiver

  def stop(self, stream_type: int) -> None:
    self.streams.teardown(stream_type)

  def set_call_active(self, active: bool) -> None:
    self.streams.set_call_active(active)

  def close(self) -> None:
    self.streams.close()

  def setup(self, stream: dict) -> dict | None:
    self.log(f"audio stream asked for: {describe_stream(stream)}")
    try:
      return self.streams.setup(stream)
    except StreamRefused as refusal:
      cause = f" ({refusal.__cause__})" if isinstance(refusal.__cause__, CodecError) else ""
      self.log(f"audio stream not opened: {refusal}{cause}")
      return None

  @staticmethod
  def name(stream: StreamInfo) -> str:
    """Main and alternate audio can both be "default", and only the alternate one is always a prompt."""
    return f"alt-{stream.audio_type}" if stream.type == ALTERNATE else stream.audio_type

  # Called by AudioSession

  def play(self, stream: StreamInfo, pcm: bytes) -> None:
    played = self.heard.get(stream, 0)
    if not played:
      self.log(f"audio stream {log_name(stream)}: first sound, {len(pcm)} bytes at {stream.sample_rate} Hz x{stream.channels}")
    self.heard[stream] = played + 1
    self.sink.on_audio(self.name(stream), stream.sample_rate, stream.channels, pcm)

  def stream_stopped(self, stream: StreamInfo) -> None:
    self.log(f"audio stream {log_name(stream)}: ended after {self.heard.pop(stream, 0)} blocks of sound")
    self.sink.on_audio_stopped(self.name(stream))

  def call_changed(self, active: bool) -> None:
    self.phone.in_call = active
    self.sink.on_call(self.phone, active)

  def open_microphone(self, stream: StreamInfo, write: Callable[[bytes], None]) -> Callable[[], None]:
    sent = 0

    def count(pcm: bytes) -> None:
      nonlocal sent
      sent += 1
      if sent == 1:
        self.log(f"microphone for {log_name(stream)}: first sound, {len(pcm)} bytes")
      write(pcm)

    microphone = self.sink.open_microphone(count)
    self.log(f"microphone for {log_name(stream)}: open")

    def stop() -> None:
      microphone.stop()
      self.log(f"microphone for {log_name(stream)}: closed after {sent} blocks of sound")
    return stop


class CarPlayReceiver(Host):
  """Listens until closed. The sink's methods run on the session's threads, so they must not block."""

  def __init__(self, config: ReceiverConfig, identity: ReceiverIdentity, phones: phone_pairing.PairedPhones, accessory: AccessoryIdentity,
               sink, log: Callable[[str], None], *, audio: bool):
    self.sink, self.log = sink, log
    self.phones: dict[Session, CarPlaySession] = {}
    ours = phone_pairing.AccessoryIdentity(identity.pairing_id, identity.private_key)
    self.receiver = Receiver(config, lambda: _Pairing(ours, phones, accessory), self, self._open_audio if audio else None)
    self.receiver.start()

  def close(self) -> None:
    self.receiver.close()

  def _phone(self, session: Session) -> CarPlaySession:
    if session not in self.phones:  # only ever reached from this session's own thread
      self.phones[session] = CarPlaySession(session)
    return self.phones[session]

  def _open_audio(self, session: Session, context: AudioContext) -> _SessionAudio:
    return _SessionAudio(self._phone(session), context, self.sink, self.log)

  # Called by Receiver

  def session_active(self, session: Session) -> None:
    self.sink.on_session_active(self._phone(session))

  def events_ready(self, session: Session) -> None:
    self.sink.on_event_ready(self._phone(session))

  def codec_config(self, session: Session, config: CodecConfig) -> None:
    self.sink.on_video_config("h264" if config.codec is Codec.H264 else "hevc", config.annex_b)

  def video_frame(self, session: Session, annex_b: bytes) -> None:
    self.sink.on_video_frame(annex_b)

  def tunnel_opened(self, session: Session) -> None:
    self.sink.on_iap_tunnel_open(self._phone(session))

  def tunnel_data(self, session: Session, data: bytes) -> None:
    self.sink.on_iap_tunnel_data(data)

  def command(self, session: Session, kind: str, params: dict) -> None:
    self.sink.on_command(kind, params)

  def session_closed(self, session: Session) -> None:
    phone = self._phone(session)
    del self.phones[session]
    phone.closed.set()
    self.sink.on_session_closed(phone)
