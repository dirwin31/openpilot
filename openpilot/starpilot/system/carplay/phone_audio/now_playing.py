"""Decoding of now-playing updates."""

from typing import Any, TypedDict, cast

RECORD_HEAD = 4
TRACK = 0
PLAYBACK = 1
TRACK_TEXT = {1: "title", 6: "album", 12: "artist"}
TRACK_DURATION = 4
PLAYBACK_STATUS = 0
PLAYBACK_ELAPSED = 1
STATUS_NAMES = {0: "", 1: "playing", 2: "paused", 3: "playing", 4: "playing"}


class NowPlaying(TypedDict, total=False):
  """What changed. Keys are absent for anything the update did not mention."""

  title: str
  album: str
  artist: str
  durationMs: int | None
  status: str
  elapsedMs: int


def parse_now_playing(payload: bytes) -> NowPlaying:
  """The changes in an update, or no changes if any part of it is malformed."""
  changes: NowPlaying = {}
  try:
    for group, contents in _records(payload):
      if group == TRACK:
        changes.update(_track(contents))
      elif group == PLAYBACK:
        changes.update(_playback(contents))
  except ValueError:  # includes UnicodeDecodeError
    return {}
  return changes


def _records(data: bytes) -> list[tuple[int, bytes]]:
  records = []
  position = 0
  while position < len(data):
    size = int.from_bytes(data[position:position + 2], "big")
    end = position + size
    if size < RECORD_HEAD or end > len(data):
      raise ValueError("bad record length")
    records.append((int.from_bytes(data[position + 2:position + 4], "big"), data[position + RECORD_HEAD:end]))
    position = end
  return records


def _track(data: bytes) -> NowPlaying:
  changes: dict[str, Any] = {}
  for field, value in _records(data):
    if field in TRACK_TEXT:
      changes[TRACK_TEXT[field]] = _text(value)
    elif field == TRACK_DURATION:
      changes["durationMs"] = _number(value) or None
  return cast(NowPlaying, changes)


def _playback(data: bytes) -> NowPlaying:
  changes: NowPlaying = {}
  for field, value in _records(data):
    if field == PLAYBACK_STATUS:
      status = _number(value)
      if status in STATUS_NAMES:
        changes["status"] = STATUS_NAMES[status]
    elif field == PLAYBACK_ELAPSED:
      changes["elapsedMs"] = _number(value)
  return changes


def _text(value: bytes) -> str:
  text, terminator, rest = value.partition(b"\0")
  if not terminator or rest:
    raise ValueError("text is not NUL-terminated")
  return text.decode("utf-8")


def _number(value: bytes) -> int:
  if not 1 <= len(value) <= 8:
    raise ValueError("bad number width")
  return int.from_bytes(value, "big")
