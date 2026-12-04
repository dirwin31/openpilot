"""Phone navigation prompts on the head unit's guidance channel, sharing audio focus with MediaAudio."""
from __future__ import annotations

import array
import os
import struct
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openpilot.starpilot.system.starport.media_audio import (
  AUDIO_FOCUS_NOTIFICATION, AUDIO_FOCUS_REQUEST, AV_MEDIA_ACK, AV_MEDIA_WITH_TIMESTAMP, AV_SETUP_REQUEST, AV_SETUP_RESPONSE,
  AV_START_INDICATION, AV_STOP_INDICATION, CODEC_PCM, FOCUS_RELEASE, MAX_WINDOW, MSG_CHANNEL_OPEN_REQUEST,
  MSG_CHANNEL_OPEN_RESPONSE, SETUP_STATUS_READY, STATE_GAIN, STATE_GAIN_TRANSIENT, STATE_LOSS,
  STATE_LOSS_TRANSIENT, PipeSource, audio_channel, has_sound, music_routed)
from openpilot.starpilot.system.starport.wire import field, one, signed

AUDIO_TYPE_GUIDANCE = 1
FOCUS_GAIN_TRANSIENT_MAY_DUCK = 3
STATE_GAIN_TRANSIENT_GUIDANCE_ONLY = 7
GUIDANCE_GAINED = (STATE_GAIN, STATE_GAIN_TRANSIENT, STATE_GAIN_TRANSIENT_GUIDANCE_ONLY)

PIPE_RATE, BITS, CHANNELS = 48000, 16, 1      # the music server's guidance sink
RATES = (48000, 16000)                         # what the car may take; 16 kHz is the pipe decimated by 3
FRAME_BYTES = 2
CHUNK_MS, MAX_CHUNK_MS = 20, 120
PREROLL = 0.5                                  # seconds kept while idle, so the first word is not cut off
BUFFER_PLAYING = 1.0
RELEASE_AFTER = 1.0                            # seconds of silence that end a prompt
STEP_TIMEOUT = 3.0
ACK_STALL = 3.0
RETRY_AFTER = 2.0
MARKER_EVERY = 2.0


def guidance_channel(channels: list[dict]) -> tuple[int, int, int] | None:
  """(channel id, configuration index, sample rate) of the head unit's 16-bit mono PCM guidance channel, 48 kHz first."""
  for rate in RATES:
    found = audio_channel(channels, AUDIO_TYPE_GUIDANCE, (CODEC_PCM,), (rate, BITS, CHANNELS))
    if found is not None:
      return found[0], found[1], rate
  return None


