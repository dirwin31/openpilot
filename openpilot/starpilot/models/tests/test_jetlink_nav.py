"""Navigation-aware models over Jetlink: the frame their inputs ride in, what a frame reports, and the model's delivery."""
import hashlib
import io
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from openpilot.starpilot.models import jetlink_nav, jetlink_nav_frame as layout
from openpilot.starpilot.models.jetlink_nav_warp import NavWarp, takes
from openpilot.starpilot.models.manager import ModelError, ModelManager
from openpilot.starpilot.navigation import nav_model_feed as feed

NOW = 10_000_000_000
IMAGE = np.arange(256 * 256, dtype=np.uint32).astype(np.uint8).reshape(256, 256)


def maneuver(command=10, distance=1.5):
  vector = np.zeros(layout.COMMANDS + 1, dtype=np.float32)
  vector[command], vector[-1] = 1, distance
  return vector


class Camera:
  sending = "from a test"

  def __init__(self):
    self.pixels = np.zeros(layout.CAMERA_BYTES, dtype=np.uint8)
    self.output = memoryview(self.pixels)

  def start(self, frame, big_frame, tfm, big_tfm):
    self.pending = frame

  def wait(self):
    self.pixels[:] = self.pending


def tail(warp):
  frame = np.frombuffer(warp.output, dtype=np.uint8)
  distance = float(np.dot(frame[layout.DISTANCE_AT:layout.VALID_AT], layout.DISTANCE_WEIGHTS))
  return frame[layout.MAP_AT:layout.COMMAND_AT], frame[layout.COMMAND_AT:layout.DISTANCE_AT], distance, frame[layout.VALID_AT]


def test_the_layout_matches_the_feed():
  assert feed.MAX_DISTANCE_M / 100 * layout.DISTANCE_STEPS < 0x10000
  assert takes(512, 300) and not takes(512, 256)


def test_the_warp_sends_what_it_was_given_for_one_frame_only():
  from jetlink.openpilot.interface import FrameWarp, conformance
  warp = NavWarp(Camera())
  assert conformance(warp, FrameWarp) == [] and len(warp.output) == layout.FRAME_BYTES
  warp.give(IMAGE, maneuver())
  warp.start(7, 0, None, None)
  warp.wait()
  image, commands, distance, valid = tail(warp)
  assert (np.frombuffer(warp.output, dtype=np.uint8)[:layout.CAMERA_BYTES] == 7).all()
  assert (image == IMAGE.reshape(-1)).all() and commands.nonzero()[0].tolist() == [10] and valid == 1 and warp.map_given
  assert distance == pytest.approx(1.5, abs=1 / layout.DISTANCE_STEPS)
  warp.start(8, 0, None, None)
  warp.wait()
  image, commands, distance, valid = tail(warp)
  assert not image.any() and not commands.any() and distance == 0 and valid == 0 and not warp.map_given


@pytest.mark.parametrize("distance", [0., .013, 19.99, 20., 1000.])
def test_distances_survive_the_frame(distance):
  frame = np.zeros(layout.FRAME_BYTES, dtype=np.uint8)
  layout.write_nav(frame, None, maneuver(distance=distance))
  sent = np.dot(frame[layout.DISTANCE_AT:layout.VALID_AT], layout.DISTANCE_WEIGHTS)
  assert sent == pytest.approx(min(distance, 0xFFFF / layout.DISTANCE_STEPS), abs=1 / layout.DISTANCE_STEPS)


class Sock:
  def __init__(self):
    self.packet = None

  def receive(self, non_blocking=False):
    packet, self.packet = self.packet, None
    return packet


class Notes(list):
  send = list.append


class Joining:
  """JoiningModelState as the feed sees it: reads follow whichever model is driving."""
  def __init__(self, big):
    self.big, self.driving = big, False

  def __getattr__(self, name):
    if name in ("big", "driving"):
      raise AttributeError(name)
    return getattr(self.big if self.driving else NS(npy={}), name)


def reported(notes):
  return [feed.APPLIED_HEADER.unpack(note)[1] for note in notes]


