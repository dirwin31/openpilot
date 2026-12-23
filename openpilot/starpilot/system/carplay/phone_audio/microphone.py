"""Sending microphone audio to the phone."""

import socket
import threading
from collections.abc import Callable

from .codecs import CodecError, CodecLibraries, OpusEncoder
from .packets import PacketSealer, RtpPacket

CAPTURE_RATE = 16000
FRAMES_PER_SECOND = 50
FRAME_BYTES = CAPTURE_RATE // FRAMES_PER_SECOND * 2
PAYLOAD_TYPE = 100

type StopCapture = Callable[[], None]


class MicrophoneSender:
  """Turns blocks of captured PCM into packets. write() may be called from any thread."""

  def __init__(self, libraries: CodecLibraries, sealer: PacketSealer, sock: socket.socket, destination: tuple,
               rtp_clock: int, log: Callable[[str], None]):
    """Takes ownership of sock, unless it raises."""
    self._encoder = OpusEncoder(libraries, CAPTURE_RATE)
    self._sealer = sealer
    self._sock = sock
    self._destination = destination
    self._ticks_per_frame = rtp_clock // FRAMES_PER_SECOND
    self._log = log
    self._lock = threading.Lock()
    self._closed = False
    self._stop_capture: StopCapture | None = None
    self._pending = bytearray()
    self._sequence = 0
    self._timestamp = 0
    self._failed = False

  def capture_started(self, stop_capture: StopCapture) -> None:
    with self._lock:
      if not self._closed:
        self._stop_capture = stop_capture
        return
    stop_capture()  # closed while the application was still opening its microphone

  def write(self, pcm: bytes) -> None:
    first_failure = None
    with self._lock:
      if self._closed:
        return
      self._pending += pcm
      whole = len(self._pending) - len(self._pending) % FRAME_BYTES
      frames = bytes(self._pending[:whole])
      del self._pending[:whole]
      for start in range(0, whole, FRAME_BYTES):
        try:
          self._send(frames[start:start + FRAME_BYTES])
        except (CodecError, OSError) as error:
          if not self._failed:
            self._failed = True
            first_failure = type(error).__name__
        self._timestamp = (self._timestamp + self._ticks_per_frame) % 2**32
    if first_failure:
      self._log(f"microphone: dropping audio that could not be sent ({first_failure})")

  def _send(self, frame: bytes) -> None:
    packet = RtpPacket(PAYLOAD_TYPE, self._sequence, self._timestamp, 0, self._encoder.encode(frame))
    # A packet that fails to send keeps its number, so the phone sees an ordinary loss.
    self._sequence = (self._sequence + 1) % 2**16
    self._sock.sendto(self._sealer.seal(packet), self._destination)

  def mute(self) -> None:
    """Nothing is sent once this returns. Does not call the application, and waits at most for one write()."""
    with self._lock:
      if not self._closed:
        self._closed = True
        self._encoder.close()
        self._sock.close()

  def close(self) -> None:
    """Mutes, then has the application stop capturing."""
    self.mute()
    with self._lock:
      stop_capture, self._stop_capture = self._stop_capture, None
    # Outside the lock: stopping capture may wait for a capture thread that is inside write().
    if stop_capture:
      stop_capture()
