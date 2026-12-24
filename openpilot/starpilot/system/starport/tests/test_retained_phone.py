import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openpilot.starpilot.system.starport import retained_phone as rp
from openpilot.starpilot.system.starport.frame_source import FORMAT_NV12


def setup_phone():
  compositor = Mock(lock=threading.RLock(), video_count=1)
  compositor.refresh_phone.return_value = b"picture"
  readback = SimpleNamespace(compositor=compositor, lock=compositor.lock, broken=False, misses=0)
  request = SimpleNamespace(interval_us=33333)
  producer = Mock()
  producer.pending_request.return_value = request
  worker = rp.RetainedPhone(readback, producer, request)
  camera = Mock(stream_type=2, picture=True)
  camera.frame = SimpleNamespace(width=640, height=720, stride=640, uv_offset=640 * 720, fd=4)
  camera.client.recv.return_value = camera.frame
  camera.client.timestamp_eof = 1
  with worker.condition:
    assert worker.phone_layer(camera) is camera
    timestamp = worker.latch(camera)
    now = time.monotonic_ns()
    worker.retain(camera, timestamp, now, now)
  return worker, camera


def test_new_picture_refreshes_only_the_phone_and_does_not_advance_camera_time():
  worker, camera = setup_phone()
  camera.client.timestamp_eof = 2
  now = time.monotonic_ns()
  worker._refresh(camera.client, now)
  worker._refresh(camera.client, now + 1)
  worker.compositor.refresh_phone.assert_called_once_with(worker.snapshot, camera.frame)
  worker.producer.publish.assert_called_once_with(worker.request, b"picture", now, FORMAT_NV12, advance=False)
  assert worker.stats() == {"phone_only_frames": 1, "unique_phone_frames": 2, "phone_refresh_misses": 0,
                            "phone_stalls": 0, "phone_longest_ms": 0}
  assert worker.presentation_time(now - 1, now + 10) > now
  assert worker.fresh(now - 2 * rp.MAX_HOLD_NS)  # a slow road frame is still newer than the one on screen
  assert not worker.fresh(now - rp.MAX_SCENE_AGE_NS)
  assert worker.presentation_time(now - rp.MAX_HOLD_NS, now + 10) == now + 10


@pytest.mark.parametrize("change", ["layout", "demand", "replay", "failed", "expired"])
def test_invalid_refresh_is_never_published(change):
  worker, camera = setup_phone()
  camera.client.timestamp_eof = 2
  if change == "layout":
    camera.frame.stride += 128
  elif change == "demand":
    worker.producer.pending_request.return_value = None
  elif change == "replay":
    camera.client.timestamp_eof = 1
  elif change == "failed":
    worker.compositor.refresh_phone.return_value = None
  else:
    worker.hold_until = 0
  worker._refresh(camera.client, time.monotonic_ns())
  worker.producer.publish.assert_not_called()
  assert not worker.stop.is_set()
  assert (worker.resume_at > time.monotonic_ns()) == (change == "failed")


def test_skip_writeback_when_road_scene_is_about_to_expire(monkeypatch):
  worker, camera = setup_phone()
  camera.client.timestamp_eof = 2
  now = worker.hold_until - 1_000_000
  monkeypatch.setattr(rp, "time", SimpleNamespace(monotonic_ns=lambda: now))
  worker._refresh(camera.client, now)
  worker.compositor.refresh_phone.assert_not_called()
  worker.producer.publish.assert_not_called()
  assert worker.snapshot is None and worker.missed == 1


