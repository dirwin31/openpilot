import os
import struct
import time

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from openpilot.starpilot.system.carplay.airplay.session import open_audio_packet
from openpilot.starpilot.system.phone_projection import settings
from openpilot.starpilot.system.phone_projection.car_split import car_layout, car_split, publish_target
from openpilot.starpilot.system.phone_projection.decoder import FrameLayout, access_units
from openpilot.starpilot.system.phone_projection.ipc import StatusReader, Touch, TouchReceiver, TouchSender, read_target, write_status, write_target
from openpilot.starpilot.system.phone_projection.layout import (Rect, android_crop, android_density, android_margins, android_mode,
                                                                carplay_size, carplay_width_mm, fit, phone_fps, snap, split)
from openpilot.starpilot.system.starport.projection_geometry import projection_geometry
from openpilot.starpilot.system.phone_projection.runtime import TouchTracker
from openpilot.starpilot.system.phone_projection.video import VideoPipe, VideoPublisher


def test_split_puts_the_phone_on_the_chosen_side():
  comma, phone = split(Rect(0, 0, 2160, 1080), "right")
  assert (comma.x, comma.width, phone.x, phone.width) == (0, 1080, 1080, 1080)
  comma, phone = split(Rect(100, 0, 1000, 500), "left")
  assert (phone.x, comma.x) == (100, 600)


def test_fit_letterboxes():
  r = fit(1080, 1080, Rect(0, 0, 960, 1080))
  assert (r.x, r.width, r.height) == (0, 960, 960) and r.y == 60


def test_android_frame_holds_exactly_the_panel():
  assert android_mode((640, 720)) == (2, (1280, 720)) and android_margins((640, 720)) == (640, 0)
  assert android_mode((960, 1080)) == (3, (1920, 1080)) and android_crop((960, 1080)) == (480, 0, 960, 1080)
  assert android_mode((400, 480)) == (1, (800, 480)) and android_crop((400, 480)) == (200, 0, 400, 480)
  assert android_crop((1080, 1080)) == (420, 0, 1080, 1080)
  assert android_mode((360, 1280)) == (6, (720, 1280))


# Every shape the phone half can take: device panels, car-screen halves, an odd width, wide-and-short halves (margins above
# and below), exact frame sizes (no margins), portrait halves and panels larger than every frame.
PANELS = [(1080, 1080), (960, 1080), (640, 720), (400, 480), (641, 719), (1280, 400), (960, 400), (1280, 720), (800, 480),
          (1920, 1080), (360, 1280), (540, 1920), (2400, 1080), (1200, 2000), (2000, 900)]


