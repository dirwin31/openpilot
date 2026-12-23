"""The file of paired phones: a JSON object of identifier to Ed25519 public key in hex."""

import json
import logging
import os
import re
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from openpilot.starpilot.system.carplay.phone_host.private_files import DamagedError, IdentityError, locked_directory, read_bounded

from .errors import StoreError
from .identity import MAX_IDENTIFIER
from .primitives import KEY_SIZE

MAX_FILE_SIZE = 1 << 20
MAX_PHONES = 256
_HEX_KEY = re.compile(rf"[0-9a-fA-F]{{{2 * KEY_SIZE}}}")

logger = logging.getLogger(__name__)


def _usable_identifier(identifier: str) -> bool:
  try:
    return 0 < len(identifier.encode()) <= MAX_IDENTIFIER
  except UnicodeEncodeError:  # JSON can spell lone surrogates, which no phone can send.
    return False


def _parse(raw: bytes) -> dict[str, bytes] | None:
  """The usable entries, or None when the file as a whole makes no sense."""
  try:
    content = json.loads(raw)
  except (ValueError, RecursionError):
    return None
  if not isinstance(content, dict):
    return None
  return {
    identifier: bytes.fromhex(key)
    for identifier, key in content.items()
    if _usable_identifier(identifier) and isinstance(key, str) and _HEX_KEY.fullmatch(key)
  }


class PairedPhones:
  """Every call goes to the file, so processes agree; bad entries are skipped and a senseless file is moved aside by the next save."""

  def __init__(self, path: str | os.PathLike[str]) -> None:
    self._path = Path(path)

  def get(self, identifier: str) -> bytes | None:
    return (self._read() or {}).get(identifier)

  def identifiers(self) -> list[str]:
    return list(self._read() or {})

  def add(self, identifier: str, public_key: bytes) -> None:
    """Save a phone. A phone that pairs again replaces its old key."""
    if len(public_key) != KEY_SIZE:
      raise ValueError("an Ed25519 public key is 32 bytes")
    if not _usable_identifier(identifier):
      raise ValueError(f"a phone identifier is 1 to {MAX_IDENTIFIER} bytes of UTF-8")
    with self._exclusive():
      stored = self._read()
      phones = stored or {}
      if phones.get(identifier) == public_key:
        return
      # Anyone in range can pair, so growth is capped. Refusing keeps the existing phones working.
      if identifier not in phones and len(phones) >= MAX_PHONES:
        raise StoreError("too many paired phones")
      if stored is None:
        self._set_aside()
      self._replace(phones | {identifier: public_key})

  def remove(self, identifier: str) -> bool:
    """Forget a phone. Returns whether it was known."""
    with self._exclusive():
      phones = self._read() or {}
      if phones.pop(identifier, None) is None:
        return False
      self._replace(phones)
      return True

  def _read(self) -> dict[str, bytes] | None:
    """The stored phones, or None for a file that makes no sense."""
    try:
      return _parse(read_bounded(self._path, MAX_FILE_SIZE, "paired-phone file"))
    except FileNotFoundError:
      return {}
    except DamagedError:
      return None
    except IdentityError:
      raise StoreError("paired-phone file cannot be read") from None

  def _set_aside(self) -> None:
    # Restricted before the move, so the kept copy is never readable by others.
    self._path.chmod(0o600)
    os.replace(self._path, self._path.with_name(f"{self._path.name}.damaged"))
    logger.warning("paired-phone file was damaged and has been moved aside")

  @contextmanager
  def _exclusive(self) -> Generator[None]:
    """Serialize writers; the directory is locked because the file changes inode on every replacement."""
    try:
      with locked_directory(self._path.parent):
        yield
    except OSError:
      raise StoreError("paired-phone file cannot be written") from None

  def _replace(self, phones: dict[str, bytes]) -> None:
    text = json.dumps({identifier: key.hex() for identifier, key in phones.items()}, indent=2)
    # mkstemp creates the file with mode 0600.
    descriptor, temporary = tempfile.mkstemp(prefix=f".{self._path.name}.", dir=self._path.parent)
    try:
      with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
      os.replace(temporary, self._path)
    except BaseException:
      os.unlink(temporary)
      raise