@pytest.mark.parametrize("change", ["none", "replaced", "stopped", "expired", "demand"])
def test_early_writeback_waits_and_rechecks_scene_before_publishing(monkeypatch, change):
  worker, camera = setup_phone()
  camera.client.timestamp_eof = 2
  target = worker.target()
  now = target - rp.WRITEBACK_LEAD_NS
  monkeypatch.setattr(rp, "time", SimpleNamespace(monotonic_ns=lambda: now))

  def wait(delay):
    nonlocal now
    worker.compositor.refresh_phone.assert_called_once()
    worker.producer.publish.assert_not_called()
    assert delay == rp.WRITEBACK_LEAD_NS / 1e9
    now = target
    if change == "replaced":
      worker.snapshot = object()
    elif change == "stopped":
      worker.stop.set()
    elif change == "expired":
      now = worker.hold_until
    elif change == "demand":
      worker.producer.pending_request.return_value = None

  monkeypatch.setattr(worker.condition, "wait", wait)
  with worker.condition:
    worker._refresh(camera.client, now, present_at=target)
  if change == "none":
    worker.producer.publish.assert_called_once_with(worker.request, b"picture", target, FORMAT_NV12, advance=False)
    assert worker.readback._last == b"picture"
  else:
    worker.producer.publish.assert_not_called()
    assert worker.last_phone == 1 and worker.last_extra == 0
    assert not hasattr(worker.readback, "_last")


def test_stream_change_and_software_fallback_discard_the_old_layers():
  worker, camera = setup_phone()
  camera.stream_type = 0
  assert worker.phone_layer(camera) is camera
  assert worker.snapshot is None
  worker.compositor.video_count = 0
  assert worker.phone_layer(camera) is None
  assert worker.latch(None) is None
  worker.readback.broken = True
  assert worker.latch(camera) is None


def test_worker_publishes_while_main_thread_is_busy_and_stops_before_teardown(monkeypatch):
  worker, camera = setup_phone()
  sent = threading.Event()
  worker.producer.publish.side_effect = lambda *args, **kwargs: sent.set() or True
  camera.client.timestamp_eof = 2
  monkeypatch.setattr(rp, "phone_client", lambda stream: camera.client)
  worker.hold_until = time.monotonic_ns() + 2_000_000_000
  worker.start()
  try:
    assert sent.wait(2)
  finally:
    worker.close()
  assert not worker.thread.is_alive()
  worker.producer.publish.assert_called_once()


def run_scenes(worker, camera, interval_ms, count, start):
  """Full frames every interval_ms, with a phone picture going out whenever target() allows one; returns how many did."""
  extras = 0
  for i in range(count):
    submitted = start + i * interval_ms * 1_000_000
    worker.retain(camera, i, submitted - 15_000_000, submitted)
    while (target := worker.target()) < submitted + interval_ms * 1_000_000:
      worker.last_extra = target
      worker.due = max(worker.due, target) + worker.interval
      extras += 1
  return extras


@pytest.mark.parametrize("interval_ms", [33, 50, 90, 200])
def test_phone_pictures_and_full_frames_together_stay_within_the_requested_rate(interval_ms):
  worker, camera = setup_phone()
  with worker.condition:
    extras = run_scenes(worker, camera, interval_ms, 100, worker.last_full + 1_000_000_000)
  budget = 100 * interval_ms * 1_000_000 / worker.interval
  assert 100 + extras <= max(100, budget) + 2
  assert extras >= 0.8 * (budget - 100)  # and the budget is used


def test_phone_leaves_room_for_the_expected_full_frame_and_goes_on_when_it_is_late():
  worker, camera = setup_phone()
  with worker.condition:
    run_scenes(worker, camera, 90, 30, worker.last_full + 1_000_000_000)
    submitted = worker.last_full
    next_frame = submitted + 90_000_000
    assert worker.expected < next_frame < worker.overdue < worker.hold_until == submitted - 15_000_000 + rp.MAX_SCENE_AGE_NS
    before, during, after = worker.expected - 1, next_frame, worker.overdue
    worker.last_extra, worker.due = submitted, submitted
    assert worker.target(before) < worker.expected
    assert worker.target(during) == worker.overdue
    assert worker.target(after) < worker.expected  # late: a new picture goes out at once
    assert worker.latch(camera) is not None and worker.snapshot is None  # the full frame takes over when it does come