@pytest.mark.parametrize("panel", PANELS)
def test_android_touches_cover_exactly_the_picture(panel):
  """The touch area the phone is told about is the picture inside the margins, and taps land in it edge to edge."""
  from types import SimpleNamespace
  from openpilot.starpilot.system.phone_projection.android.runner import AndroidAutoRunner
  from openpilot.starpilot.system.phone_projection.android.session import TOUCH_DOWN, TOUCH_UP, HeadUnitConfig, service_discovery_response
  from openpilot.starpilot.system.starport.wire import parse_fields

  index, (width, height) = android_mode(panel)
  margin_w, margin_h = android_margins(panel)
  x, y, cw, ch = android_crop(panel)
  assert 0 <= margin_w < width and 0 <= margin_h < height
  assert (x, y, cw, ch) == (margin_w // 2, margin_h // 2, width - margin_w, height - margin_h)
  assert x + cw <= width and y + ch <= height
  if panel[0] <= width and panel[1] <= height:
    assert (cw, ch) == panel
  else:
    assert abs(cw / ch - panel[0] / panel[1]) < 2 / min(cw, ch)

  body = service_discovery_response(HeadUnitConfig(index, width, height, margin_w, margin_h))
  services = [parse_fields(s) for s in parse_fields(body)[1]]
  touch = next(parse_fields(parse_fields(s[4][0])[2][0]) for s in services if 4 in s)
  assert (touch[1][0], touch[2][0]) == (cw, ch)

  sent = []
  session = SimpleNamespace(send_touch=lambda action, pointers, index=0: sent.append((action, pointers)))
  runner = SimpleNamespace(session=session, ctx=SimpleNamespace(panel=panel), touches=TouchTracker())
  taps = [(0.0, 0.0), (1.0, 1.0), (0.5, 0.5), (1.0, 0.0)]
  for tx, ty in taps:
    AndroidAutoRunner.touch(runner, [Touch("down", 0, tx, ty), Touch("up", 0, tx, ty)])
  points = [pointers[0][:2] for action, pointers in sent if action == TOUCH_DOWN]
  assert [action for action, _ in sent] == [TOUCH_DOWN, TOUCH_UP] * len(taps)
  assert points[0] == (0, 0) and points[1] == (cw - 1, ch - 1) and points[3] == (cw - 1, 0)
  assert abs(points[2][0] - (cw - 1) / 2) <= 0.5 and abs(points[2][1] - (ch - 1) / 2) <= 0.5


def test_carplay_asks_for_exactly_one_or_two_times_the_panel():
  assert carplay_size((960, 1080)) == (960, 1080)
  assert carplay_size((1080, 1080)) == (1080, 1080)
  assert carplay_size((640, 720)) == (1280, 1440)
  assert carplay_size((400, 480)) == (800, 960)
  assert carplay_width_mm((960, 1080)) == 200 and carplay_width_mm((640, 720)) == 133


def test_snap_lands_on_even_pixels():
  assert snap(Rect(1.2, 0.9, 639.3, 719.6)) == Rect(2, 0, 638, 720)


@pytest.mark.parametrize("size,margins,origin,phone", [
  ((1280, 720), (0, 0), (0, 0), Rect(640, 0, 640, 720)),
  ((1920, 1080), (0, 0), (0, 0), Rect(960, 0, 960, 1080)),
  ((800, 480), (0, 0), (0, 0), Rect(400, 0, 400, 480)),
  ((1280, 720), (100, 0), (51, 0), Rect(589, 0, 590, 720)),
])
def test_car_layout_puts_the_phone_on_whole_even_pixels(size, margins, origin, phone):
  geometry = projection_geometry(*size, *margins)
  right = car_layout(geometry, "right", origin)
  left = car_layout(geometry, "left", origin)
  if origin == (0, 0):
    assert right.phone == phone
  for split_ in (right, left):
    assert split_.phone.width % 2 == 0 and split_.phone.height % 2 == 0
    assert (split_.phone.x + origin[0]) % 2 == 0 and (split_.phone.y + origin[1]) % 2 == 0
    assert 0 <= split_.phone.x and split_.phone.x + split_.phone.width <= geometry.width
  assert right.target == left.target
  assert right.comma.width * geometry.scale == pytest.approx(right.phone.x - right.left)


def test_target_round_trip(tmp_path):
  path = tmp_path / "target.json"
  assert read_target(path) is None
  write_target((640, 720), path)
  assert read_target(path) == (640, 720)
  path.write_text('{"width": 641, "height": 720}')
  assert read_target(path) is None


def test_settings_round_trip_and_flag(tmp_path):
  assert settings.load(tmp_path) == settings.Settings()
  settings.update(tmp_path, enabled=True, side="left", audio="music")
  loaded = settings.load(tmp_path)
  assert (loaded.enabled, loaded.side, loaded.audio) == (True, "left", "music") and settings.enabled(tmp_path)
  (tmp_path / "settings.json").write_text('{"side": "top", "audio": 3}')
  assert (settings.load(tmp_path).side, settings.load(tmp_path).audio) == ("right", "phone")


def test_status_expires(tmp_path):
  path = tmp_path / "status.json"
  write_status({"state": "active"}, path)
  reader = StatusReader(path, max_age=5)
  assert reader.read()["state"] == "active"
  assert reader.read(now=time.monotonic() + 10) == {}


def test_touches_cross_the_socket():
  import tempfile
  path = os.path.join(tempfile.mkdtemp(dir="/tmp"), "t.sock")
  receiver, sender = TouchReceiver(path), TouchSender(path)
  try:
    sender.send(Touch("down", 1, 0.25, 0.75))
    sender.request_picture()
    sender.send(Touch("up", 1, 0.25, 0.75))
    requests = []
    deadline = time.monotonic() + 1
    got = []
    while len(got) < 2 and time.monotonic() < deadline:
      got += receiver.drain(lambda: requests.append(1))
    assert requests == [1]
    assert got == [Touch("down", 1, 0.25, 0.75), Touch("up", 1, 0.25, 0.75)]
  finally:
    sender.close()
    receiver.close()


def test_touch_tracker_limits_slots():
  tracker = TouchTracker(slots=2)
  assert tracker.apply(Touch("down", 7, 0.1, 0.1)) == (0, True)
  assert tracker.apply(Touch("down", 8, 0.2, 0.2)) == (1, True)
  assert tracker.apply(Touch("down", 9, 0.3, 0.3)) is None
  assert tracker.apply(Touch("move", 9, 0.3, 0.3)) is None
  assert tracker.apply(Touch("up", 7, 0.5, 0.5)) == (0, False)
  assert tracker.active() == {1: (0.2, 0.2)}


class FakePhone:
  def __init__(self, claim):
    self.claim, self.seen = claim, []

  def touch(self, kind, pointer, x, y):
    self.seen.append((kind, x, y))
    return self.claim(x, y)


def test_car_split_routes_touches(tmp_path):
  settings.update(tmp_path, enabled=True, side="left")
  geometry = projection_geometry(1280, 720)
  car = car_split(geometry, settings=settings.load(tmp_path))
  assert car.viewport == (960, 1080) and car.phone == Rect(0, 0, 640, 720) and car.comma.x == 960
  phone = FakePhone(lambda x, y: x < 640)
  from collections import namedtuple
  TouchEvent = namedtuple("TouchEvent", "kind x y")
  routed = car.route([TouchEvent("down", 0.25, 0.5), TouchEvent("down", 0.75, 0.5), TouchEvent("up", 1.0, 0.5)], phone)
  assert [e.kind for e in routed] == ["down", "up"]
  assert routed[0].x == pytest.approx(0.5) and routed[1].x == pytest.approx(1.0)
  assert phone.seen[0] == ("down", pytest.approx(320), pytest.approx(360))
  assert car_split(geometry, settings=settings.Settings(enabled=False)) is None


def test_carplay_audio_packet_is_decrypted_and_swapped():
  key = os.urandom(32)
  header = bytes([0x80, 0x60]) + struct.pack(">HII", 1, 480, 0x1234)
  pcm_big_endian = struct.pack(">4h", 1, -2, 300, -400)
  nonce8 = os.urandom(8)
  sealed = ChaCha20Poly1305(key).encrypt(b"\0" * 4 + nonce8, pcm_big_endian, header[4:12])
  pcm = open_audio_packet(key, header + sealed + nonce8)
  assert struct.unpack("<4h", pcm) == (1, -2, 300, -400)
  assert open_audio_packet(key, header + sealed[:-1] + b"\0" + nonce8) is None


def test_access_units_split_on_pictures():
  sps, pps = b"\0\0\0\x01\x67a", b"\0\0\0\x01\x68b"
  idr, p = b"\0\0\0\x01\x65\x88", b"\0\0\0\x01\x41\x9a"
  units = access_units(sps + pps + idr + p)
  assert len(units) == 2 and units[0].startswith(sps) and units[1] == p


class FakeServer:
  def __init__(self, name):
    self.sent = []

  def create_buffers_with_sizes(self, *args):
    pass

  def start_listener(self):
    pass

  def send(self, stream, data, frame_id, *_):
    self.sent.append((stream, len(data), frame_id))


class FakeDecoder:
  layout = FrameLayout(4, 2, 128, 128 * 32, 128 * 48)

  def __init__(self, width, height, hevc=False):
    self.units = []
    self.released = 0

  def push(self, unit, timestamp_us=0):
    self.units.append(unit)
    return True

  def pull(self, timeout_ms=0):
    if not self.units:
      return None
    self.units.pop()
    return self.layout, bytearray(self.layout.size), 0, 1

  def release(self):
    self.released += 1

  def close(self):
    pass


def test_video_pipe_decodes_and_publishes_with_config_first():
  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  decoders = []

  def factory(*args, **kwargs):
    decoders.append(FakeDecoder(*args, **kwargs))
    return decoders[-1]

  seen = []
  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=factory, log=lambda m: None)
  original = FakeDecoder.push
  FakeDecoder.push = lambda self, unit, ts=0: (seen.append(unit), original(self, unit, ts))[1]
  try:
    pipe.config(b"CFG")
    pipe.submit(b"PIC")
    deadline = time.monotonic() + 2
    while pipe.published < 1 and time.monotonic() < deadline:
      time.sleep(0.01)
  finally:
    FakeDecoder.push = original
    pipe.close()
  assert pipe.published == 1 and publisher.server.sent[0][:2] == (0, FakeDecoder.layout.size)
  assert seen[0] == b"CFGPIC"


