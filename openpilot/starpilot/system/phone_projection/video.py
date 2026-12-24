"""Phone video: hardware decode on a worker thread, newest picture published on VisionIPC for the UIs."""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable

from openpilot.starpilot.system.phone_projection.decoder import DecoderError, FrameLayout, HardwareDecoder, split_nals
from openpilot.starpilot.system.phone_projection.ipc import VIPC_NAME
from openpilot.starpilot.system.phone_projection.pace import FramePace

# VisionIPC stream slots: the UIs read the one the status file names.
CARPLAY_STREAM = 0
ANDROID_STREAM = 2
QUEUE_LIMIT = 15  # a fraction of a second; a backlog is dropped so touches never lag behind the picture
RECOVER_SECONDS = 1.0
KEYFRAME_RETRY_SECONDS = 1.0
KEYFRAME_GIVE_UP_SECONDS = 3.0  # a phone that never sends one still gets its picture back
OUTPUT_WAIT_MS = 10  # after a picture goes in, how long to wait for it to come out
IDLE_WAIT = 0.5
OUTPUT_POLL = 0.02
OUTPUT_POLL_SECONDS = 0.25  # pictures still owed this long after the last push never come; stop polling for them
PACE_SECONDS = 30.0


def is_keyframe(access_unit: bytes, hevc: bool = False) -> bool:
  for nal in split_nals(access_unit):
    kind = (nal[0] >> 1) & 0x3F if hevc else nal[0] & 0x1F
    if (16 <= kind <= 21) if hevc else kind == 5:
      return True
  return False


class VideoPublisher:
  def __init__(self, layouts: dict[int, FrameLayout], server_factory=None):
    if server_factory is None:
      from msgq.visionipc import VisionIpcServer
      server_factory = VisionIpcServer
    self.layouts = layouts
    self.server = server_factory(VIPC_NAME)
    for stream, layout in layouts.items():
      self.server.create_buffers_with_sizes(stream, 4, layout.width, layout.height, layout.size, layout.stride, layout.uv_offset)
    self.server.start_listener()
    self.lock = threading.Lock()
    self.frame_ids = dict.fromkeys(layouts, 0)

  def send(self, stream: int, layout: FrameLayout, frame) -> bool:
    expected = self.layouts[stream]
    if (layout.stride, layout.uv_offset, layout.size) != (expected.stride, expected.uv_offset, expected.size):
      return False
    now = time.monotonic_ns()
    with self.lock:
      self.frame_ids[stream] += 1
      self.server.send(stream, memoryview(frame)[:expected.size], self.frame_ids[stream], now, now)
    return True

  def replay(self, stream: int, reader) -> None:
    with self.lock:
      if reader.is_connected() or reader.connect(False):
        frame = reader.recv(timeout_ms=0)
        if frame is not None and frame.frame_id == self.frame_ids[stream]:
          self.server.send(stream, frame.data, frame.frame_id, reader.timestamp_sof, reader.timestamp_eof)


