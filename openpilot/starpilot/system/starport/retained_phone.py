"""Refresh phone and cabin video while the road camera and model draw together."""
from __future__ import annotations

import threading
import time

from openpilot.starpilot.system.starport.frame_source import FORMAT_NV12

WRITEBACK_LEAD_NS = 7_000_000
MAX_HOLD_NS = 100_000_000
MAX_SCENE_AGE_NS = 180_000_000
RETRY_NS = 1_000_000_000  # a failed refresh rests this long, doubling with each failure in a row
MAX_RETRY_NS = 30_000_000_000


def phone_client(stream):
  from msgq.visionipc import VisionIpcClient
  from openpilot.starpilot.system.phone_projection.ipc import VIPC_NAME
  return VisionIpcClient(VIPC_NAME, stream, conflate=True)


def geometry(frame):
  return frame.width, frame.height, frame.stride, frame.uv_offset


class RetainedPhone:
  def __init__(self, readback, producer, request):
    self.readback, self.producer, self.request = readback, producer, request
    self.condition = threading.Condition(readback.lock)
    self.interval = request.interval_us * 1000
    self.due = self.expires = self.last_phone = self.last_full = 0
    self.last_extra = 0
    self.period = 50_000_000
    self.hold_until = 0
    self.snapshot = self.stream = self.layout = None
    self.cabin = self.cabin_index = self.cabin_shape = None
    self.cabin_id = -1
    self.cabin_updates = 0
    self.stop = threading.Event()
    self.extra = self.unique = self.missed = 0
    self.failures = 0  # refreshes that failed in a row
    self.resume_at = 0  # monotonic_ns before which a failed refresh worker stays idle
    self.thread = threading.Thread(target=self._run, name="phone-plane", daemon=True)

  @property
  def compositor(self):
    """The readback's compositor, None until its display engine opens."""
    return self.readback.compositor

  def start(self):
    self.thread.start()

  def presentation_time(self, captured, submitted):
    return submitted if self.last_extra >= captured or (self.last_phone and submitted - captured <= MAX_HOLD_NS) else captured

  def fresh(self, captured):
    return captured > self.last_extra or time.monotonic_ns() - captured <= MAX_HOLD_NS

  def close(self):
    with self.condition:
      self.stop.set()
      self.condition.notify()
    if self.thread.is_alive():
      self.thread.join(timeout=1.0)

  def pause(self):
    self.snapshot = None

  def _suspend(self, reason) -> None:
    """Rest after a failed refresh, then try again, so a display engine that recovers gets its phone refresh back. The
    full frames carry the phone meanwhile."""
    self.pause()
    self.failures += 1
    delay = min(MAX_RETRY_NS, RETRY_NS * 2 ** (self.failures - 1))
    self.resume_at = time.monotonic_ns() + delay
    print(f"Phone plane refresh paused for {delay / 1e9:.0f} s: {reason}", flush=True)

  def phone_layer(self, camera):
    with self.condition:
      if (self.stop.is_set() or not camera or not camera.picture or camera.frame is None or self.compositor is None or
          self.compositor.video_count != 1):
        self.pause()
        return None
      shape = geometry(camera.frame)
      if self.stream != camera.stream_type or shape != self.layout:
        self.pause()
      self.layout = shape
      return camera

  def latch(self, camera):
    self.pause()
    if camera is None or self.readback.broken or not camera.client.is_connected():
      return None
    frame = camera.client.recv(timeout_ms=0)
    if frame is not None:
      camera.frame = frame
      camera._texture_needs_update = True
      if geometry(frame) != self.layout or frame.fd < 0:
        return None
      try:
        self.compositor.replace_phone(frame)
      except (OSError, RuntimeError, ValueError):
        self.missed += 1
        return None
    return camera.client.timestamp_eof

  def latch_cabin(self, stream, drawn):
    self.cabin_index = None
    if self.cabin is None:
      return
    index = self.compositor.cabin_index if self.compositor is not None else None
    if index is None or drawn is None or self.readback.broken or self.stop.is_set():
      self.cabin.set_active(False)
      return
    frame_id, shape = drawn
    frame = stream.poll(time.monotonic())
    if frame is None or geometry(frame) != shape or frame.fd < 0:
      return
    if frame.frame_id != frame_id:
      try:
        self.compositor.replace_video(self.compositor.layers, index, frame)
      except (OSError, RuntimeError, ValueError):
        self.missed += 1
        return
    self.cabin_index, self.cabin_shape, self.cabin_id = index, shape, frame.frame_id

  def retain(self, camera, timestamp, captured, submitted, *, rendered=False):
    elapsed = submitted - self.last_full
    if 0 < elapsed < MAX_SCENE_AGE_NS:
      self.period = (self.period * 3 + elapsed) // 4
    self.last_full = submitted
    self.due = max(self.due, submitted) + self.interval
    if (not timestamp and self.cabin_index is None) or self.readback.broken or self.readback.misses or self.stop.is_set():
      return
    if submitted < self.resume_at:
      return
    self.unique += bool(timestamp and timestamp != self.last_phone)
    self.last_phone = timestamp or 0
    self.stream = camera.stream_type if timestamp else None
    self.snapshot = self.compositor.retain()
    # A slow bird's-eye draw can consume the entire camera hold budget before submission.
    self.hold_until = min(captured + MAX_SCENE_AGE_NS, submitted + MAX_HOLD_NS) if rendered else captured + MAX_HOLD_NS
    self.expires = min(self.hold_until, submitted + self.period - self.interval // 2)
    self.condition.notify()

  def stats(self):
    counts = {"phone_only_frames": self.extra, "unique_phone_frames": self.unique, "phone_refresh_misses": self.missed}
    if self.cabin is not None:
      counts["driver_refresh_frames"] = self.cabin_updates
      self.cabin_updates = 0
    self.extra = self.unique = self.missed = 0
    return counts

  def _refresh(self, client, now, *, present_at=None):
    updates = {}
    if self.stream is not None:
      frame = client.recv(timeout_ms=0)
      if frame is not None and client.timestamp_eof > self.last_phone:
        if frame.fd < 0 or geometry(frame) != self.layout:
          self.pause()
          return
        updates[0] = frame
    if self.cabin_index is not None and self.cabin is not None:
      self.cabin.set_active(True)
      cabin = self.cabin.poll(time.monotonic())
      self.cabin.release_retired()
      if cabin is not None and cabin.frame_id > self.cabin_id:
        if cabin.fd < 0 or geometry(cabin) != self.cabin_shape:
          self.pause()
          return
        updates[self.cabin_index] = cabin
    if not updates:
      return
    if self.producer.pending_request() != self.request:
      self.pause()
      return
    if time.monotonic_ns() + WRITEBACK_LEAD_NS // 2 >= self.hold_until:
      self.pause()
      self.missed += 1
      return
    snapshot = self.snapshot
    pixels = (self.compositor.refresh_phone(snapshot, updates[0]) if self.cabin_index is None else
              self.compositor.refresh_videos(snapshot, updates))
    if pixels is None:
      self.missed += 1
      self._suspend("the display engine did not finish a refresh")
      return
    self.failures = 0
    if present_at is not None:
      while (delay := present_at - time.monotonic_ns()) > 0:
        self.condition.wait(delay / 1e9)
        if self.snapshot is not snapshot or self.stop.is_set():
          return
      now = max(now, present_at)
    if time.monotonic_ns() >= self.hold_until or self.producer.pending_request() != self.request:
      self.pause()
      self.missed += 1
      return
    if self.producer.publish(self.request, pixels, now, FORMAT_NV12, advance=False):
      self.readback._last = pixels
      self.last_extra = now
      if self.cabin_index in updates:
        self.cabin_updates += 1
        self.cabin_id = updates[self.cabin_index].frame_id
      else:
        self.extra += 1
      if self.stream is not None and 0 in updates:
        self.unique += 1
        self.last_phone = client.timestamp_eof
      self.due = max(self.due, now) + self.interval
    else:
      self.missed += 1

  def target(self):
    return max(self.last_full + self.interval * 3 // 4, self.due - self.interval // 4)

  def _run(self):
    client = stream = None
    with self.condition:
      while not self.stop.is_set():
        try:
          now = time.monotonic_ns()
          target = self.target()
          start = target - min(WRITEBACK_LEAD_NS, self.interval // 4)
          if self.snapshot is None or now >= self.expires or target >= self.expires:
            self.condition.wait()
          elif now < start:
            self.condition.wait((start - now) / 1e9)
          elif self.stream is not None and (client is None or stream != self.stream or not client.is_connected()):
            stream = self.stream
            client = phone_client(stream)
            if not client.connect(False):
              self.pause()
          else:
            self._refresh(client, now, present_at=target)
            if self.snapshot is not None and self.target() == target:
              self.condition.wait(0.002)
        except (OSError, RuntimeError, ValueError) as error:
          client = stream = None  # connect again after the rest
          self._suspend(error)