def test_carplay_audio_stream_receives_udp_packets():
  import socket
  from openpilot.starpilot.system.carplay.airplay.session import AudioStream
  key = os.urandom(32)
  got = []
  stream = AudioStream(key, "127.0.0.1", "media", 48000, 2, lambda *args: got.append(args), lambda m: None)
  tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    for seq in range(3):
      header = bytes([0x80, 0x60]) + struct.pack(">HII", seq, seq * 2, 1)
      nonce8 = struct.pack(">Q", seq)
      sealed = ChaCha20Poly1305(key).encrypt(b"\0" * 4 + nonce8, struct.pack(">2h", seq, -seq), header[4:12])
      tx.sendto(header + sealed + nonce8, ("127.0.0.1", stream.port))
    deadline = time.monotonic() + 2
    while len(got) < 3 and time.monotonic() < deadline:
      time.sleep(0.01)
  finally:
    tx.close()
    stream.close()
  assert [g[:3] for g in got] == [("media", 48000, 2)] * 3
  assert struct.unpack("<2h", got[2][3]) == (2, -2)


def _wait(predicate, seconds=2.0):
  deadline = time.monotonic() + seconds
  while not predicate() and time.monotonic() < deadline:
    time.sleep(0.01)
  return predicate()


def test_video_pipe_waits_for_a_keyframe_after_dropping_a_backlog(monkeypatch):
  import openpilot.starpilot.system.phone_projection.video as video
  monkeypatch.setattr(video, "QUEUE_LIMIT", 0)
  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  asked = []
  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=lambda *a, **k: FakeDecoder(*a), request_keyframe=lambda: asked.append(1),
                   log=lambda m: None)
  try:
    pipe.config(b"\0\0\0\x01\x67a")
    pipe.submit(b"\0\0\0\x01\x41p")
    assert pipe.awaiting_keyframe and asked and pipe.queue.empty()
    pipe.submit(b"\0\0\0\x01\x65i")
    assert not pipe.awaiting_keyframe
    assert pipe.queue.get_nowait() == b"\0\0\0\x01\x67a\0\0\0\x01\x65i"
  finally:
    pipe.close()


