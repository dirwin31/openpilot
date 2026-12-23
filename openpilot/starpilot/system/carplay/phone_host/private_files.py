"""Reading, creating and replacing files that hold key material."""

import fcntl
import os
import secrets
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


class IdentityError(ValueError):
  """An identity is missing or unusable. The text is fixed and safe to show to the user."""


class DamagedError(IdentityError):
  """The file could be read, but its contents are no use."""


def read_bounded(path: Path, limit: int, what: str, *, make_private: bool = False) -> bytes:
  """Reads a regular file of at most limit bytes; what names it in errors, and FileNotFoundError passes through."""
  try:
    # Non-blocking, so that a FIFO left at this path cannot hang the caller.
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
  except FileNotFoundError:
    raise
  except OSError:
    raise IdentityError(f"The {what} cannot be opened.") from None
  try:
    mode = os.fstat(fd).st_mode
    if not stat.S_ISREG(mode):
      raise IdentityError(f"The {what} is not a regular file.")
    if make_private and stat.S_IMODE(mode) & 0o077:
      os.fchmod(fd, 0o600)
    with open(fd, "rb", closefd=False) as file:
      data = file.read(limit + 1)
  except OSError:
    raise IdentityError(f"The {what} cannot be read.") from None
  finally:
    os.close(fd)
  if len(data) > limit:
    raise DamagedError(f"The {what} is too large.")
  return data


@contextmanager
def locked_directory(directory: Path) -> Generator[None]:
  """Creates the directory if needed and keeps other users of this function out."""
  directory.mkdir(mode=0o700, parents=True, exist_ok=True)
  fd = os.open(directory, os.O_RDONLY | os.O_CLOEXEC)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    yield
    os.fsync(fd)  # makes renames and new names survive a power cut
  finally:
    os.close(fd)


def create_once(path: Path, data: bytes) -> bool:
  """Writes a complete 0600 file, or returns False if something is already there."""
  draft = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
  fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
  try:
    with open(fd, "wb") as file:
      file.write(data)
      file.flush()
      os.fsync(fd)
    # Unlike a rename, a hard link never replaces a file made by a program that ignores the lock.
    os.link(draft, path)
    return True
  except FileExistsError:
    return False
  finally:
    draft.unlink(missing_ok=True)
