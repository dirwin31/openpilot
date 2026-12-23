import struct

from openpilot.starpilot.system.starport import guidance_audio as ga
from openpilot.starpilot.system.starport import media_audio as ma
from openpilot.starpilot.system.starport.wire import parse_fields

# A 2025 Honda Civic (Alpine head unit) as session.discover parses it: media on 4, guidance on 5 at 48 kHz mono.
CIVIC = [
  {'id': 4, 'media_type': 1, 'audio_type': 3, 'audio_configs': [{1: [48000], 2: [16], 3: [2]}]},
  {'id': 5, 'media_type': 1, 'audio_type': 1, 'audio_configs': [{1: [48000], 2: [16], 3: [1]}]},
  {'id': 18, 'media_type': 2, 'audio_type': 3, 'audio_configs': [{1: [48000], 2: [16], 3: [2]}]},
  {'id': 19, 'media_type': 2, 'audio_type': 1, 'audio_configs': [{1: [48000], 2: [16], 3: [1]}]},
]
TONE = struct.pack('<h', 3000) * 4800 + struct.pack('<h', -3000) * 4800   # 200 ms of 48 kHz mono sound
SILENCE = b'\x00' * len(TONE)


class Session:
  def __init__(self, channels=CIVIC):
    self.channels, self.sent = channels, []
  def send(self, channel, kind, body=b'', control=False):
    self.sent.append((channel, kind, body))
  def kinds(self):
    return [(channel, kind) for channel, kind, _ in self.sent]
  def focus_requests(self):
    return [parse_fields(body)[1][0] for channel, kind, body in self.sent if (channel, kind) == (0, ma.AUDIO_FOCUS_REQUEST)]


class Source:
  def __init__(self):
    self.routed, self.data, self.closed = True, bytearray(), False
  def active(self, now): return self.routed
  def read(self, limit):
    out = bytes(self.data[:limit])
    del self.data[:limit]
    return out
  def close(self): self.closed = True


class Media:
  state = 'ready'


def make(tmp_path, channels=CIVIC):
  session, source, now = Session(channels), Source(), [100.0]
  found = ga.guidance_channel(channels)
  stream = ga.GuidanceAudio(session, *found, source, lambda *a, **k: None, clock=lambda: now[0], marker=tmp_path / 'ready')
  return stream, session, source, now


def ready(stream, session):
  stream.service()
  assert session.kinds()[-1] == (stream.channel, ma.MSG_CHANNEL_OPEN_REQUEST)
  stream.handle(stream.channel, ma.MSG_CHANNEL_OPEN_RESPONSE, {1: [0]})
  stream.handle(stream.channel, ma.AV_SETUP_RESPONSE, {1: [2], 2: [4], 3: [0]})
  assert stream.state == 'ready'


def test_picks_the_pcm_guidance_channel_and_prefers_48_khz():
  assert ga.guidance_channel(CIVIC) == (5, 0, 48000)
  narrow = [{'id': 6, 'media_type': 1, 'audio_type': 1, 'audio_configs': [{1: [16000], 2: [16], 3: [1]}]}]
  assert ga.guidance_channel(narrow) == (6, 0, 16000)
  assert ga.guidance_channel([c for c in CIVIC if c['audio_type'] == 3]) is None


def test_create_returns_none_without_a_guidance_channel():
  assert ga.GuidanceAudio.create(Session([CIVIC[0]]), lambda *a, **k: None, source=Source()) is None


def test_prompt_asks_for_transient_duck_focus_plays_and_gives_it_back(tmp_path):
  stream, session, source, now = make(tmp_path)
  ready(stream, session)
  assert (tmp_path / 'ready').exists()  # projectiond may now route prompts here
  source.data += SILENCE + TONE
  stream.service()
  assert stream.state == 'focus_wait' and session.focus_requests() == [ga.FOCUS_GAIN_TRANSIENT_MAY_DUCK]
  assert stream.handle(0, ma.AUDIO_FOCUS_NOTIFICATION, {1: [ma.STATE_GAIN_TRANSIENT]}) is False  # media sees it too
  assert stream.state == 'playing' and session.kinds()[-1] == (5, ma.AV_START_INDICATION)
  stream.service()
  media = [body for channel, kind, body in session.sent if (channel, kind) == (5, ma.AV_MEDIA_WITH_TIMESTAMP)]
  assert media and sum(len(b) - 8 for b in media) > 0
  stream.handle(5, ma.AV_MEDIA_ACK, {1: [1], 2: [len(media)]})
  now[0] += ga.RELEASE_AFTER + 0.1
  source.data += SILENCE
  stream.service()
  assert stream.state == 'ready'
  assert (5, ma.AV_STOP_INDICATION) in session.kinds() and session.focus_requests()[-1] == ma.FOCUS_RELEASE