def test_video_pipe_stops_waiting_for_a_keyframe_that_never_comes(monkeypatch):
  import openpilot.starpilot.system.phone_projection.video as video
  monkeypatch.setattr(video, "QUEUE_LIMIT", 0)
  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=lambda *a, **k: FakeDecoder(*a), log=lambda m: None)
  try:
    pipe.config(b"\0\0\0\x01\x67a")
    pipe.submit(b"\0\0\0\x01\x41p")
    assert pipe.awaiting_keyframe
    monkeypatch.setattr(video, "QUEUE_LIMIT", 120)
    pipe.keyframe_wait_since -= video.KEYFRAME_GIVE_UP_SECONDS
    pipe.submit(b"\0\0\0\x01\x41q")
    assert not pipe.awaiting_keyframe
    assert pipe.queue.get_nowait() == b"\0\0\0\x01\x67a\0\0\0\x01\x41q"
  finally:
    pipe.close()


def test_video_pipe_recreates_a_failed_decoder(monkeypatch):
  import openpilot.starpilot.system.phone_projection.video as video
  from openpilot.starpilot.system.phone_projection.decoder import DecoderError
  monkeypatch.setattr(video, "RECOVER_SECONDS", 0.01)
  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  attempts = []

  def factory(*args, **kwargs):
    attempts.append(1)
    if len(attempts) == 1:
      raise DecoderError("busy")
    return FakeDecoder(*args)

  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=factory, log=lambda m: None)
  try:
    assert _wait(lambda: len(attempts) >= 2)
    assert pipe.awaiting_keyframe
    pipe.submit(b"\0\0\0\x01\x65i")
    assert _wait(lambda: pipe.published == 1) and pipe.error == ""
  finally:
    pipe.close()


def test_a_stalled_audio_stream_does_not_hold_up_the_others(tmp_path):
  import threading
  from openpilot.starpilot.system.phone_projection.audio import MusicOutput
  server = tmp_path / "pulse.sock"
  server.touch()
  stall = threading.Event()
  written = []

  class FakeStream:
    def __init__(self, server, name, rate, channels, sink):
      self.name, self.format = name, (rate, channels)

    def write(self, pcm):
      if self.name == "media":
        stall.wait(2)
      written.append((self.name, pcm))

    def close(self):
      pass

  output = MusicOutput(log=lambda m: None, socket_path=lambda: server, stream_factory=FakeStream, request_path=tmp_path / "req")
  output.request(True)
  try:
    for i in range(100):
      assert output.write("media", 48000, 2, b"m%d" % i)
    assert output.write("alert", 48000, 2, b"a")
    assert _wait(lambda: ("alert", b"a") in written)
    assert not any(name == "media" for name, _ in written)
  finally:
    stall.set()
    output.close()


