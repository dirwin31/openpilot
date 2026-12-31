"""Navigation-aware models for Jetlink, which runs them unchanged once their inputs ride in the camera frame.

Each jetlink_nav_builds/<id>.json says how to make such a model from the published one: which bytes to copy and what to put
between them. The comma makes it while it downloads, so only the published model has to be hosted. Written by
tools/jetlink_nav/wrap.py.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request

from openpilot.starpilot.models.nav_models import NAV_INFO

BUILDS = Path(__file__).with_name("jetlink_nav_builds")
SHA = re.compile(r"[0-9a-f]{64}\Z")
PARTIAL = ".nav-"  # not a name Jetlink takes for a model of its own and deletes
SPARE_BYTES = 256 * 1024 * 1024
RETRIES = 5
BLOCK = 1 << 20
APPLE = ("ane-", "coreml-")  # Neural Engine, with or without the GPU, and GPU alone
WIRED = (1, 2)  # the JetlinkMode values over the cable; only then is what the server said on record


@dataclass(frozen=True)
class NavBuild:
  model_id: str
  name: str
  released: str
  source_url: str
  sha256: str
  size: int
  parts: tuple[tuple[int, int] | bytes, ...]  # (offset, length) in the published file, or bytes of its own


def read_build(path: Path) -> NavBuild:
  data = json.loads(path.read_text())
  parts = tuple(base64.b64decode(part) if isinstance(part, str) else (part[0], part[1]) for part in data["parts"])
  build = NavBuild(path.stem, data["name"], data["released"], data["source_url"], data["sha256"], data["size"], parts)
  end = 0
  for part in parts:
    if isinstance(part, tuple):
      if part[0] < end or part[1] <= 0:
        raise ValueError(f"{path.name} does not copy in order")
      end = part[0] + part[1]
  if (not SHA.match(build.sha256) or not build.source_url.startswith("https://") or
      sum(len(part) if isinstance(part, bytes) else part[1] for part in parts) != build.size):
    raise ValueError(f"{path.name} is not a navigation model build")
  return build


@functools.cache
def builds() -> dict[str, NavBuild]:
  """The builds by the hash of the model each makes."""
  return {build.sha256: build for build in map(read_build, sorted(BUILDS.glob("*.json"))) if build.model_id in NAV_INFO}


def ids() -> set[str]:
  """What the model manager calls them."""
  from openpilot.starpilot.models.jetlink_catalog import PREFIX
  return {PREFIX + sha[:16] for sha in builds()}


def picked(params) -> NavBuild | None:
  """The navigation model Jetlink is on and told to run, if it is one."""
  try:
    mode, pick = params.get("JetlinkMode"), params.get("JetlinkModel")
  except Exception:
    return None
  if type(mode) is not int or mode not in WIRED or not isinstance(pick, dict):
    return None
  sha256 = pick.get("sha256")
  return builds().get(sha256) if isinstance(sha256, str) else None


def server_runs_nav() -> bool:
  """Whether the server is of a kind to give the map: a Jetson or another NVIDIA GPU, or Apple's, by what it said when it
  was last joined. On Apple's processors these models were compared with the originals, map and all; on NVIDIA's they have
  yet to be, and on the others (Android, AMD, Intel) nobody has tried."""
  try:
    from jetlink.comma import gadget
    server = gadget.read_record(gadget.SERVER) or {}
    return bool(server.get("trt_version")) or str(server.get("device") or "").startswith(APPLE)
  except Exception:
    return False


def with_sizes(index: dict) -> dict:
  """Jetlink's model index, also giving these models' sizes, without which it does not run a model picked by its hash."""
  onnx = index.get("onnx")
  known = onnx if isinstance(onnx, dict) else {}
  return {**index, "onnx": {**known, **{sha: {"size": build.size} for sha, build in builds().items()}}}


def keep_sizes(root: Path) -> bool:
  """Put the sizes back in the comma's copy of the index: Jetlink replaces it whole. False without a copy."""
  from openpilot.starpilot.models.jetlink_catalog import MAX_INDEX, JetlinkCatalog
  from openpilot.starpilot.models.manager import save_if_changed
  index = JetlinkCatalog(root).index()
  if index is None:
    return False
  wanted = with_sizes(index)
  if wanted != index:
    save_if_changed(root / "jetlink" / "index.json", wanted, MAX_INDEX)
  return True


def _source(url: str, opener, check: Callable[[], None]):
  """read(offset, length) over the published file, blocks at a time and going forward, taking up a broken download."""
  response, at, failures = None, 0, 0

  def read(offset: int, length: int):
    nonlocal response, at, failures
    end = offset + length
    while offset < end:
      check()
      try:
        if response is None or at > offset or offset - at > BLOCK:
          if response is not None:
            response.close()
            response = None
          opened = opener(Request(url, headers={"Range": f"bytes={offset}-"}), timeout=30)
          if opened.status != 206 and offset:
            opened.close()
            raise ValueError("The model's server cannot resume a download")
          response, at = opened, offset
        while at < offset:
          skipped = response.read(offset - at)
          if not skipped:
            raise ConnectionError("The model download ended early")
          at += len(skipped)
        data = response.read(min(BLOCK, end - offset))
        if not data:
          raise ConnectionError("The model download ended early")
      except (OSError, HTTPException) as error:
        if response is not None:
          response.close()
          response = None
        failures += 1
        if failures > RETRIES:
          raise OSError(f"The model download failed: {error}") from error
        time.sleep(min(2 ** failures, 15))
        continue
      failures = 0
      at += len(data)
      offset += len(data)
      yield data

  def close():
    if response is not None:
      response.close()
  return read, close


def make(build: NavBuild, root: Path, opener, check: Callable[[], None], progress: Callable[[int], None]) -> Path:
  """Download the published model, turning it into Jetlink's as it comes, and leave it where Jetlink looks for a model
  to upload. `check` raises to stop; `progress` hears the bytes written."""
  folder = root / "jetlink"
  folder.mkdir(parents=True, exist_ok=True)
  destination = folder / f"{build.sha256[:16]}.onnx"
  for left in folder.glob(PARTIAL + "*"):
    left.unlink(missing_ok=True)
  if shutil.disk_usage(folder).free < build.size + SPARE_BYTES:
    raise ValueError("Not enough storage for this model")
  read, close = _source(build.source_url, opener, check)
  digest, written = hashlib.sha256(), 0
  fd, temp = tempfile.mkstemp(prefix=PARTIAL, dir=folder)
  try:
    with os.fdopen(fd, "wb") as out:
      for part in build.parts:
        for data in (part,) if isinstance(part, bytes) else read(*part):
          out.write(data)
          digest.update(data)
          written += len(data)
          progress(written)
      out.flush()
      os.fsync(out.fileno())
    if written != build.size or digest.hexdigest() != build.sha256:
      raise ValueError("Model checksum did not match; download discarded")
    check()
    os.replace(temp, destination)
  finally:
    close()
    Path(temp).unlink(missing_ok=True)
  return destination
