"""What the comma's own screen does while StarPort streams: normal, black with alerts only, or off."""
import time

from openpilot.common.swaglog import cloudlog

FIELD = "blackWhileStreaming"
SCREEN_OFF_FIELD = "screenOffWhileStreaming"
KEY = "BlackWhileStreaming"
LABEL = "Comma screen while StarPort streams"
NORMAL, BLACK, SCREEN_OFF = "Normal", "Black screen", "Screen off"
CHOICES = (NORMAL, BLACK, SCREEN_OFF)
DESCRIPTION = ("While StarPort shows the drive on the car screen, the comma's screen can stay normal, go black and keep " +
               "only its alerts, or turn off. A tap wakes a screen that is off, and critical alerts always show. The " +
               "normal screen returns within a few seconds of the car screen stopping.")
CHECK_EVERY_S = 1.0


def enabled(document) -> bool:
  """Black with alerts only: on only for a document that says so."""
  return isinstance(document, dict) and document.get(FIELD) is True


def screen_off(document) -> bool:
  return isinstance(document, dict) and document.get(SCREEN_OFF_FIELD) is True


def mode(document) -> str:
  return BLACK if enabled(document) else SCREEN_OFF if screen_off(document) else NORMAL


def set_mode(document: dict, value: str) -> None:
  document.pop(FIELD, None)
  document.pop(SCREEN_OFF_FIELD, None)
  if value == BLACK:
    document[FIELD] = True
  elif value == SCREEN_OFF:
    document[SCREEN_OFF_FIELD] = True


class ScreenOffReader:
  """Callable for the comma's display: True while Screen off is chosen and StarPort's drive view reaches the car."""

  def __init__(self, params, lease=None, clock=time.monotonic):
    if lease is None:
      from openpilot.starpilot.system.starport.projection_stream_lease import StreamLeaseReader
      lease = StreamLeaseReader()
    self.params, self.lease, self._clock = params, lease, clock
    self._checked: float | None = None
    self._chosen = False

  def __call__(self) -> bool:
    now = self._clock()
    if self._checked is None or not 0 <= now - self._checked < CHECK_EVERY_S:
      self._checked = now
      from openpilot.starpilot.ui.onroad_customization import PARAM_KEY
      try:
        self._chosen = screen_off(self.params.get(PARAM_KEY))
      except (OSError, ValueError, TypeError):
        cloudlog.exception("streaming screen choice read failed")
        self._chosen = False
    return self._chosen and self.lease()
