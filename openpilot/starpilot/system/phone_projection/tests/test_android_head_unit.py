import socket
import threading
import time

from openpilot.starpilot.system.phone_projection.android.session import (HeadUnitConfig, HeadUnitSession, MEDIA_ACK, MEDIA_DATA,
                                                                         MIC_OPEN_REQUEST, MIC_OPEN_RESPONSE, TOUCH_DOWN,
                                                                         service_discovery_response)
from openpilot.starpilot.system.phone_projection.microphone import SILENCE, MicrophoneFeed
from openpilot.starpilot.system.starport.wire import field
from openpilot.starpilot.system.starport.session import ProjectionSession
from openpilot.starpilot.system.starport.tests.fake_head_unit import make_identity
from openpilot.starpilot.system.starport.wire import parse_fields

CFG = HeadUnitConfig(resolution=3, width=1920, height=1080, margin_width=960, margin_height=0)


class Sink:
  def __init__(self):
    self.configs, self.frames, self.closed, self.started = [], [], threading.Event(), threading.Event()
    self.navigation = []

  def on_video_start(self, session):
    self.started.set()

  def on_video_config(self, data):
    self.configs.append(data)

  def on_video_frame(self, data):
    self.frames.append(data)

  def on_audio(self, *args):
    pass

  def on_audio_stopped(self, name):
    pass

  def on_session_closed(self, session):
    self.closed.set()

  def on_navigation(self, session, kind, data):
    self.navigation.append(kind)


def test_service_discovery_describes_video_and_touch():
  fields = parse_fields(service_discovery_response(CFG))
  services = [parse_fields(s) for s in fields[1]]
  video = next(parse_fields(s[3][0]) for s in services if 3 in s and parse_fields(s[3][0]).get(1) == [3])
  config = parse_fields(video[4][0])
  assert config[1] == [3] and config[3] == [960]
  touch = next(parse_fields(parse_fields(s[4][0])[2][0]) for s in services if 4 in s)
  assert touch[1] == [960] and touch[2] == [1080]


def test_service_discovery_offers_a_microphone():
  # Android Auto drops a head unit without one: "Critical error 2 detail: 24 msg: No audio/mic".
  services = [parse_fields(s) for s in parse_fields(service_discovery_response(CFG))[1]]
  mic = next(parse_fields(s[5][0]) for s in services if 5 in s)
  assert mic[1] == [1]
  assert parse_fields(mic[2][0]) == {1: [16000], 2: [16], 3: [1]}


def test_phone_mic_gets_the_comma_microphone_while_open(tmp_path):
  identity = make_identity(tmp_path)
  sink, opened = Sink(), []
  sink.on_microphone = lambda session, open_: opened.append(open_)
  a, b = socket.socketpair()
  hu = HeadUnitSession(a, CFG, sink, log=lambda m: None, certificate=identity["hu_cert"], private_key=identity["hu_key"])
  sent = []
  hu.send = lambda channel, kind, body=b"", **kw: sent.append((channel, kind, body))
  mic = hu.ch.microphone
  assert not hu.send_microphone(b"\x01\x00")  # closed until the phone opens it

  hu.dispatch(mic, MIC_OPEN_REQUEST, field(1, 1) + field(4, 2))
  assert opened == [True] and sent[-1][:2] == (mic, MIC_OPEN_RESPONSE)
  assert hu.send_microphone(b"\x01\x00") and hu.send_microphone(b"\x02\x00")
  assert not hu.send_microphone(b"\x03\x00")  # two unacknowledged blocks is the phone's limit
  assert sent[-1][1] == MEDIA_DATA and sent[-1][2][8:] == b"\x02\x00"
  hu.dispatch(mic, MEDIA_ACK, field(1, 0) + field(2, 1))
  assert hu.send_microphone(b"\x03\x00")

  hu.dispatch(mic, MIC_OPEN_REQUEST, field(1, 0))
  assert opened == [True, False] and not hu.send_microphone(b"\x04\x00")
  a.close()
  b.close()


def test_microphone_feed_sends_micd_audio_and_silence_without_it():
  blocks, got = [b"\x05\x00" * 800, None], []
  done = threading.Event()

  def send(pcm):
    got.append(pcm)
    if len(got) >= 2:
      done.set()

  feed = MicrophoneFeed(send, reader_factory=lambda: (lambda timeout: blocks.pop(0) if blocks else None), log=lambda m: None).start()
  assert done.wait(2)
  feed.stop()
  assert got[0] == b"\x05\x00" * 800 and got[1] == SILENCE


def test_starport_phone_projects_into_the_head_unit(tmp_path):
  identity = make_identity(tmp_path)
  phone_sock, hu_sock = socket.socketpair()
  sink = Sink()
  hu = HeadUnitSession(hu_sock, CFG, sink, log=lambda m: None, certificate=identity["hu_cert"], private_key=identity["hu_key"])
  hu_thread = threading.Thread(target=lambda: (hu.handshake(), hu.run()), daemon=True)
  hu_thread.start()

  phone = ProjectionSession(phone_sock, str(identity["phone_cert"]), str(identity["phone_key"]), ca=str(identity["root"]))
  phone.authenticate()
  phone.touch_units = {"960x1080@1920x1080-960x0": "pixels"}  # Android Auto reads touches in the picture's own pixels
  mode = phone.start("Pixel", "Google")
  assert (mode.width, mode.height) == (1920, 1080)
  deadline = time.monotonic() + 5
  while not phone.focused and time.monotonic() < deadline:
    phone.pump(0.1)
  assert phone.focused
  assert sink.started.wait(2)

  keyframe = b"\x00\x00\x00\x01\x67sps\x00\x00\x00\x01\x68pps\x00\x00\x00\x01\x65idr"
  phone.send_frame(keyframe, 1000, keyframe=True)
  deadline = time.monotonic() + 3
  while not sink.frames and time.monotonic() < deadline:
    phone.pump(0.1)
  assert sink.frames and sink.frames[-1].endswith(b"idr")

  hu.send_touch(TOUCH_DOWN, [(480, 540, 0)])  # the middle of the 960x1080 picture inside the margins
  deadline = time.monotonic() + 3
  while not phone.touch_events and time.monotonic() < deadline:
    phone.pump(0.1)
  assert phone.touch_events
  assert abs(phone.touch_events[0].x - 0.5) < 0.01 and abs(phone.touch_events[0].y - 0.5) < 0.01

  phone_sock.close()
  assert sink.closed.wait(3)