def test_navigation_prompts_follow_the_car_guidance_channel(tmp_path):
  from openpilot.starpilot.system.phone_projection.audio import MusicOutput, is_guidance
  assert is_guidance("android-speech") and is_guidance("carplay-default") and is_guidance("carplay-alt-default")
  assert not any(is_guidance(n) for n in ("android-media", "android-system", "carplay-media", "carplay-telephony"))
  server = tmp_path / "pulse.sock"
  server.touch()
  opened, ready, logs = [], [True], []

  class FakeStream:
    def __init__(self, server, name, rate, channels, sink):
      if sink == "guidance" and not ready[0]:
        raise OSError("no such sink")
      self.format = (rate, channels)
      opened.append((name, sink))

    def write(self, pcm):
      pass

    def close(self):
      pass

  output = MusicOutput(log=logs.append, socket_path=lambda: server, stream_factory=FakeStream, request_path=tmp_path / "req",
                       guidance_ready=lambda: True)
  output.request(True)
  try:
    output.write("android-speech", 16000, 1, b"s")
    output.write("android-media", 48000, 2, b"m")
    assert _wait(lambda: ("android-speech", "guidance") in opened and ("android-media", "spotify") in opened)
    ready[0] = False  # a server started before the guidance sink existed: prompts fall back to the music mix
    output.write("carplay-default", 48000, 2, b"c")
    assert _wait(lambda: ("carplay-default", "spotify") in opened)
    writer = output.writers["carplay-default"]
    writer.guidance_retry_at = 0.0
    writer.stream = None
    output.write("carplay-default", 48000, 2, b"c")
    assert _wait(lambda: opened.count(("carplay-default", "spotify")) == 2)
    assert sum("guidance output unavailable" in m for m in logs) == 1  # a retry that fails the same way is not logged again
  finally:
    output.close()


def test_car_guidance_marker_counts_only_while_fresh(tmp_path):
  from openpilot.starpilot.system.phone_projection.audio import GUIDANCE_FRESH_SECONDS, car_guidance_ready
  marker = tmp_path / "ready"
  assert not car_guidance_ready(marker)
  marker.write_text("1")
  assert car_guidance_ready(marker)
  old = time.time() - GUIDANCE_FRESH_SECONDS - 1  # noqa: TID251
  os.utime(marker, (old, old))
  assert not car_guidance_ready(marker)


def test_a_stale_target_falls_back(tmp_path):
  path = tmp_path / "target.json"
  write_target((640, 720), path)
  assert read_target(path) == (640, 720)
  old = time.time() - 120  # noqa: TID251
  os.utime(path, (old, old))
  assert read_target(path) is None


def test_phone_rate_and_android_density_follow_the_screen():
  assert phone_fps("tici") == 60 and phone_fps("tizi") == 30 and phone_fps("mici") == 30
  assert android_density((960, 1080)) == 200
  assert android_density((640, 720)) == 133
  assert android_density((400, 480)) == 120


def test_video_pipe_hands_each_frame_back_to_the_decoder():
  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  decoders = []

  def factory(*args, **kwargs):
    decoders.append(FakeDecoder(*args))
    return decoders[-1]

  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=factory, log=lambda m: None)
  try:
    pipe.submit(b"\0\0\0\x01\x65i")
    assert _wait(lambda: pipe.published == 1)
    assert decoders[0].released == 1
  finally:
    pipe.close()


def test_phone_half_holds_through_a_short_drop_and_slides_in(monkeypatch):
  import openpilot.starpilot.system.phone_projection.view as view

  class Status:
    value = {"state": "active", "side": "left"}

    def read(self):
      return self.value

  class Sender:
    def send(self, touch):
      pass

    def close(self):
      pass

  clock = [100.0]
  monkeypatch.setattr(view.time, "monotonic", lambda: clock[0])
  status = Status()
  phone = view.PhoneView(status=status, sender=Sender())
  screen = Rect(0, 0, 2160, 1080)
  comma, half = phone.split(screen)
  assert half == Rect(0, 0, 1080, 1080) and comma.x == 1080
  assert phone._slide(half).x == -1080
  clock[0] += view.SLIDE_SECONDS
  assert phone._slide(half) == half
  status.value = {"state": "connecting", "side": "left", "updated": 0}
  clock[0] += view.RECONNECT_HOLD - 1
  assert phone.split(screen) is not None
  clock[0] += 2
  assert phone.split(screen) is None