def test_prompt_start_survives_a_slow_focus_answer(tmp_path):
  stream, session, source, now = make(tmp_path)
  ready(stream, session)
  source.data += TONE
  stream.service()
  assert stream.state == 'focus_wait'
  for _ in range(4):  # 0.8 s more of the prompt before the car grants focus
    now[0] += 0.2
    source.data += TONE
    stream.service()
  stream.handle(0, ma.AUDIO_FOCUS_NOTIFICATION, {1: [ma.STATE_GAIN_TRANSIENT]})
  assert len(stream.buffer) == len(TONE) * 5  # nothing of the first second was dropped


def test_prompt_over_music_does_not_touch_focus(tmp_path):
  stream, session, source, now = make(tmp_path)
  stream.media = Media()
  stream.media.state = 'playing'
  ready(stream, session)
  source.data += TONE
  stream.service()
  assert stream.state == 'playing' and session.focus_requests() == []
  now[0] += ga.RELEASE_AFTER + 0.1
  stream.service()
  assert stream.state == 'ready' and session.focus_requests() == []


def test_music_releasing_mid_prompt_leaves_the_release_to_the_prompt(tmp_path):
  stream, msession, source, now = make(tmp_path)
  music = ma.MediaAudio(msession, 4, 0, Source(), lambda *a, **k: None, pause=lambda: None, clock=lambda: now[0])
  music.state = 'playing'
  music.guidance, stream.media = stream, music
  ready(stream, msession)
  source.data += TONE
  stream.service()
  assert stream.state == 'playing'
  music._give_back('silence')
  assert ma.FOCUS_RELEASE not in msession.focus_requests()
  now[0] += ga.RELEASE_AFTER + 0.1
  stream.service()
  assert msession.focus_requests() == [ma.FOCUS_RELEASE]


def test_car_taking_focus_stops_the_prompt(tmp_path):
  stream, session, source, now = make(tmp_path)
  ready(stream, session)
  source.data += TONE
  stream.service()
  stream.handle(0, ma.AUDIO_FOCUS_NOTIFICATION, {1: [ma.STATE_GAIN]})
  stream.handle(0, ma.AUDIO_FOCUS_NOTIFICATION, {1: [ma.STATE_LOSS_TRANSIENT]})
  assert stream.state == 'ready' and session.focus_requests() == [ga.FOCUS_GAIN_TRANSIENT_MAY_DUCK]


def test_rejected_channel_clears_the_marker_so_prompts_stay_in_music(tmp_path):
  stream, session, source, now = make(tmp_path)
  ready(stream, session)
  assert (tmp_path / 'ready').exists()
  source.routed = False
  now[0] += 1
  stream.service()
  assert not (tmp_path / 'ready').exists()
  stream2, session2, _, _ = make(tmp_path)
  stream2.service()
  stream2.handle(5, ma.MSG_CHANNEL_OPEN_RESPONSE, {1: [-1]})
  assert stream2.state == 'unavailable' and not (tmp_path / 'ready').exists()


def test_16_khz_car_gets_the_pipe_decimated(tmp_path):
  narrow = [{'id': 6, 'media_type': 1, 'audio_type': 1, 'audio_configs': [{1: [16000], 2: [16], 3: [1]}]}]
  stream, session, source, now = make(tmp_path, narrow)
  ready(stream, session)
  source.data += TONE
  stream.service()
  stream.handle(0, ma.AUDIO_FOCUS_NOTIFICATION, {1: [ga.STATE_GAIN_TRANSIENT_GUIDANCE_ONLY]})
  stream.service()
  sent = sum(len(body) - 8 for channel, kind, body in session.sent if (channel, kind) == (6, ma.AV_MEDIA_WITH_TIMESTAMP))
  assert 0 < sent <= len(TONE) // 3
  assert ga.decimate(struct.pack('<hhhhhh', 3, 6, 9, -3, -6, -9), 3) == struct.pack('<hh', 6, -6)