class VideoPipe:
  """Access units in (Annex-B), pictures out. One pipe per phone session."""

  def __init__(self, publisher: VideoPublisher, stream: int, width: int, height: int, *, hevc: bool = False,
               decoder_factory: Callable[..., HardwareDecoder] = HardwareDecoder, request_keyframe: Callable[[], None] | None = None,
               log: Callable[[str], None] = print, shown: bool = True):
    self.shown = shown
    self.publisher, self.stream, self.width, self.height, self.hevc = publisher, stream, width, height, hevc
    self.decoder_factory, self.request_keyframe, self.log = decoder_factory, request_keyframe, log
    self.queue: queue.Queue[bytes | None] = queue.Queue()
    self.pending_config = b""
    self.last_config = b""
    self.awaiting_keyframe = False
    self.keyframe_asked = self.keyframe_wait_since = 0.0
    self.closed = threading.Event()
    self.frames = self.published = self.mismatched = self.pushed = 0
    self.last_frame = self.last_push = 0.0
    self.error = ""
    self.picture_size: tuple[int, int] | None = None
    self.arrived, self.decoded = FramePace(), FramePace()
    self.pace_since = 0.0
    self.thread = threading.Thread(target=self._run, name="projection-video", daemon=True)
    self.thread.start()

  def config(self, annexb: bytes) -> None:
    """Parameter sets ride with the next picture, the way the decoder expects them."""
    self.pending_config = self.last_config = annexb

  def show(self, shown: bool) -> None:
    """Hidden, pictures are dropped before the decoder; shown again, it starts from a new keyframe."""
    if shown == self.shown:
      return
    if not shown:
      self.shown = False
      return
    self.awaiting_keyframe = False  # a wait from before it was hidden would give up at once
    try:
      self._wait_for_keyframe("shown again")
    finally:
      self.arrived.reset()
      self.decoded.reset()
      self.pace_since = 0.0
      self.shown = True

  def submit(self, access_unit: bytes) -> None:
    if not self.shown:
      return
    self._pace(time.monotonic())
    if self.pending_config:
      access_unit, self.pending_config = self.pending_config + access_unit, b""
    if self.queue.qsize() >= QUEUE_LIMIT:
      self._wait_for_keyframe("decoder fell behind")
    if self.awaiting_keyframe:
      now = time.monotonic()
      if not is_keyframe(access_unit, self.hevc):
        if now - self.keyframe_wait_since < KEYFRAME_GIVE_UP_SECONDS:
          if now - self.keyframe_asked > KEYFRAME_RETRY_SECONDS:
            self._ask_keyframe()
          return
        self.log("projection video: no keyframe arrived, resuming anyway")
      self.awaiting_keyframe = False
      if self.last_config and not access_unit.startswith(self.last_config):
        access_unit = self.last_config + access_unit
    self.queue.put(access_unit)

  def _pace(self, now: float) -> None:
    """Every PACE_SECONDS, log how evenly pictures came from the phone and left the decoder."""
    self.arrived.tick(now)
    if not self.pace_since:
      self.pace_since = now
    elif now - self.pace_since >= PACE_SECONDS:
      counts = (f"{name} {count} pictures, {stalls} stalls, longest {longest} ms"
                for name, (count, stalls, longest) in (("arrived", self.arrived.take()), ("decoded", self.decoded.take())))
      self.log(f"projection video pace: {now:.1f}, {now - self.pace_since:.0f} s: {'; '.join(counts)}")
      self.pace_since = now

  def _wait_for_keyframe(self, reason: str) -> None:
    """Drop everything queued; pictures that refer to dropped ones would show as corrupt."""
    try:
      while True:
        if self.queue.get_nowait() is None:
          self.queue.put(None)
          break
    except queue.Empty:
      pass
    if not self.awaiting_keyframe:
      self.log(f"projection video: {reason}, waiting for a keyframe")
      self.keyframe_wait_since = time.monotonic()
    self.awaiting_keyframe = True
    self._ask_keyframe()

  def _ask_keyframe(self) -> None:
    self.keyframe_asked = time.monotonic()
    if self.request_keyframe:
      self.request_keyframe()

  def close(self) -> None:
    self.closed.set()
    self.queue.put(None)
    self.thread.join(timeout=2.0)

  def _run(self) -> None:
    while not self.closed.is_set():
      try:
        decoder = self.decoder_factory(self.width, self.height, hevc=self.hevc)
      except DecoderError as error:
        self._fail(f"decoder unavailable: {error}")
        self.closed.wait(RECOVER_SECONDS)
        continue
      try:
        self._decode(decoder)
      except DecoderError as error:
        self._fail(f"decode failed: {error}")
      finally:
        decoder.close()
      self.closed.wait(RECOVER_SECONDS)

  def _fail(self, message: str) -> None:
    if message != self.error:
      self.log(f"projection video: {message}")
    self.error = message
    self._wait_for_keyframe("restarting the decoder")

  def _decode(self, decoder) -> None:
    while not self.closed.is_set():
      # Some units (parameter sets, skipped pictures) never produce a frame, so the count alone can stay owed forever
      waiting = self.pushed > self.frames and time.monotonic() - self.last_push < OUTPUT_POLL_SECONDS
      try:
        unit = self.queue.get(timeout=OUTPUT_POLL if waiting else IDLE_WAIT)
      except queue.Empty:
        unit = b""
      if unit is None:
        return
      if unit:
        while not decoder.push(unit) and not self.closed.is_set():
          self._publish(decoder, decoder.pull(5))
        self.pushed += 1
        self.last_push = time.monotonic()
        # Feed queued input promptly while still draining ready pictures on every push.
        wait_ms = OUTPUT_WAIT_MS if self.queue.empty() else 0
        self._publish(decoder, decoder.pull(wait_ms))
      else:
        self._publish(decoder, decoder.pull(0))

  def _publish(self, decoder, result) -> None:
    if result is None:
      return
    try:
      self._send(result)
    finally:
      release = getattr(decoder, "release", None)
      if release is not None:
        release()

  def _send(self, result) -> None:
    layout, frame, _, count = result
    self.frames += count
    self.last_frame = time.monotonic()
    size = (layout.width, layout.height)
    if size != self.picture_size:
      self.picture_size = size
      self.log(f"projection video: phone sends {size[0]}x{size[1]} (asked for {self.width}x{self.height})")
    if self.publisher.send(self.stream, layout, frame):
      self.published += 1
      self.decoded.tick(self.last_frame)
      self.mismatched = 0
      self.error = ""
    else:
      self.mismatched += 1
      if self.mismatched == 1:
        self.log(f"projection video: picture layout {layout} does not match the published buffers")
      self.error = f"The phone sent {size[0]}x{size[1]} instead of {self.width}x{self.height}."