def test_independent_cabin_update_keeps_road_and_phone_when_no_new_phone():
  worker, camera = setup_phone()
  worker.compositor.cabin_index = 2
  stream = Mock()
  drawn = SimpleNamespace(**vars(camera.frame), frame_id=11)
  late = SimpleNamespace(**vars(camera.frame), frame_id=12)
  stream.poll.return_value = late
  worker.cabin = Mock()
  worker.latch_cabin(stream, (drawn.frame_id, rp.geometry(drawn)))
  worker.compositor.replace_video.assert_called_once_with(worker.compositor.layers, 2, late)
  frame = SimpleNamespace(**vars(camera.frame), frame_id=13)
  worker.cabin.poll.return_value = frame
  worker.compositor.refresh_videos.return_value = b'updated'
  worker._refresh(camera.client, time.monotonic_ns())
  worker._refresh(camera.client, time.monotonic_ns())
  worker.compositor.refresh_videos.assert_called_once_with(worker.snapshot, {2: frame})
  worker.producer.publish.assert_called_once()
  assert worker.stats()['driver_refresh_frames'] == 1


def test_cabin_reconfiguration_drops_retained_scene():
  worker, camera = setup_phone()
  worker.cabin = Mock()
  worker.cabin_index = 2
  worker.cabin_shape = rp.geometry(camera.frame)
  frame = SimpleNamespace(**vars(camera.frame), frame_id=25)
  frame.height += 2
  worker.cabin.poll.return_value = frame
  worker._refresh(camera.client, time.monotonic_ns())
  assert worker.snapshot is None
  worker.producer.publish.assert_not_called()


def test_a_failed_refresh_rests_with_backoff_then_resumes():
  worker, camera = setup_phone()
  camera.client.timestamp_eof = 2
  worker.compositor.refresh_phone.return_value = None
  worker._refresh(camera.client, time.monotonic_ns())
  assert worker.snapshot is None and worker.failures == 1 and not worker.stop.is_set()
  first = worker.resume_at - time.monotonic_ns()
  assert 0 < first <= rp.RETRY_NS
  with worker.condition:
    worker.retain(camera, 3, worker.resume_at - 2, worker.resume_at - 1)
  assert worker.snapshot is None  # still resting: the full frames carry the phone
  with worker.condition:
    worker.retain(camera, 4, worker.resume_at, worker.resume_at)
  assert worker.snapshot is not None
  camera.client.timestamp_eof = 5
  worker.hold_until = time.monotonic_ns() + rp.MAX_HOLD_NS
  worker._refresh(camera.client, time.monotonic_ns())
  assert worker.failures == 2 and worker.resume_at - time.monotonic_ns() > rp.RETRY_NS  # failed again: a longer rest
  for _ in range(10):
    worker._suspend("again")
  assert worker.resume_at - time.monotonic_ns() <= rp.MAX_RETRY_NS
  worker.compositor.refresh_phone.return_value = b"picture"
  with worker.condition:
    worker.retain(camera, 6, worker.resume_at, worker.resume_at)
  camera.client.timestamp_eof = 7
  worker.hold_until = time.monotonic_ns() + rp.MAX_HOLD_NS
  worker._refresh(camera.client, time.monotonic_ns())
  assert worker.failures == 0
  worker.producer.publish.assert_called_once()


def test_worker_thread_survives_an_error_and_refreshes_again(monkeypatch):
  worker, camera = setup_phone()
  sent = threading.Event()
  worker.producer.publish.side_effect = lambda *args, **kwargs: sent.set() or True
  camera.client.timestamp_eof = 2
  clients = iter([RuntimeError("vipc gone")])

  def connect(stream):
    error = next(clients, None)
    if error is not None:
      raise error
    return camera.client

  monkeypatch.setattr(rp, "phone_client", connect)
  monkeypatch.setattr(rp, "RETRY_NS", 1)
  worker.hold_until = time.monotonic_ns() + 2_000_000_000
  worker.start()
  try:
    deadline = time.monotonic() + 2
    while worker.failures == 0 and time.monotonic() < deadline:
      time.sleep(0.01)
    assert worker.failures == 1 and worker.thread.is_alive()
    with worker.condition:
      now = time.monotonic_ns()
      worker.retain(camera, 3, now, now)
      worker.hold_until = now + 2_000_000_000
    camera.client.timestamp_eof = 4
    assert sent.wait(2)
  finally:
    worker.close()
  assert not worker.thread.is_alive()
