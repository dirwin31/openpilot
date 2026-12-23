"""RTSP/HTTP-style messages and the binary property lists they carry."""

import plistlib
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from .errors import ProtocolError, Refused

PLIST_TYPE = "application/x-apple-binary-plist"
PAIRING_TYPE = "application/pairing+tlv8"
OCTET_TYPE = "application/octet-stream"

MAX_HEAD = 16 * 1024
MAX_HEADERS = 64
MAX_BODY = 1024 * 1024
MAX_PLIST_DEPTH = 32
MAX_PLIST_NODES = 20_000

_REASONS = {
  200: "OK", 400: "Bad Request", 403: "Forbidden",
  455: "Method Not Valid in This State", 500: "Internal Server Error",
}
_VERSION = r"(?:RTSP|HTTP)/1\.[01]"
_REQUEST_LINE = re.compile(rf"([A-Z_]{{1,32}}) ([!-~]{{1,2048}}) ({_VERSION})")
_STATUS_LINE = re.compile(rf"({_VERSION}) ([1-5][0-9]{{2}})(?: .*)?")
_HEADER = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+):([^\x00-\x08\x0a-\x1f\x7f]*)")
_NUMBER = re.compile(r"[0-9]{1,10}")


@dataclass(frozen=True)
class Request:
  method: str
  target: str
  version: str
  headers: Mapping[str, str]
  body: bytes

  @property
  def action(self) -> str:
    """Last path segment; the target may be a bare path or an rtsp:// URL."""
    return self.target.partition("?")[0].rpartition("/")[2]


@dataclass(frozen=True)
class Response:
  version: str
  status: int
  headers: Mapping[str, str]
  body: bytes


class MessageParser:
  """Incremental parser. Accepts both directions because the event channel mixes them."""

  def __init__(self) -> None:
    self._buffer = bytearray()
    self._needed = 0  # size of the message being collected, once its head is known

  def feed(self, data: bytes) -> None:
    self._buffer += data

  def take_rest(self) -> bytes:
    """Remove and return the bytes that follow the last parsed message."""
    rest = bytes(self._buffer)
    self._buffer.clear()
    return rest

  def next(self) -> Request | Response | None:
    if len(self._buffer) < self._needed:
      return None
    end = self._buffer.find(b"\r\n\r\n", 0, MAX_HEAD + 4)
    if end < 0:
      if len(self._buffer) >= MAX_HEAD + 4:
        raise ProtocolError("message head too large")
      return None
    start_line, *lines = self._buffer[:end].decode("latin-1").split("\r\n")
    headers = _parse_headers(lines)
    length = _body_length(headers)
    body_start = end + 4
    self._needed = body_start + length
    if len(self._buffer) < self._needed:
      return None
    body = bytes(self._buffer[body_start:body_start + length])
    del self._buffer[:self._needed]
    self._needed = 0
    if match := _REQUEST_LINE.fullmatch(start_line):
      return Request(match[1], match[2], match[3], headers, body)
    if match := _STATUS_LINE.fullmatch(start_line):
      return Response(match[1], int(match[2]), headers, body)
    raise ProtocolError("bad start line")


def _parse_headers(lines: list[str]) -> dict[str, str]:
  if len(lines) > MAX_HEADERS:
    raise ProtocolError("too many headers")
  headers: dict[str, str] = {}
  for line in lines:
    match = _HEADER.fullmatch(line)
    if match is None:
      raise ProtocolError("bad header")
    name = match[1].lower()
    if name in headers and name in ("content-length", "cseq"):
      raise ProtocolError("conflicting headers")
    headers[name] = match[2].strip()
  if "transfer-encoding" in headers:
    raise ProtocolError("unsupported framing")
  if "cseq" in headers and not _NUMBER.fullmatch(headers["cseq"]):
    raise ProtocolError("bad sequence number")
  return headers


def _body_length(headers: Mapping[str, str]) -> int:
  text = headers.get("content-length", "0")
  if not _NUMBER.fullmatch(text) or int(text) > MAX_BODY:
    raise ProtocolError("bad content length")
  return int(text)


def _encode(start_line: str, headers: Mapping[str, str], body: bytes) -> bytes:
  lines = [start_line, *(f"{name}: {value}" for name, value in headers.items()), f"Content-Length: {len(body)}"]
  return "\r\n".join(lines).encode("latin-1") + b"\r\n\r\n" + body


def encode_reply(version: str, status: int, headers: Mapping[str, str], body: bytes = b"") -> bytes:
  return _encode(f"{version} {status} {_REASONS[status]}", headers, body)


def encode_request(method: str, target: str, headers: Mapping[str, str], body: bytes) -> bytes:
  return _encode(f"{method} {target} RTSP/1.0", headers, body)


def dump_plist(value: Mapping[str, Any]) -> bytes:
  return plistlib.dumps(value, fmt=plistlib.FMT_BINARY)


def load_plist(body: bytes) -> dict[str, Any]:
  try:
    value = plistlib.loads(body, fmt=plistlib.FMT_BINARY)
  except Exception:  # plistlib raises many unrelated types, RecursionError included, on hostile input
    raise Refused(400) from None
  _check_size(value)
  if not isinstance(value, dict):
    raise Refused(400)
  return value


def _check_size(root: object) -> None:
  # Binary plists can share or cycle references, so a tiny body may describe an endless tree.
  pending, visited = [(root, 0)], 0
  while pending:
    value, depth = pending.pop()
    visited += 1
    children: Collection[Any]
    if isinstance(value, dict):
      if not all(isinstance(key, str) for key in value):
        raise Refused(400)
      children = value.values()
    elif isinstance(value, list):
      children = value
    else:
      continue
    if depth >= MAX_PLIST_DEPTH or visited + len(pending) + len(children) > MAX_PLIST_NODES:
      raise Refused(400)
    pending.extend((child, depth + 1) for child in children)


def integer(source: Mapping[str, Any], key: str, low: int, high: int, missing: int | None = None) -> int:
  """A range-checked integer, required unless a value for its absence is given. bool never counts as one."""
  value = source.get(key, missing)
  if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
    raise Refused(400)
  return value