@pytest.fixture
def drive(monkeypatch):
  server = {"trt_version": "10.3.0"}
  from jetlink.comma import gadget
  monkeypatch.setattr(gadget, "read_record", lambda path: server if path == gadget.SERVER else None)
  warp, sock, notes = NavWarp(Camera()), Sock(), Notes()
  model = Joining(NS(warp=warp, client=object(), held=False, npy={}))
  feeding = feed.JetlinkFeed(sock, notes)

  def frame(at, image=IMAGE, desire=None, runs=True, held=False, after=None):
    """One modeld frame; `after` is what run() makes of who drives."""
    sock.packet = feed.encode(at, image, maneuver())
    desire = np.zeros(8, np.float32) if desire is None else desire
    feeding.fill(model, {}, desire, at)
    if model.driving and runs:
      warp.start(0, 0, None, None)
    model.big.held = held
    if after is not None:
      model.driving = after
    return desire
  return NS(model=model, feed=feeding, notes=notes, frame=frame, server=server)


def test_only_a_frame_the_nav_model_answered_counts_as_guided(drive):
  drive.frame(NOW)
  assert not drive.feed.map_given and drive.notes == []  # the small model
  drive.frame(NOW + 1, after=True)                       # hands over inside run(): nothing was given for it
  assert not drive.feed.map_given
  drive.frame(NOW + 2)
  assert drive.feed.map_given
  drive.frame(NOW + 3, runs=False, held=True)            # the outputs of the frame before
  assert drive.feed.map_given
  drive.frame(NOW + 4, after=False)                      # falls back inside run(): the small model answered it
  assert not drive.feed.map_given
  drive.frame(NOW + 5)
  drive.frame(NOW + 6)
  assert reported(drive.notes) == [True, True, False]


@pytest.mark.parametrize("server", [{"device": "ane-both-Apple_A18_Pro"}, {"device": "ane-Apple_M4"}, {"device": "coreml-Apple_M4"}])
def test_a_mac_and_an_iphone_are_given_the_map(drive, server):
  drive.model.driving = True
  drive.server.clear()
  drive.server.update(server)
  drive.frame(NOW)
  assert drive.feed.map_given


@pytest.mark.parametrize("server", [{}, {"device": "htp-SM8650", "backend": "ort"}])
def test_a_server_nobody_tried_is_not_given_the_map(drive, server):
  drive.model.driving = True
  drive.server.clear()
  drive.server.update(server)
  drive.frame(NOW)
  assert not drive.feed.map_given
  drive.server["trt_version"] = "10.3.0"
  drive.model.big.client = object()  # joined again, a Jetson now
  drive.frame(NOW + 1)
  assert drive.feed.map_given


def test_a_map_the_model_never_sent_is_not_sent_when_it_is_back(drive):
  drive.model.driving = True
  drive.frame(NOW, runs=False, after=False)
  drive.frame(NOW + 1)
  drive.frame(NOW + 2, after=True)  # joins inside run(), with the warp it had
  drive.model.big.warp.start(0, 0, None, None)
  assert not drive.feed.map_given and not tail(drive.model.big.warp)[0].any()


def test_a_held_first_frame_is_not_guided(drive):
  drive.model.driving = True
  drive.frame(NOW, held=True)
  assert not drive.feed.map_given


def test_a_turn_begins_again_when_the_map_goes(drive):
  drive.model.driving = True

  def turn():
    return np.array([0, 1, 0, 1, 0, 0, 0, 0], np.float32)

  assert drive.frame(NOW, desire=turn()).tolist() == turn().tolist()  # the model itself drops it, and the small one may need it
  assert drive.frame(NOW + 1, image=None, desire=turn()).tolist() == [0, 0, 0, 1, 0, 0, 0, 0]
  assert drive.frame(NOW + 2, image=None, desire=turn()).tolist() == turn().tolist()


def test_a_stale_map_is_not_sent(drive):
  drive.model.driving = True
  drive.frame(NOW)
  drive.feed.fill(drive.model, {}, np.zeros(8, np.float32), NOW + feed.MAP_AGE_NS + 1)
  drive.model.big.warp.start(0, 0, None, None)
  assert not drive.feed.map_given


def test_another_jetlink_model_is_left_alone(drive):
  drive.model.big, drive.model.driving = NS(warp=NS(output=b""), held=False, npy={}), True
  desire = np.ones(8, np.float32)
  drive.feed.fill(drive.model, {}, desire, NOW)
  assert desire.all() and not drive.feed.map_given and drive.notes == []


