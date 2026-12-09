"""The comma's own screen at a lower frame rate while StarPort's drive view reaches the car screen.

While the car screen shows the drive, the comma's screen is the second display: it slows to about STREAMING_FPS,
which frees display CPU on the cores the car view and the driving models share. It is back at full rate for a while
after any touch, whenever an alert is up, while a phone picture shares it, offroad, and within a second or so of the
stream stopping (projection_stream_lease). On mici the display's vblank paces frames (the frame rate target is 0), so
the screen is slowed by waiting before a frame is built, not by raylib's frame rate target.
"""
import math
import time

STREAMING_FPS = 20     # tizi's own rate; never under 10, where controller presses (250 ms) could be missed
TOUCH_HOLD_S = 5.0     # full rate this long after the last touch
VBLANK_S = 1 / 60      # a built frame still waits up to one refresh for the display
RATE_SETTLE_S = 1.0    # raylib's measured fps trails a speed-up by about this long; the monitor expects the slow rate till then


class StreamPacing:
  def __init__(self, active=None, phone=lambda: False, rate=lambda fps: None, clock=time.monotonic, sleep=time.sleep):
    if active is None:
      from openpilot.starpilot.system.starport.projection_stream_lease import StreamLeaseReader
      active = StreamLeaseReader()
    self.active, self.phone, self.rate, self.clock, self.sleep = active, phone, rate, clock, sleep
    self.slowed = False
    self.sped_up_at: float | None = None  # when slow frames ended, until the frame rate monitor is told
    self.started_at: float | None = None
    self.touched_at = -math.inf

  def slow(self, *, onroad: bool, alert: bool, touched: bool) -> bool:
    now = self.clock()
    if touched:
      self.touched_at = now
    return onroad and not alert and now - self.touched_at >= TOUCH_HOLD_S and not self.phone() and self.active()

  def wait(self, *, onroad: bool, alert: bool, touched: bool) -> None:
    """Called before each frame is built: waits out the rest of a slow frame, else returns at once."""
    slow = self.slow(onroad=onroad, alert=alert, touched=touched)
    if slow and not self.slowed:
      if self.sped_up_at is None:  # else the monitor still expects the slow rate
        self.rate(STREAMING_FPS)  # what the UI's frame rate monitor should expect
      self.sped_up_at = None
    elif self.slowed and not slow:
      self.sped_up_at = self.clock()
    elif not slow and self.sped_up_at is not None and self.clock() - self.sped_up_at >= RATE_SETTLE_S:
      self.rate(None)
      self.sped_up_at = None
    self.slowed = slow
    if slow and self.started_at is not None:
      remaining = self.started_at + 1 / STREAMING_FPS - VBLANK_S - self.clock()
      if remaining > 0:
        self.sleep(min(remaining, 1 / STREAMING_FPS))
    self.started_at = self.clock()
