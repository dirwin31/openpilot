"""Phone audio into the comma's music output: the private Pulse server Spotify plays through.

Wherever music is set to play (a Bluetooth speaker or the car through StarPort), phone audio follows.
While a phone wants this, projectiond holds a request file so the music supervisor keeps the server up
even when Spotify itself is not running. Each audio type (media, alerts, navigation…) is its own Pulse
stream, so the server mixes them; navigation prompts use the guidance sink while the car's guidance channel is ready.
"""
from __future__ import annotations

import ctypes as C
import os
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path

REQUEST_PATH = Path("/tmp/starpilot-projection-audio")
RETRY_SECONDS = 3.0
ROUTE_CHECK_SECONDS = 1.0
GUIDANCE_FRESH_SECONDS = 5.0
QUEUE_PACKETS = 50  # about half a second; when the output stalls the oldest audio is dropped
STOP = object()
SAMPLE_S16LE = 3


class SampleSpec(C.Structure):
  _fields_ = [("format", C.c_int), ("rate", C.c_uint32), ("channels", C.c_uint8)]


class BufferAttr(C.Structure):
  _fields_ = [(name, C.c_uint32) for name in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


def music_socket() -> Path:
  from openpilot.starpilot.soloist import backend
  return backend.runtime_paths(backend.Layout.default())["socket"]


def is_guidance(name: str) -> bool:
  """Streams a phone speaks navigation on: Android Auto's speech channel, CarPlay's prompts, alerts and Siri."""
  source, _, kind = name.partition("-")
  if source == "android":
    return kind == "speech"
  if source == "carplay":
    return kind.removeprefix("alt-") not in ("media", "telephony")
  return False


def car_guidance_ready(path: Path | None = None) -> bool:
  if path is None:
    from openpilot.starpilot.soloist import backend
    path = backend.GUIDANCE_READY_PATH
  try:
    return time.time() - path.stat().st_mtime < GUIDANCE_FRESH_SECONDS  # noqa: TID251 (compared with a file time)
  except OSError:
    return False


def music_library_dir() -> Path:
  from openpilot.starpilot.soloist import backend
  return backend.SERVER_ROOT / "lib"


class PulseStream:
  def __init__(self, server: str, name: str, rate: int, channels: int, sink: str):
    self.lib = C.CDLL("libpulse-simple.so.0")
    self.lib.pa_simple_new.argtypes = [C.c_char_p, C.c_char_p, C.c_int, C.c_char_p, C.c_char_p,
                                       C.POINTER(SampleSpec), C.c_void_p, C.POINTER(BufferAttr), C.POINTER(C.c_int)]
    self.lib.pa_simple_new.restype = C.c_void_p
    self.lib.pa_simple_write.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_int)]
    self.lib.pa_simple_write.restype = C.c_int
    self.lib.pa_simple_free.argtypes = [C.c_void_p]
    frame = 2 * channels
    # Buffer Wi-Fi bursts on music only. Prompts and Siri need the shorter response time.
    target_ms = 250 if name == "carplay-media" else 100
    attr = BufferAttr(rate * frame // 2, rate * frame * target_ms // 1000, 0xFFFFFFFF, rate * frame // 50, 0xFFFFFFFF)
    error = C.c_int()
    self.stream = self.lib.pa_simple_new(f"unix:{server}".encode(), b"StarPilot phone projection", 1, sink.encode(),
                                         name.encode(), C.byref(SampleSpec(SAMPLE_S16LE, rate, channels)), None,
                                         C.byref(attr), C.byref(error))
    if not self.stream:
      raise OSError(f"music output refused the stream ({error.value})")
    self.format = (rate, channels)

  def write(self, pcm: bytes) -> None:
    error = C.c_int()
    if self.lib.pa_simple_write(self.stream, pcm, len(pcm), C.byref(error)) < 0:
      raise OSError(f"music output closed ({error.value})")

  def close(self) -> None:
    if self.stream:
      self.lib.pa_simple_free(self.stream)
      self.stream = None


class StreamWriter:
  """One audio type on its own thread, so a slow output never holds up packet receive or the other types."""

  def __init__(self, output: MusicOutput, name: str):
    self.output, self.name = output, name
    self.queue: queue.Queue = queue.Queue(QUEUE_PACKETS)
    self.stream = None
    self.sink = output.sink
    self.retry_at = 0.0
    self.guidance = is_guidance(name)
    self.guidance_retry_at = 0.0
    self.guidance_failed = False
    self.route_checked = 0.0
    self.gain = 1.0
    self.thread = threading.Thread(target=self._run, name=f"projection-audio-{name}", daemon=True)
    self.thread.start()

  def put(self, item) -> None:
    while True:
      try:
        self.queue.put_nowait(item)
        return
      except queue.Full:
        try:
          self.queue.get_nowait()
        except queue.Empty:
          pass

  def _run(self) -> None:
    while True:
      item = self.queue.get()
      if item is None or item is STOP:
        self._close()
        if item is None:
          return
        continue
      self._write(*item)

  def _close(self) -> None:
    if self.stream is not None:
      self.stream.close()
      self.stream = None

  def _wanted_sink(self) -> str:
    out = self.output
    if self.guidance and time.monotonic() >= self.guidance_retry_at and out.guidance_ready():
      return out.guidance_sink
    return out.sink

  def _open(self, server: str, rate: int, channels: int):
    out = self.output
    if self.sink != out.sink:
      try:
        stream = out.stream_factory(server, self.name, rate, channels, self.sink)
        out.log(f"projection audio: {self.name} playing through the car's guidance channel")
        self.guidance_failed = False
        return stream
      except OSError as error:  # no guidance sink on this server: prompts stay in the music mix for now
        if not self.guidance_failed:
          out.log(f"projection audio: {self.name} guidance output unavailable: {error}")
        self.guidance_failed = True
        self.guidance_retry_at = time.monotonic() + RETRY_SECONDS * 10
        self.sink = out.sink
    stream = out.stream_factory(server, self.name, rate, channels, self.sink)
    out.log(f"projection audio: {self.name} playing through the music output")
    return stream

  def _music(self, pcm: bytes, rate: int, channels: int, now: float) -> bytes:
    target = self.output.music_gain(now)
    if not pcm or len(pcm) % (2 * channels) or target == self.gain == 1.0:
      return pcm
    import numpy as np
    frames = np.frombuffer(pcm, dtype="<i2").reshape(-1, channels)
    # Smooth changes across packets, with a quicker attack than release.
    delta = target - self.gain
    seconds = 0.04 if delta < 0 else 0.20
    ramp = np.minimum(np.arange(1, len(frames) + 1) / (seconds * rate), abs(delta))
    gains = self.gain + np.sign(delta) * ramp
    self.gain = float(gains[-1])
    return (frames * gains[:, None]).astype("<i2").tobytes()

  def _write(self, rate: int, channels: int, pcm: bytes) -> None:
    out = self.output
    now = time.monotonic()
    if self.guidance and (self.stream is None or now - self.route_checked >= ROUTE_CHECK_SECONDS):
      self.route_checked = now
      wanted = self._wanted_sink()
      if wanted != self.sink:
        self._close()
        self.sink = wanted
    if self.stream is not None and self.stream.format != (rate, channels):
      self._close()
    if self.stream is None:
      if time.monotonic() < self.retry_at:
        return
      server = out.socket_path()
      if not server.exists():
        self.retry_at = time.monotonic() + RETRY_SECONDS
        return
      try:
        self.stream = self._open(str(server), rate, channels)
      except OSError as error:
        self.retry_at = time.monotonic() + RETRY_SECONDS
        out.log(f"projection audio: {self.name} unavailable: {error}")
        return
    try:
      if self.name in ("carplay-media", "android-media"):
        pcm = self._music(pcm, rate, channels, now)
      self.stream.write(pcm)
    except OSError as error:
      out.log(f"projection audio: {self.name} stopped: {error}")
      self._close()
      self.retry_at = time.monotonic() + RETRY_SECONDS


class MusicOutput:
  def __init__(self, log: Callable[[str], None] = print, socket_path: Callable[[], Path] = music_socket,
               stream_factory=PulseStream, request_path: Path = REQUEST_PATH, sink: str = "spotify",
               guidance_sink: str = "guidance", guidance_ready: Callable[[], bool] = car_guidance_ready):
    self.log, self.socket_path, self.stream_factory, self.request_path, self.sink = log, socket_path, stream_factory, request_path, sink
    self.guidance_sink, self.guidance_ready = guidance_sink, guidance_ready
    self.writers: dict[str, StreamWriter] = {}
    self.lock = threading.Lock()
    self.wanted = False
    self.duck_until = self.prompt_until = self.refresh_at = 0.0
    self.level = 25

  def duck_audio(self, active: bool) -> None:
    # Recover if the phone disconnects or loses the matching unduck command.
    self.duck_until = time.monotonic() + 30.0 if active else 0.0

  def music_gain(self, now: float) -> float:
    if now >= max(self.duck_until, self.prompt_until):
      return 1.0
    if now >= self.refresh_at:
      from openpilot.starpilot.soloist import preferences
      self.level = preferences.load().guidance_level
      self.refresh_at = now + 1.0
    return self.level / 100.0

  def request(self, wanted: bool) -> None:
    """Ask the music supervisor to keep its audio server running for the phone."""
    if wanted == self.wanted:
      return
    self.wanted = wanted
    try:
      if wanted:
        self.request_path.write_text(str(os.getpid()))
      else:
        self.request_path.unlink(missing_ok=True)
    except OSError:
      pass
    if not wanted:
      self.stop_all()

  def write(self, name: str, rate: int, channels: int, pcm: bytes) -> bool:
    if not self.wanted:
      return False
    if is_guidance(name) and pcm and len(pcm) % 2 == 0:
      # Android speech and short CarPlay notifications may have no duck command.
      import numpy as np
      samples = np.frombuffer(pcm, dtype="<i2")
      if samples.max() > 16 or samples.min() < -16:
        self.prompt_until = time.monotonic() + 0.25
    with self.lock:
      writer = self.writers.get(name)
      if writer is None:
        writer = self.writers[name] = StreamWriter(self, name)
    writer.put((rate, channels, pcm))
    return True

  def stop(self, name: str) -> None:
    with self.lock:
      writer = self.writers.get(name)
    if writer is not None:
      writer.put(STOP)

  def stop_all(self) -> None:
    self.duck_until = self.prompt_until = 0.0
    with self.lock:
      writers = list(self.writers.values())
    for writer in writers:
      writer.put(STOP)

  def close(self) -> None:
    self.request(False)
    with self.lock:
      writers, self.writers = list(self.writers.values()), {}
    for writer in writers:
      writer.put(None)
    for writer in writers:
      writer.thread.join(timeout=1.0)