def test_spotify_takes_the_audio_server_only_when_it_can_start(tmp_path, monkeypatch):
  from openpilot.starpilot.soloist import supervisor
  from openpilot.starpilot.soloist.paths import Layout
  from types import SimpleNamespace

  layout = Layout(tmp_path)
  online = [False]
  sup = supervisor.Supervisor(layout, output=object(), clock=lambda: 10.0, network=lambda: online[0])
  monkeypatch.setattr(sup, "desired", lambda: ("running", "", ("target", "key", None)))
  prefs = SimpleNamespace(source="spotify")
  assert not sup._spotify_takes_over(prefs)  # Spotify is off
  layout.enabled_flag.parent.mkdir(parents=True, exist_ok=True)
  layout.enabled_flag.touch()
  assert not sup._spotify_takes_over(prefs)  # no network yet: the phone keeps the server
  online[0] = True
  sup.retry_at = 20.0
  assert not sup._spotify_takes_over(prefs)  # Spotify is backing off
  sup.retry_at = 0.0
  assert sup._spotify_takes_over(prefs)
  assert not sup._spotify_takes_over(SimpleNamespace(source="phone"))


def test_video_pipe_stops_polling_for_a_picture_that_never_comes(monkeypatch):
  import openpilot.starpilot.system.phone_projection.video as video
  monkeypatch.setattr(video, "OUTPUT_POLL_SECONDS", 0.05)
  pulls = []

  class Silent(FakeDecoder):
    def pull(self, timeout_ms=0):
      pulls.append(time.monotonic())
      return None

  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=lambda *a, **k: Silent(*a), log=lambda m: None)
  try:
    pipe.submit(b"\0\0\0\x01\x65i")
    assert _wait(lambda: pipe.pushed == 1)
    time.sleep(0.3)
    settled = len(pulls)
    time.sleep(0.4)
    assert len(pulls) - settled <= 1  # idle wait (0.5 s), not the 20 ms output poll
  finally:
    pipe.close()


def test_closing_the_screen_stream_frees_its_blocked_reader():
  import socket
  import threading
  from openpilot.starpilot.system.carplay.airplay.session import ScreenStream
  logs = []
  stream = ScreenStream(os.urandom(32), "127.0.0.1", "127.0.0.1", lambda *a: None, lambda *a: None, logs.append)
  phone = socket.create_connection(("127.0.0.1", stream.port))
  try:
    assert _wait(lambda: stream.conn is not None)
    reader = next(t for t in threading.enumerate() if t.name == "carplay-screen")
    stream.close()  # the phone never sends FIN, as when it drives off the hotspot
    reader.join(2)
    assert not reader.is_alive() and any("closed" in m for m in logs)
  finally:
    phone.close()


def test_a_stale_carplay_session_closing_keeps_the_new_picture():
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner
  from openpilot.starpilot.system.phone_projection.runtime import TouchTracker
  import threading

  class Audio:
    def request(self, wanted):
      self.wanted = wanted

  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.lock, runner.touches, runner.state = threading.Lock(), TouchTracker(), "active"
  runner.ctx = type("Ctx", (), {"audio": Audio(), "log": staticmethod(lambda m: None)})()
  old, new, pipe = object(), object(), object()
  runner.session, runner.pipe = new, pipe
  runner.on_session_closed(old)
  assert runner.session is new and runner.pipe is pipe and runner.state == "active"


def test_new_view_can_show_last_picture_without_new_phone_frame(monkeypatch):
  from uuid import uuid4
  from msgq.visionipc import VisionIpcClient
  from openpilot.starpilot.system.phone_projection import video

  name = f"projection-{uuid4().hex}"
  monkeypatch.setattr(video, 'VIPC_NAME', name)
  layout = FakeDecoder.layout
  publisher = VideoPublisher({0: layout})
  reader = VisionIpcClient(name, 0, conflate=True)
  for i in range(1, 7):
    publisher.send(0, layout, bytes([i]) * layout.size)
  view = VisionIpcClient(name, 0, conflate=True)
  assert view.connect(True) and view.recv(timeout_ms=0) is None
  for _ in range(2):
    publisher.replay(0, reader)
    frame = view.recv(timeout_ms=100)
    assert frame is not None and frame.frame_id == 6 and bytes(frame.data)[0] == 6


