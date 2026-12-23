"""The set of streams a phone has open, and the rules about calls."""

import socket
import threading
from collections import deque
from collections.abc import Callable, Mapping
from typing import Protocol

from .codecs import CodecError, CodecLibraries
from .microphone import MicrophoneSender, StopCapture
from .packets import FROM_PHONE, TO_PHONE, PacketOpener, PacketSealer, stream_key, unsigned_id
from .setup import Codec, StreamInfo, StreamRefused, StreamRequest, log_name, parse_purpose, parse_request
from .stream import AudioStream

MAX_STREAMS = 32  # audioType is free text, so the phone could otherwise open streams without limit


class AudioApplication(Protocol):
  """What the host provides. No session lock is held during these calls, so they may call the session."""

  def play(self, stream: StreamInfo, pcm: bytes) -> None:
    """Audio to play, on that stream's own thread. Blocking here delays only that stream."""

  def stream_stopped(self, stream: StreamInfo) -> None:
    """No more audio will come from this stream."""

  def call_changed(self, active: bool) -> None:
    """A phone call started or ended."""

  def open_microphone(self, stream: StreamInfo, write: Callable[[bytes], None]) -> StopCapture:
    """Start capturing 16 kHz mono PCM into write() and return a function that stops it; must return promptly, may raise."""


