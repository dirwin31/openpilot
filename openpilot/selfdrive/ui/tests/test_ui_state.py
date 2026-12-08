"""The car view's read-only settings keep values until their files change."""

from openpilot.selfdrive.ui.ui_state import ProjectionParams
from openpilot.starpilot.ui.param_changes import EVERYTHING


class Source:
  def __init__(self):
    self.values, self.reads = {"IsMetric": True, "Speed": 3}, 0

  def get_bool(self, key, block=False):
    self.reads += 1
    return self.values[key]

  def get(self, key, block=False, return_default=False):
    self.reads += 1
    return self.values[key]

  def get_param_path(self, key=""):
    return "/nonexistent/" + key


class Changes:
  def __init__(self):
    self.pending: set | None = set()

  def changed(self):
    pending, self.pending = self.pending, set()
    return pending

  def close(self):
    pass


def params_with_changes():
  source, changes = Source(), Changes()
  params = ProjectionParams(source)
  params._changes = changes
  return params, source, changes


def test_values_are_read_once_until_their_key_changes():
  params, source, changes = params_with_changes()
  assert params.get_bool("IsMetric") and params.get_bool("IsMetric") and params.get("Speed") == 3
  assert source.reads == 2
  source.values["IsMetric"] = False
  assert params.get_bool("IsMetric")
  changes.pending = {"IsMetric"}
  assert not params.get_bool("IsMetric") and params.get("Speed") == 3
  assert source.reads == 3


def test_lost_events_turn_the_cache_off():
  params, source, changes = params_with_changes()
  params.get("Speed")
  changes.pending = EVERYTHING
  source.values["Speed"] = 4
  assert params.get("Speed") == 4 and params.get("Speed") == 4
  assert source.reads == 3 and params._changes is None


def test_blocking_reads_and_unwatched_directories_go_to_the_source():
  params, source, _ = params_with_changes()
  params.get("Speed", block=True)
  params.get("Speed", True)
  assert source.reads == 2
  assert ProjectionParams(Source())._changes is None