def test_carplay_prompts_spoken_on_the_media_stream_use_the_guidance_channel():
  from openpilot.starpilot.system.phone_projection.audio import is_guidance
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner, phone_speaking, speech_stream

  def modes(entity, mode):
    return {"appStates": [{"entity": 0, "appStateID": 2}, {"entity": entity, "speechMode": mode, "appStateID": 1}]}

  assert phone_speaking(modes(1, 1)) is True
  assert phone_speaking(modes(1, 2)) is False and phone_speaking(modes(0, -1)) is False
  assert phone_speaking({"appStates": [{"appStateID": 3, "entity": 1}]}) is None
  assert is_guidance(speech_stream("media", True)) and not is_guidance(speech_stream("media", False))
  assert speech_stream("telephony", True) == "carplay-telephony"

  writes, stops, events = [], [], []

  class Audio:
    def write(self, name, rate, channels, pcm):
      writes.append(name)

    def stop(self, name):
      stops.append(name)

  class Trace:
    def event(self, name, **values):
      events.append((name, values))

  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.ctx = type("Ctx", (), {"audio": Audio(), "log": print})()
  runner.trace, runner.link, runner.speaking, runner.audio_routes = Trace(), None, False, {}
  runner.on_audio("media", 48000, 2, b"m")
  runner.on_command("modesChanged", modes(1, 1))
  runner.on_audio("media", 48000, 2, b"p")
  runner.on_command("modesChanged", modes(0, -1))
  runner.on_audio("media", 48000, 2, b"m")
  assert writes == ["carplay-media", "carplay-speech", "carplay-media"]
  assert [v["to"] for n, v in events if n == "audio_route"] == writes
  runner.on_audio_stopped("media")
  assert stops == ["carplay-media", "carplay-speech"]


def test_phone_song_merges_partial_updates_and_a_new_title_drops_the_old_details():
  from openpilot.starpilot.system.phone_projection.runtime import NowPlayingState
  state = NowPlayingState(clock=lambda: 100.0)
  assert state.raw("CarPlay") is None
  state.update(title="Song", artist="Band", album="Record", durationMs=200000)
  state.update(status="playing", elapsedMs=5000)
  assert state.raw("CarPlay") == {"title": "Song", "artist": "Band", "album": "Record", "durationMs": 200000,
                                  "status": "playing", "elapsedMs": 5000, "at": 100000, "device": "CarPlay"}
  state.update(title="Next")
  assert state.raw("CarPlay") == {"title": "Next", "status": "playing", "device": "CarPlay"}
  state.clear()
  assert state.raw("CarPlay") is None


def test_now_playing_buttons_reach_projectiond_on_the_touch_socket():
  import os
  import tempfile
  from openpilot.starpilot.system.phone_projection import ipc
  path = os.path.join(tempfile.mkdtemp(dir="/tmp"), "t.sock")  # AF_UNIX paths are short; pytest's tmp_path is too long on macOS
  receiver = ipc.TouchReceiver(path)
  try:
    ipc.send_media("next", path)
    ipc.send_media("seek", path)  # not a phone screen control: never sent
    sender = ipc.TouchSender(path)
    sender.send(ipc.Touch("down", 0, 0.5, 0.5))
    sender.close()
    got = []
    touches = receiver.drain(on_media=got.append)
    assert got == ["next"] and [t.kind for t in touches] == ["down"]
  finally:
    receiver.close()


def test_carplay_now_playing_frames_fill_the_card_and_its_buttons_press_media_keys():
  from openpilot.starpilot.system.carplay.iap2.now_playing import NOW_PLAYING_UPDATE
  from openpilot.starpilot.system.carplay.iap2.wire import Body, Frame
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner
  from openpilot.starpilot.system.phone_projection.runtime import NowPlayingState
  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.track, runner.trace, runner.session = NowPlayingState(clock=lambda: 1.0), None, None
  song = Body().group(0, Body().string(1, "Song").string(12, "Band")).group(1, Body().u8(0, 2).u32(1, 1000))
  runner._route_frame(Frame.build(NOW_PLAYING_UPDATE, song))
  assert runner.now_playing() == {"title": "Song", "artist": "Band", "status": "paused", "elapsedMs": 1000, "at": 1000,
                                  "device": "CarPlay"}
  pressed = []
  runner.media("next")  # no session yet: nothing to send to
  runner.session = type("Session", (), {"send_media_key": lambda self, index: pressed.append(index)})()
  runner.media("next")
  runner.media("seek")
  assert pressed == [4]


def test_carplay_duck_commands_and_notification_music_level(monkeypatch, tmp_path):
  from types import SimpleNamespace
  from openpilot.starpilot.soloist import preferences
  from openpilot.starpilot.system.phone_projection.audio import MusicOutput, StreamWriter
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner

  monkeypatch.setattr(preferences, "load", lambda: preferences.Preferences(guidance_level=40))
  output = MusicOutput(request_path=tmp_path / "request", socket_path=lambda: tmp_path / "absent")
  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.ctx, runner.trace = SimpleNamespace(audio=output), None
  writer = StreamWriter.__new__(StreamWriter)
  writer.output, writer.gain = output, 1.0
  music = struct.pack("<hh", 8000, -8000) * 4800
  runner.on_command("duckAudio", {"volume": -14})
  now = time.monotonic()
  quiet = writer._music(music, 48000, 2, now)
  assert struct.unpack("<hh", quiet[-4:]) == (3200, -3200)
  assert output.music_gain(now + 31) == 1.0
  runner.on_command("unduckAudio", {})
  assert writer._music(music * 2, 48000, 2, now)[-4:] == music[-4:]
  output.request(True)
  try:
    output.write("carplay-alt-alert", 48000, 1, bytes(128))
    assert output.music_gain(time.monotonic()) == 1.0
    output.write("carplay-alt-alert", 48000, 1, music)
    assert output.music_gain(time.monotonic()) == 0.4
  finally:
    output.close()
  assert output.music_gain(time.monotonic()) == 1.0


