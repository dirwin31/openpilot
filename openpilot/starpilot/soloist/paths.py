"""On-device layout for Spotify Soloist. Everything the feature owns lives under one root."""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ROOT = Path('/data/starpilot/soloist')
CONTROL_SOCKET = '/tmp/starpilot-spotify.sock'


@dataclass(frozen=True)
class Layout:
  root: Path

  @classmethod
  def default(cls) -> Layout:
    return cls(Path(os.environ.get('STARPILOT_SOLOIST_ROOT', DEFAULT_ROOT)))

  @property
  def releases(self) -> Path: return self.root / 'releases'
  @property
  def current(self) -> Path: return self.root / 'current'
  @property
  def previous(self) -> Path: return self.root / 'previous'
  @property
  def config(self) -> Path: return self.root / 'config.json'
  @property
  def enabled_flag(self) -> Path: return self.root / 'enabled'
  @property
  def api_key(self) -> Path: return self.root / 'secrets' / 'api_key'
  @property
  def state(self) -> Path: return self.root / 'state'
  @property
  def cache(self) -> Path: return self.root / 'cache'
  @property
  def imports(self) -> Path: return self.root / 'import'
  @property
  def backend(self) -> Path: return self.root / 'backend'
  @property
  def runtime(self) -> Path: return self.root / 'run'
  @property
  def status(self) -> Path: return self.root / 'run' / 'status.json'
  @property
  def log(self) -> Path: return self.root / 'run' / 'soloist.log'


def private_dir(path: Path) -> Path:
  path.mkdir(mode=0o700, parents=True, exist_ok=True)
  return path


def enabled(layout: Layout | None = None) -> bool:
  """Cheap manager predicate: one stat, no Params key, no JSON parsing."""
  return (layout or Layout.default()).enabled_flag.exists()


def projection_audio_requested(path: Path | None = None) -> bool:
  """Check the live projection audio request without blocking on a malformed file."""
  from openpilot.starpilot.system.phone_projection.audio import REQUEST_PATH
  try:
    fd = os.open(path or REQUEST_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
      if not stat.S_ISREG(os.fstat(fd).st_mode):
        return False
      raw = os.read(fd, 11)
    finally:
      os.close(fd)
    if len(raw) > 10 or not raw.isdigit():
      return False
    pid = int(raw)
    if pid <= 0:
      return False
  except OSError:
    return False
  try:
    os.kill(pid, 0)
    return True
  except PermissionError:
    return True
  except (OSError, OverflowError):
    return False


def music_requested(layout: Layout | None = None) -> bool:
  """Wi-Fi projection can use the music output independently of the Soloist switch."""
  return enabled(layout) or projection_audio_requested()