def decimate(pcm: bytes, factor: int) -> bytes:
  if factor == 1:
    return pcm
  samples = array.array('h', pcm[:len(pcm) - len(pcm) % (2 * factor)])
  return array.array('h', (sum(samples[i:i + factor]) // factor for i in range(0, len(samples), factor))).tobytes()


class GuidanceAudio:
  def __init__(self, session, channel: int, config_index: int, rate: int, source, log: Callable[..., None],
               clock: Callable[[], float] = time.monotonic, marker: Path | None = None):
    self.session, self.channel, self.config_index, self.rate = session, channel, config_index, rate
    self.source, self.log, self.clock, self.marker = source, log, clock, marker
    self.factor = PIPE_RATE // rate
    self.bytes_per_second = rate * FRAME_BYTES
    self.min_chunk = self.bytes_per_second * CHUNK_MS // 1000
    self.max_chunk = self.bytes_per_second * MAX_CHUNK_MS // 1000
    self.state = 'closed'  # closed, opening, setup, ready, focus_wait, playing, unavailable
    self.media: Any = None  # MediaAudio, which shares the phone's one audio focus
    self.requested = False  # this channel asked for focus and gives it back after the prompt
    self.deadline = self.retry_at = 0.0
    self.window, self.unacked, self.pending = 1, 0, []
    self.session_id = 0
    self.buffer = bytearray()
    self.frames_sent = self.base_us = 0
    self.last_sound = -1e9
    self.marked_at = -1e9
    self.marked = False
    self.stats: dict[str, Any] = {'prompts': 0, 'chunks_sent': 0, 'acked': 0, 'focus': None}

  @classmethod
  def create(cls, session, log, *, source=None, routed: Callable[[], bool] = music_routed, **kwargs):
    found = guidance_channel(session.channels)
    log('guidance_audio_offered', chosen=None if found is None else {'channel': found[0], 'config': found[1], 'rate': found[2]})
    if found is None:
      return None
    from openpilot.starpilot.soloist import backend
    if source is None:
      source = PipeSource(backend.guidance_pipe(), routed)
    kwargs.setdefault('marker', backend.GUIDANCE_READY_PATH)
    return cls(session, *found, source, log, **kwargs)

  def _event(self, name: str, **values) -> None:
    self.log(f'guidance_audio_{name}', channel=self.channel, **values)

  def _set(self, state: str, timeout: float | None = None) -> None:
    if state != self.state:
      self._event('state', state=state, previous=self.state)
    self.state = state
    self.deadline = self.clock() + timeout if timeout else 0.0
    if state == 'unavailable':
      self.source.close()
      self._unmark()

  def _media_holds_focus(self) -> bool:
    return self.media is not None and self.media.state in ('playing', 'focus_wait')

  # ------------------------------------------------------------------ loop
  def service(self) -> None:
    if self.state == 'unavailable':
      return
    now = self.clock()
    if not self.source.active(now):
      self.buffer.clear()
      self._unmark()
      if self.state in ('playing', 'focus_wait'):
        self._finish('not_routed')
      return
    if self.state in ('ready', 'focus_wait', 'playing') and now - self.marked_at >= MARKER_EVERY:
      self._mark(now)
    speaking = self.state in ('playing', 'focus_wait')  # keep the prompt's start while the car answers the focus request
    data = decimate(self.source.read(int(BUFFER_PLAYING * PIPE_RATE * FRAME_BYTES)), self.factor)
    if data:
      self._take(data, now, BUFFER_PLAYING if speaking else PREROLL)
    if self.deadline and now > self.deadline:
      self._timeout(now)
    sounding = now - self.last_sound < 0.25
    if self.state == 'closed' and now >= self.retry_at:
      self.session.send(self.channel, MSG_CHANNEL_OPEN_REQUEST, field(1, 0) + field(2, self.channel), control=True)
      self._set('opening', STEP_TIMEOUT)
    elif self.state == 'ready' and sounding and now >= self.retry_at:
      if self._media_holds_focus():
        self.requested = False
        self._start()  # the phone already holds focus for music; the car mixes or ducks the prompt itself
      else:
        self.requested = True
        self.session.send(0, AUDIO_FOCUS_REQUEST, field(1, FOCUS_GAIN_TRANSIENT_MAY_DUCK))
        self._set('focus_wait', STEP_TIMEOUT)
    elif self.state == 'playing':
      if now - self.last_sound > RELEASE_AFTER:
        self._finish('silence')
      else:
        self._send(now)

  def _take(self, data: bytes, now: float, seconds: float) -> None:
    if has_sound(data):
      self.last_sound = now
    self.buffer.extend(data)
    excess = len(self.buffer) - int(seconds * self.bytes_per_second)
    if excess > 0:
      excess += excess % FRAME_BYTES
      del self.buffer[:excess]

  def _start(self) -> None:
    self.session_id += 1
    self.unacked, self.pending, self.frames_sent = 0, [], 0
    self.base_us = time.monotonic_ns() // 1000
    self.session.send(self.channel, AV_START_INDICATION, field(1, self.session_id) + field(2, self.config_index))
    self.stats['prompts'] += 1
    self._set('playing')

  def _send(self, now: float) -> None:
    if self.pending and now - self.pending[0] > ACK_STALL:
      self._event('ack_stall', pending=self.unacked)
      self._finish('ack_stall')
      return
    sent = 0
    while self.unacked < self.window and len(self.buffer) >= self.min_chunk and sent < 2:
      size = min(len(self.buffer), self.max_chunk)
      size -= size % FRAME_BYTES
      chunk = bytes(self.buffer[:size])
      del self.buffer[:size]
      timestamp = self.base_us + self.frames_sent * 1_000_000 // self.rate
      self.session.send(self.channel, AV_MEDIA_WITH_TIMESTAMP, struct.pack('>Q', timestamp) + chunk)
      self.frames_sent += size // FRAME_BYTES
      self.unacked += 1
      self.pending.append(now)
      self.stats['chunks_sent'] += 1
      sent += 1

  def _finish(self, reason: str) -> None:
    """End a prompt: stop the channel and give focus back unless music is holding it."""
    if self.state == 'playing':
      self.session.send(self.channel, AV_STOP_INDICATION)
    if self.requested and self.state in ('playing', 'focus_wait') and not self._media_holds_focus():
      self.session.send(0, AUDIO_FOCUS_REQUEST, field(1, FOCUS_RELEASE))
    self.requested = False
    self.unacked, self.pending = 0, []
    self.buffer.clear()
    self._event('released', reason=reason)
    self._set('ready')

  def adopt_focus(self) -> None:
    """Music let go while a prompt plays: the prompt now owns the focus and gives it back when it ends."""
    self.requested = True

  def _timeout(self, now: float) -> None:
    state = self.state
    self.deadline = 0.0
    self._event('timeout', state=state)
    if state in ('opening', 'setup'):
      self._set('unavailable')
    elif state == 'focus_wait':
      self.retry_at = now + RETRY_AFTER
      self._finish('focus_timeout')

  # -------------------------------------------------------------- messages
  def handle(self, channel: int, kind: int, fields: dict) -> bool:
    if channel == 0 and kind == AUDIO_FOCUS_NOTIFICATION:
      self._focus(one(fields, 1))
      return False  # MediaAudio sees every focus change too
    if channel != self.channel:
      return False
    if kind == MSG_CHANNEL_OPEN_RESPONSE and self.state == 'opening':
      if signed(one(fields, 1)) != 0:
        self._event('open_rejected', status=signed(one(fields, 1)))
        self._set('unavailable')
      else:
        self.session.send(self.channel, AV_SETUP_REQUEST, field(1, CODEC_PCM))
        self._set('setup', STEP_TIMEOUT)
    elif kind == AV_SETUP_RESPONSE and self.state == 'setup':
      window, configs = int(one(fields, 2, 0) or 0), fields.get(3, [])
      if one(fields, 1) != SETUP_STATUS_READY or window < 1 or configs and self.config_index not in configs:
        self._event('setup_rejected', status=one(fields, 1), window=window)
        self._set('unavailable')
      else:
        self.window = min(window, MAX_WINDOW)
        self._event('setup', window=window, used_window=self.window, rate=self.rate)
        self._set('ready')
        self._mark(self.clock())
    elif kind == AV_MEDIA_ACK:
      count = int(one(fields, 2, 0) or 0)
      if one(fields, 1) == self.session_id and 0 < count <= self.unacked:
        self.unacked -= count
        del self.pending[:count]
        self.stats['acked'] += count
    return True

  def _focus(self, focus) -> None:
    self.stats['focus'] = focus
    if self.state == 'focus_wait':
      if focus in GUIDANCE_GAINED:
        self._start()
      elif focus in (STATE_LOSS, STATE_LOSS_TRANSIENT):
        self.retry_at = self.clock() + RETRY_AFTER
        self.requested = False
        self._finish('focus_denied')
    elif self.state == 'playing' and focus in (STATE_LOSS, STATE_LOSS_TRANSIENT):
      self.requested = False  # the car took the speakers (a call, its own prompt); nothing to give back
      self._finish('car_took_focus')

  # ---------------------------------------------------------------- marker
  def _mark(self, now: float) -> None:
    self.marked_at, self.marked = now, True
    if self.marker is None:
      return
    try:
      self.marker.write_text(str(os.getpid()))
    except OSError:
      pass

  def _unmark(self) -> None:
    if not self.marked:
      return
    self.marked, self.marked_at = False, -1e9
    if self.marker is not None:
      try:
        self.marker.unlink(missing_ok=True)
      except OSError:
        pass

  def status(self) -> dict:
    return {'state': self.state, 'rate': self.rate, 'window': self.window, 'pending': self.unacked, **self.stats}

  def close(self) -> None:
    if self.state == 'playing':
      try:
        self._finish('closed')
      except OSError:
        pass
    self.source.close()
    self._unmark()