def test_hidden_phone_keeps_its_size_published_so_projectiond_never_restarts(tmp_path):
  geometry, path = projection_geometry(1280, 720), tmp_path / "target.json"
  (tmp_path / "settings.json").write_text('{"side": "left"}')
  assert settings.load(tmp_path).show_screen  # saved before the option existed
  shown = settings.update(tmp_path, enabled=True)
  hidden = settings.update(tmp_path, show_screen=False)
  assert not settings.load(tmp_path).show_screen and hidden.enabled
  assert car_split(geometry, settings=shown) is not None and car_split(geometry, settings=hidden) is None
  target = car_layout(geometry, "left").target
  publish_target(geometry, settings=hidden, path=path)
  assert read_target(path) == target
  os.utime(path, (1, 1))
  assert read_target(path) is None
  publish_target(geometry, settings=hidden, path=path)
  assert read_target(path) == target
  path.unlink()
  publish_target(geometry, settings=settings.Settings(enabled=False), path=path)
  assert not path.exists()


def test_hidden_phone_gives_the_whole_screen_back_at_once():
  from unittest.mock import Mock
  from openpilot.starpilot.system.phone_projection.view import PhoneView
  status = {"state": "active", "side": "right", "shown": True}
  phone = PhoneView(status=Mock(read=lambda: status), sender=Mock())
  screen = Rect(0, 0, 2160, 1080)
  assert phone.split(screen) is not None
  phone.pressed.add(0)
  status["shown"] = False
  assert phone.split(screen) is None and phone.shown_at is None and not phone.pressed
  status["shown"] = True
  assert phone.split(screen) is not None


def test_hidden_phone_still_reports_an_active_session():
  from types import SimpleNamespace
  from openpilot.starpilot.system.phone_projection.daemon import build_status
  runner = SimpleNamespace(kind="carplay", status=lambda: {"state": "active", "message": "", "phone": "iPhone"}, problem=lambda: "", frames=lambda: 0)
  status = build_status(settings.Settings(enabled=True, show_screen=False), (960, 1080), {"carplay": runner}, runner)
  assert status["state"] == "active" and status["shown"] is False


def test_hidden_video_skips_the_decoder_and_restarts_from_a_keyframe():
  publisher = VideoPublisher({0: FakeDecoder.layout}, server_factory=FakeServer)
  asked = []
  from unittest.mock import Mock
  factory = Mock(side_effect=lambda *a, **k: FakeDecoder(*a))
  pipe = VideoPipe(publisher, 0, 4, 2, decoder_factory=factory, request_keyframe=lambda: asked.append(1),
                   log=lambda m: None, shown=False)
  try:
    pipe.config(b"\0\0\0\x01\x67s")
    pipe.submit(b"\0\0\0\x01\x65i")
    assert pipe.queue.empty() and pipe.pushed == 0 and not asked
    pipe.show(True)
    assert asked == [1]  # without waiting for a picture: a still phone screen sends none
    pipe.submit(b"\0\0\0\x01\x41p")
    assert pipe.pushed == 0
    pipe.submit(b"\0\0\0\x01\x65i")
    assert _wait(lambda: pipe.published == 1)
    pipe.show(True)
    assert asked == [1]
  finally:
    pipe.close()


def test_hiding_lifts_every_finger_and_drops_late_touches():
  from types import SimpleNamespace
  from openpilot.starpilot.system.phone_projection.daemon import route_touches
  sent, pictures = [], []
  runner = SimpleNamespace(touch=lambda touches: sent.extend(t.kind for t in touches), show_picture=pictures.append)
  down = Touch("down", 0, 0.5, 0.5)
  route_touches(runner, [down], shown=True, show=True)
  route_touches(runner, [down], shown=True, show=False)
  route_touches(runner, [down], shown=False, show=False)
  assert sent == ["down", "down", "cancel"] and pictures == [True, False, False]