def test_open_for_a_model_that_joins_jetlink(monkeypatch):
  from jetlink.openpilot.joining import JoiningModelState
  from openpilot.cereal import messaging
  monkeypatch.setattr(messaging, "sub_sock", lambda endpoint, conflate: endpoint)
  monkeypatch.setattr(messaging, "pub_sock", lambda endpoint: endpoint)
  model = object.__new__(JoiningModelState)
  assert isinstance(feed.ModelFeed.open(NS(get_bool=lambda key: True), model), feed.JetlinkFeed)
  assert feed.ModelFeed.open(NS(get_bool=lambda key: False), model) is None


def fake_params(values) -> Any:
  return NS(get=values.get, get_bool=lambda key: bool(values.get(key)))


def a_build(source, url="https://example.com/n16.onnx"):
  made = b"head" + source[10:5000] + b"middle" + source[6000:]
  return made, jetlink_nav.NavBuild("n16-nav", "N16 Nav", "2026-10-15", url, hashlib.sha256(made).hexdigest(), len(made),
                                    (b"head", (10, 4990), b"middle", (6000, len(source) - 6000)))


class Server:
  """The published file, breaking off after `cut` bytes the first times it is asked."""
  def __init__(self, source, cuts=()):
    self.source, self.cuts, self.asked = source, list(cuts), []

  def __call__(self, request, timeout):
    start = int(request.get_header("Range").removeprefix("bytes=").removesuffix("-"))
    self.asked.append(start)
    body = self.source[start:]
    if self.cuts:
      body = body[:self.cuts.pop(0)]
    response = io.BytesIO(body)
    response.status = 206
    return response


@pytest.fixture
def root():
  with tempfile.TemporaryDirectory() as tmp:
    yield Path(tmp)


SOURCE = np.random.default_rng(0).integers(0, 256, 3 << 20, dtype=np.uint8).tobytes()


def test_the_shipped_builds_are_sound():
  found = {build.model_id: build for build in jetlink_nav.builds().values()}
  assert found.keys() == feed.NAV_MODELS
  for build in found.values():
    assert build.source_url.startswith("https://huggingface.co/") and build.size > 700 << 20


def test_make_resumes_and_verifies(root):
  made, build = a_build(SOURCE)
  server = Server(SOURCE, cuts=(2000, 1 << 20))
  path = jetlink_nav.make(build, root, server, lambda: None, lambda n: None, lambda seconds: None)
  assert path == root / "jetlink" / f"{build.sha256[:16]}.onnx" and path.read_bytes() == made
  assert server.asked == [10, 2010, 2010 + (1 << 20)]


@pytest.mark.parametrize("source", [SOURCE[:-1] + b"?", SOURCE[:-1]])
def test_a_wrong_download_leaves_nothing(root, source):
  _, build = a_build(SOURCE[:-1] + b"!")
  with pytest.raises((ValueError, OSError)):
    jetlink_nav.make(build, root, Server(source), lambda: None, lambda n: None, lambda seconds: None)
  assert list((root / "jetlink").iterdir()) == []


def test_a_dead_server_is_given_up_on(root):
  _, build = a_build(SOURCE)
  waits = []
  with pytest.raises(OSError, match="download failed"):
    jetlink_nav.make(build, root, Server(b""), lambda: None, lambda n: None, waits.append)
  assert waits == [2, 4, 8, 16, 16] and list((root / "jetlink").iterdir()) == []


def test_cancelling_during_a_retry_stops_the_download(root):
  _, build = a_build(SOURCE)
  cancelled, server = threading.Event(), Server(b"")

  def check():
    if cancelled.is_set():
      raise ModelError("cancelled")

  with pytest.raises(ModelError, match="cancelled"):
    jetlink_nav.make(build, root, server, check, lambda n: None, lambda seconds: cancelled.set())
  assert len(server.asked) == 1 and list((root / "jetlink").iterdir()) == []


