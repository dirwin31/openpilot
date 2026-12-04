"""Read the saved projection layout at connect, then again only after Galaxy saves it.

Never read on the drawing thread: a background thread stats the file once a second,
loads it only when it changed, and the renderer just takes the finished layout.
"""
import json
import os
import threading

from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.system.starport.projection_layout import (
  DOCUMENT_KEY, MAX_BYTES, ProjectionLayoutSource, decode_layout_for_viewport, decode_split_layout, default_layout_for_viewport,
  default_split_layout, local_layout,
)


def comma_display_seed():
  """Display choices for a car screen with no saved layout yet: the comma screen's own."""
  from openpilot.common.params import Params
  from openpilot.starpilot.system.starport.projection_layout import comma_display
  from openpilot.starpilot.ui.appearance_preferences import onroad_appearance
  return comma_display(onroad_appearance(Params()))


def split_display_seed():
  """Display choices for a first car split layout: the full car layout's, else the comma screen's."""
  from openpilot.starpilot.system.starport.projection_layout import DISPLAY_DEFAULTS
  raw, readable = read_saved(ProjectionLayoutSource(), DOCUMENT_KEY, MAX_BYTES)
  try:
    saved = json.loads(raw) if readable and raw is not None else None
  except ValueError:
    saved = None
  if type(saved) is not dict:
    return comma_display_seed()
  return {key: saved[key] for key in DISPLAY_DEFAULTS if key in saved}


def _defaults(viewport, split=None, display=None):
  return default_layout_for_viewport(viewport, display) if split is None else default_split_layout(viewport, split, display)


def _decoded(raw, viewport, split=None, legacy_birds_eye=False):
  try:
    return (decode_layout_for_viewport(raw, viewport, legacy_birds_eye) if split is None else
            decode_split_layout(raw, viewport, split, legacy_birds_eye))
  except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError, KeyError):
    return _defaults(viewport, split)


def _unsaved_layout(viewport, display_seed, legacy_birds_eye=False, split=None):
  try:
    display = display_seed() if display_seed is not None else None
  except Exception:
    display = None  # an unreadable comma preference must never block the car screen
  document = _defaults(viewport, split, display)
  if legacy_birds_eye:
    document["widgets"]["road_camera"]["display"] = "birds_eye"
  return document


def _for_view(document, split):
  return document if split is None else local_layout(document, split)


def load_projection_layout(viewport, source=None, display_seed=None, legacy_birds_eye=False, split=None):
  """The layout for the renderer; with split (a CarSplit) viewport is the whole car canvas and the result is in the comma part's coordinates."""
  raw, readable = read_saved(source or ProjectionLayoutSource(), DOCUMENT_KEY, MAX_BYTES)
  if not readable:
    return _for_view(_defaults(viewport, split), split)
  if raw is None:
    return _for_view(_unsaved_layout(viewport, display_seed, legacy_birds_eye, split), split)
  return _for_view(_decoded(raw, viewport, split, legacy_birds_eye), split)


CHECK_SECONDS = 1.0


class ProjectionLayoutWatcher:
  """Loads the layout and, on its own thread, picks up each layout Galaxy saves."""

  def __init__(self, viewport, source=None, display_seed=None, legacy_birds_eye=False, split=None):
    self.legacy_birds_eye, self.split = legacy_birds_eye, split
    self.viewport = viewport
    self.source = source or ProjectionLayoutSource()
    self.display_seed = display_seed
    self._stamp = None
    self._lock = threading.Lock()
    self._pending = None
    self._stop = threading.Event()
    self._thread = None

  def start(self):
    self._thread = threading.Thread(target=self._run, name='aa-layout-watch', daemon=True)
    self._thread.start()

  def close(self):
    self._stop.set()
    if self._thread is not None:
      self._thread.join(timeout=2)

  def _run(self):
    while not self._stop.wait(CHECK_SECONDS):
      try:
        layout = self.poll()
      except Exception:
        continue  # a bad read must never stop live layout updates
      if layout is not None:
        with self._lock:
          self._pending = layout

  def take(self):
    """For the drawing thread: the newest saved layout not yet applied, or None. No file access."""
    with self._lock:
      layout, self._pending = self._pending, None
    return layout

  def _current_stamp(self):
    try:
      info = os.stat(self.source.get_param_path(DOCUMENT_KEY), follow_symlinks=False)
    except FileNotFoundError:
      return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

  def load(self):
    self._stamp = self._current_stamp()
    return load_projection_layout(self.viewport, self.source, self.display_seed, self.legacy_birds_eye, self.split)

  def poll(self):
    """Background thread only: the new layout after a save, or None. An unreadable file is retried."""
    try:
      stamp = self._current_stamp()
    except OSError:
      return None
    if stamp == self._stamp:
      return None
    raw, readable = read_saved(self.source, DOCUMENT_KEY, MAX_BYTES)
    if not readable:
      return None
    self._stamp = stamp
    if raw is None:
      return _for_view(_unsaved_layout(self.viewport, self.display_seed, self.legacy_birds_eye, self.split), self.split)
    return _for_view(_decoded(raw, self.viewport, self.split, self.legacy_birds_eye), self.split)
