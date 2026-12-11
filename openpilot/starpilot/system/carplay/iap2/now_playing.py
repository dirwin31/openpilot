"""The iPhone's NowPlayingUpdate (0x5001): the song and play state, as the attributes StartNowPlayingUpdates asks for.

Updates are partial: each one carries only what changed, so the caller merges them.
"""
from __future__ import annotations

from openpilot.starpilot.system.carplay.iap2.wire import Iap2ProtocolError, parse_params, read_string, read_uint

NOW_PLAYING_UPDATE = 0x5001
ITEM, PLAYBACK = 0, 1
TITLE, DURATION_MS, ALBUM, ARTIST = 1, 4, 6, 12
STATUS, ELAPSED_MS = 0, 1
STATUSES = {0: "", 1: "playing", 2: "paused", 3: "playing", 4: "playing"}  # stopped, playing, paused, seeking either way


def parse_update(payload: bytes) -> dict:
  """title, artist, album, durationMs, status and elapsedMs, for whichever of them this update carries."""
  found: dict = {}
  try:
    for group, body in parse_params(payload):
      for pid, value in parse_params(body):
        if group == ITEM and pid in (TITLE, ALBUM, ARTIST):
          found[{TITLE: "title", ALBUM: "album", ARTIST: "artist"}[pid]] = read_string(value)
        elif group == ITEM and pid == DURATION_MS and value:
          found["durationMs"] = read_uint(value) or None
        elif group == PLAYBACK and pid == STATUS and value:
          found["status"] = STATUSES.get(read_uint(value), "")
        elif group == PLAYBACK and pid == ELAPSED_MS and value:
          found["elapsedMs"] = read_uint(value)
  except Iap2ProtocolError:
    return {}
  return found