class GuidingFeed:
  def snapshot(self):
    return {'state': 'guiding', 'metric': False, 'road': 'Main Street', 'type': 'turn', 'modifier': 'left',
            'distance': 400.0, 'remaining': 8000.0, 'duration': 800.0}


def test_phone_turn_by_turn_reaches_the_head_unit(tmp_path):
  from openpilot.starpilot.system.starport.nav_status import NAV_CURRENT_POSITION, NAV_NOTIFICATION, NavStatus
  identity = make_identity(tmp_path)
  phone_sock, hu_sock = socket.socketpair()
  sink = Sink()
  hu = HeadUnitSession(hu_sock, CFG, sink, log=lambda m: None, certificate=identity["hu_cert"], private_key=identity["hu_key"])
  threading.Thread(target=lambda: (hu.handshake(), hu.run()), daemon=True).start()
  phone = ProjectionSession(phone_sock, str(identity["phone_cert"]), str(identity["phone_key"]), ca=str(identity["root"]))
  phone.authenticate()
  phone.start("Pixel", "Google")
  phone.nav = NavStatus.create(phone, lambda *a, **k: None, feed=GuidingFeed())
  assert phone.nav is not None  # the head unit offers the navigation service
  deadline = time.monotonic() + 5
  while not {NAV_NOTIFICATION, NAV_CURRENT_POSITION} <= set(sink.navigation) and time.monotonic() < deadline:
    phone.nav.service()
    phone.pump(0.1)
  assert phone.nav.heard and phone.nav.started  # our start request, not StarPort's silent-car fallback
  assert {NAV_NOTIFICATION, NAV_CURRENT_POSITION} <= set(sink.navigation)
  phone_sock.close()
  assert sink.closed.wait(3)


def test_phone_song_and_play_state_arrive_on_the_media_status_channel(tmp_path):
  identity = make_identity(tmp_path)
  from openpilot.starpilot.system.phone_projection.android.session import PLAYBACK_METADATA, PLAYBACK_STATUS
  from openpilot.starpilot.system.starport.media_status import metadata_message, status_message
  services = [parse_fields(s) for s in parse_fields(service_discovery_response(CFG))[1]]
  assert any(s.get(1) == [10] and s.get(9) == [b""] for s in services)
  sink, got = Sink(), []
  sink.on_playback_status = lambda session, status, seconds: got.append(("status", status, seconds))
  sink.on_playback_metadata = lambda session, *song: got.append(("song", *song))
  a, b = socket.socketpair()
  hu = HeadUnitSession(a, CFG, sink, log=lambda m: None, certificate=identity["hu_cert"], private_key=identity["hu_key"])
  track = {"source": "phone", "status": "playing", "title": "Song", "artist": "Band", "album": "Record",
           "durationMs": 215000, "position": {"ms": 42000, "at": 0, "speed": 0.0}}
  hu.dispatch(hu.ch.media_status, PLAYBACK_METADATA, metadata_message(track))
  hu.dispatch(hu.ch.media_status, PLAYBACK_STATUS, status_message(track, now_ms=0))
  hu.dispatch(hu.ch.media_status, PLAYBACK_STATUS, status_message({**track, "status": "paused"}, now_ms=0))
  assert got == [("song", "Song", "Band", "Record", 215), ("status", "playing", 42), ("status", "paused", 42)]
  a.close()
  b.close()


def test_media_buttons_are_declared_and_sent_as_one_press_and_release(tmp_path):
  identity = make_identity(tmp_path)
  from openpilot.starpilot.system.phone_projection.android.session import INPUT_EVENT, KEY_NEXT, MEDIA_KEYS
  from openpilot.starpilot.system.starport.touch import KeyTracker
  services = [parse_fields(s) for s in parse_fields(service_discovery_response(CFG))[1]]
  assert next(parse_fields(s[4][0]) for s in services if 4 in s)[1] == list(MEDIA_KEYS)
  a, b = socket.socketpair()
  hu = HeadUnitSession(a, CFG, Sink(), log=lambda m: None, certificate=identity["hu_cert"], private_key=identity["hu_key"])
  sent = []
  hu.send = lambda channel, kind, body=b"", **kw: sent.append((channel, kind, body))
  hu.send_key(KEY_NEXT)
  assert sent == []  # nothing before the phone opens its input channel
  hu.open_channels.add(hu.ch.input)
  hu.send_key(KEY_NEXT)
  keys = KeyTracker()
  assert [(c, k) for c, k, _ in sent] == [(hu.ch.input, INPUT_EVENT)] * 2
  assert [keys.decode(body) for _, _, body in sent] == [["next"], []]  # StarPort reads it as a car's button
  a.close()
  b.close()