class AudioSession:
  """All audio for one connection to a phone, callable from any thread; use exactly one per shared secret."""

  def __init__(self, shared_secret: bytes, phone_address: str, application: AudioApplication,
               log: Callable[[str], None], libraries: CodecLibraries | None = None, bind_address: str = ""):
    """phone_address is a numeric IP address, with a scope such as fe80::1%en0 if it needs one."""
    if not isinstance(shared_secret, bytes) or not shared_secret:
      raise ValueError("shared_secret must be non-empty bytes")
    if not phone_address:
      raise ValueError("phone_address is required")
    try:
      found = socket.getaddrinfo(phone_address, 9, type=socket.SOCK_DGRAM, flags=socket.AI_NUMERICHOST)[0]
    except (OSError, UnicodeError):
      raise ValueError("phone_address must be a numeric IP address") from None
    self._family: int = found[0]
    self._phone_address: tuple = found[4]
    self._shared_secret = shared_secret
    self._application = application
    self._host_log = log
    self._libraries = libraries or CodecLibraries()
    self._bind_address = bind_address
    # Guards the fields below. Never held while calling the application or waiting for a thread.
    self._lock = threading.Lock()
    self._streams: dict[tuple[int, str], AudioStream] = {}
    self._ending: list[AudioStream] = []  # retired, but perhaps still inside an application call
    self._sealers: dict[int, PacketSealer] = {}
    self._call_active = False
    self._closed = False
    self._notices: deque[Callable[[], None]] = deque()
    self._notifying = False

  def setup(self, request: Mapping) -> dict[str, int]:
    """Opens the stream the phone asked for and returns the reply. Raises StreamRefused."""
    if parse_purpose(request)[1] == "telephony":
      self.set_call_active(True)
      raise StreamRefused("calls stay on the phone")
    wanted = parse_request(request)
    self._check_open()
    stream = self._open_stream(wanted)
    key = (wanted.type, wanted.audio_type)
    try:
      with self._lock:
        self._check_open()  # again, because a call may have started while the stream was being opened
        if key not in self._streams and len(self._streams) >= MAX_STREAMS:
          raise StreamRefused("too many streams")
        self._retire(lambda old: old == key)
        self._streams[key] = stream
    except StreamRefused:
      stream.request_stop()
      raise
    self._finish()
    try:
      started = stream.start()
    except RuntimeError:  # out of threads
      started = False
    if not started:
      self._stop_where(lambda old: self._streams[old] is stream)
      raise StreamRefused("the stream was stopped during setup")
    if wanted.microphone_port is not None and wanted.format is not None:
      self._open_microphone(stream, wanted, wanted.format.rtp_clock)
    return {
      "type": wanted.type,
      "dataPort": stream.data_port,
      "controlPort": stream.control_port,
      "streamConnectionID": unsigned_id(wanted.connection_id),
    }

  def teardown(self, stream_type: int | None = None) -> None:
    """Stops the streams of one type, or every stream."""
    self._stop_where(lambda key: stream_type is None or key[0] == stream_type)

  def set_call_active(self, active: bool) -> None:
    """The host reports the phone's call state here. A telephony setup also starts a call."""
    active = bool(active)
    with self._lock:
      if self._closed or active == self._call_active:
        return
      self._call_active = active
      self._retire(lambda key: active)
      self._notices.append(lambda: self._application.call_changed(active))
    self._finish()

  def close(self) -> None:
    """Stops everything and refuses any further setup."""
    with self._lock:
      self._closed = True
    self.teardown()

  def _check_open(self) -> None:
    if self._closed:
      raise StreamRefused("the session is closed")
    if self._call_active:
      raise StreamRefused("a call is active")

  def _open_stream(self, wanted: StreamRequest) -> AudioStream:
    decoder, rate, channels = None, None, None
    if wanted.format is None:
      self._log(f"{log_name(wanted)}: unsupported format, discarding audio")
    else:
      try:
        decoder = self._libraries.open_decoder(wanted.format)
        rate, channels = wanted.format.output_rate, wanted.format.channels
      except CodecError as error:
        if wanted.format.codec is Codec.AAC:
          raise StreamRefused("AAC cannot be decoded") from error
        self._log(f"{log_name(wanted)}: no decoder, discarding audio")
    info = StreamInfo(wanted.type, wanted.audio_type, rate, channels)
    opener = PacketOpener(stream_key(self._shared_secret, wanted.connection_id, FROM_PHONE))
    try:
      return AudioStream(info, opener, decoder, self._family, self._bind_address, self._application.play, self._log)
    except OSError:
      if decoder:
        decoder.close()
      raise StreamRefused("no sockets available") from None

  def _open_microphone(self, stream: AudioStream, wanted: StreamRequest, rtp_clock: int) -> None:
    destination = (self._phone_address[0], wanted.microphone_port, *self._phone_address[2:])
    try:
      sock = stream.microphone_socket()
      try:
        microphone = MicrophoneSender(self._libraries, self._sealer(wanted.connection_id), sock, destination,
                                      rtp_clock, self._log)
      except BaseException:
        sock.close()
        raise
      try:
        if not stream.attach_microphone(microphone):
          raise OSError("stream has stopped")
        microphone.capture_started(self._application.open_microphone(stream.info, microphone.write))
      except BaseException:
        microphone.close()
        raise
    except Exception as error:
      self._log(f"{log_name(wanted)}: no microphone ({type(error).__name__})")

  def _sealer(self, connection_id: int) -> PacketSealer:
    """One sealer per key for the whole session: a stream that reuses an ID reuses the key, and a restarted counter would repeat nonces."""
    connection_id = unsigned_id(connection_id)
    with self._lock:
      if connection_id not in self._sealers:
        self._sealers[connection_id] = PacketSealer(stream_key(self._shared_secret, connection_id, TO_PHONE))
      return self._sealers[connection_id]

  def _stop_where(self, matches: Callable[[tuple[int, str]], bool]) -> None:
    with self._lock:
      self._retire(matches)
    self._finish()

  def _retire(self, matches: Callable[[tuple[int, str]], bool]) -> None:
    """With the lock held, silences and forgets streams and queues word of it. Follow with _finish()."""
    for key in [key for key in self._streams if matches(key)]:
      stream = self._streams.pop(key)
      stream.request_stop()
      self._ending.append(stream)
      self._notices.append(lambda stream=stream: self._announce_stopped(stream))

  def _announce_stopped(self, stream: AudioStream) -> None:
    stream.wait_stopped()
    self._application.stream_stopped(stream.info)

  def _finish(self) -> None:
    """Waits for every ending stream, including any that another thread is stopping at the same time."""
    with self._lock:
      ending = list(self._ending)
    finished = [stream for stream in ending if stream.wait_stopped()]
    with self._lock:
      # The rest are still in an audio callback, which is where we were called from. The next caller waits.
      self._ending = [stream for stream in self._ending if stream not in finished]
    self._deliver_notices()

  def _deliver_notices(self) -> None:
    """Makes queued calls to the application one at a time and in order; if another thread is delivering, it delivers ours too."""
    while True:
      with self._lock:
        if self._notifying or not self._notices:
          return
        self._notifying = True
        notice = self._notices.popleft()
      try:
        notice()
      except Exception as error:
        self._log(f"the application failed to handle a notice ({type(error).__name__})")
      finally:
        with self._lock:
          self._notifying = False

  def _log(self, message: str) -> None:
    try:
      self._host_log(message)
    except Exception:
      pass  # a broken log must not take the audio down with it