def test_picked():
  sha = next(iter(jetlink_nav.builds()))
  build = jetlink_nav.picked(fake_params({"JetlinkMode": 1, "JetlinkModel": {"sha256": sha}}))
  assert build is not None and build.model_id in feed.NAV_MODELS
  for values in ({},
                 {"JetlinkMode": 0, "JetlinkModel": {"sha256": sha}}, {"JetlinkMode": 1},
                 {"JetlinkMode": 3, "JetlinkModel": {"sha256": sha}}, {"JetlinkMode": 1, "JetlinkModel": {"sha256": "a" * 64}}):
    assert jetlink_nav.picked(fake_params(values)) is None


def test_navmapd_runs_for_a_jetlink_pick():
  from openpilot.system.manager.process_config import nav_model
  sha = next(iter(jetlink_nav.builds()))
  on = {feed.PARAM: True, "JetlinkMode": 1, "JetlinkModel": {"sha256": sha}}
  car: Any = None
  assert nav_model(True, fake_params(on), car) and not nav_model(False, fake_params(on), car)
  assert not nav_model(True, fake_params({**on, feed.PARAM: False}), car) and not nav_model(True, fake_params({**on, "JetlinkMode": 0}), car)


REF, OTHER = "b" * 40, "c" * 64
INDEX = {"schema": 1, "models": [{"name": "Lebowski", "ref": REF, "oid": OTHER, "size": 9}], "refs": {}, "onnx": {OTHER: {"size": 9}}}


def test_jetlink_can_run_a_model_picked_by_hash(root):
  from jetlink.registry.index import parse_index
  assert not jetlink_nav.keep_sizes(root)
  path = root / "jetlink" / "index.json"
  path.parent.mkdir()
  path.write_text(json.dumps(INDEX))
  assert jetlink_nav.keep_sizes(root)
  index = parse_index(json.loads(path.read_text()))
  assert index.size(OTHER) == 9 and [m.name for m in index.models] == ["Lebowski"]
  for sha, build in jetlink_nav.builds().items():
    assert index.size(sha) == build.size
  written = path.stat().st_mtime_ns
  assert jetlink_nav.keep_sizes(root) and path.stat().st_mtime_ns == written


class Owner:
  def __init__(self):
    self.picked: dict | None = None
    self.built: str | None = None

  def snapshot(self):
    return {"mode": "usb", "supported": True, "chestnut": False}

  def chooses_big(self, view=None):
    return True

  def pick(self):
    return self.picked

  def built_sha256(self):
    return self.built

  def choose(self, sha256, name="", ref=None):
    self.picked = {"sha256": sha256, "displayName": name}


def test_choosing_one_makes_it_first(root):
  made, build = a_build(SOURCE)
  (root / "jetlink").mkdir()
  (root / "jetlink" / "index.json").write_text(json.dumps(INDEX))
  owner, nav, server = Owner(), [False], Server(SOURCE)
  manager = ModelManager(root=root, parked=lambda: True, gpu_present=lambda: False, jetlink=owner, opener=server, nav_enabled=lambda: nav[0])
  value = f"jetlink:{build.sha256[:16]}"
  with patch.object(jetlink_nav, "builds", lambda: {build.sha256: build}):
    assert value not in {m["value"] for m in manager.snapshot()["jetsonModels"]}
    with pytest.raises(ModelError, match="Experimental Navigation"):
      manager.action("active", {"profile": "big", "model": value})
    nav[0] = True
    row = next(m for m in manager.snapshot()["jetsonModels"] if m["value"] == value)
    assert row["navAware"] and row["navInfo"] and row["jetson"]["where"] == "download"
    manager.action("active", {"profile": "big", "model": value})
    worker = manager.worker
    assert worker is not None
    worker.join(30)
    assert not worker.is_alive() and manager.progress == "N16 Nav is ready for the Jetson"
    assert owner.picked == {"sha256": build.sha256, "displayName": "N16 Nav"}
    assert (root / "jetlink" / f"{build.sha256[:16]}.onnx").read_bytes() == made
    view = manager.snapshot()
    assert view["activeBigModel"] == value and not view["downloading"]
    # Built, and the comma's copy gone: chosen again without another download.
    (root / "jetlink" / f"{build.sha256[:16]}.onnx").unlink()
    owner.built, owner.picked = build.sha256, None
    manager.action("active", {"profile": "big", "model": value})
    assert owner.picked == {"sha256": build.sha256, "displayName": build.name} and len(server.asked) == 1
