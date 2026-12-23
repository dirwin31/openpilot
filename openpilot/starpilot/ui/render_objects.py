"""Opt-in, display-only DSP detections for the native and projected bird's-eye views."""
import json

FIELD = "renderObjects"
KEY = "RenderObjects"
LABEL = "Detected objects in 3D view (experimental)"
DESCRIPTION = ("Display only. Uses the DSP to show vehicles, people, cyclists, lights, stop signs and hydrants. " +
               "Positions and light colors are estimates. Pauses under load. Applies on the next drive.")


def enabled(document) -> bool:
  """The saved choice: on only for a document that says so."""
  return isinstance(document, dict) and document.get(FIELD) is True


def saved(params) -> bool:
  """A light read for process gating: the raw document, without its full validation."""
  from openpilot.starpilot.saved_source import read_saved
  try:
    raw, readable = read_saved(params, "OnroadCustomizations", 16384)
    return bool(readable and raw) and enabled(json.loads(raw))
  except (AttributeError, OSError, TypeError, ValueError, UnicodeError, RecursionError):
    return False
