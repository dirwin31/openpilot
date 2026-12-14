"""The comma's microphone for a projected phone: micd's raw 16 kHz mono PCM, with silence while micd is not running."""
from __future__ import annotations

import threading
from collections.abc import Callable

SAMPLE_RATE = 16000
SILENCE_SECONDS = 0.10  # Allow jitter between 50 ms micd blocks before substituting silence.
SILENCE = bytes(int(SAMPLE_RATE * SILENCE_SECONDS) * 2)


def _micd_reader() -> Callable[[float], bytes | None]:
  """A reader that returns the next rawAudioData block, or None when none arrived in time."""
  from openpilot.cereal import messaging
  sock = messaging.sub_sock("rawAudioData", conflate=False, timeout=int(SILENCE_SECONDS * 1000))

  def read(_timeout: float) -> bytes | None:
    msg = messaging.recv_one(sock)
    if msg is None or msg.rawAudioData.sampleRate != SAMPLE_RATE:
      return None
    return bytes(msg.rawAudioData.data)

  return read


class MicrophoneFeed:
  """Sends the comma's microphone to the phone from the moment it opens its mic until it closes it."""

  def __init__(self, send: Callable[[bytes], object], *, reader_factory=_micd_reader, log: Callable[[str], None] = print):
    self.send, self.reader_factory, self.log = send, reader_factory, log
    self.stop_event = threading.Event()
    self.thread = threading.Thread(target=self._run, name="projection-microphone", daemon=True)

  def start(self) -> MicrophoneFeed:
    self.thread.start()
    return self

  def stop(self) -> None:
    self.stop_event.set()

  def _run(self) -> None:
    try:
      read = self.reader_factory()
    except Exception as error:  # no microphone never costs the session; the phone just hears silence
      self.log(f"microphone unavailable: {error}")
      read = None
    while not self.stop_event.is_set():
      pcm = read(SILENCE_SECONDS) if read is not None else None
      if pcm is None:
        if read is None:
          self.stop_event.wait(SILENCE_SECONDS)
        pcm = SILENCE
      if self.stop_event.is_set():
        break
      try:
        self.send(pcm)
      except OSError:
        break
