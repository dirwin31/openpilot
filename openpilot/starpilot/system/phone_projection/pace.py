"""How evenly the phone's pictures pass one point on their way to a screen, for the logs."""
from __future__ import annotations

import threading

STALL = 0.1  # s: a longer wait between pictures shows as a stutter ...
IDLE = 1.0  # s: ... up to this; past it the phone's screen was most likely still, and it sends nothing then


class FramePace:
  def __init__(self):
    self.lock = threading.Lock()
    self.reset()

  def reset(self) -> None:
    """Forget the last picture too, so the wait for the next one is not counted."""
    with self.lock:
      self.last = 0.0
      self._clear()

  def _clear(self) -> None:
    self.count = self.stalls = 0
    self.longest = 0.0

  def tick(self, now: float) -> None:
    with self.lock:
      gap = now - self.last if self.last else 0.0
      self.last = now
      self.count += 1
      if gap < IDLE:
        self.stalls += gap > STALL
        self.longest = max(self.longest, gap)

  def take(self) -> tuple[int, int, int]:
    """(pictures, stalls, longest wait in ms) since the last call, leaving out waits of IDLE or more."""
    with self.lock:
      counted = self.count, self.stalls, round(1000 * self.longest)
      self._clear()
    return counted
