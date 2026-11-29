"""Mirror each log report's files to the diagnostics service; the zip itself still only goes to Discord.

Files are content-addressed, so a repeat send only uploads what the service does not have yet, and a retry
with the same send ID resumes instead of creating a second report.
"""

from __future__ import annotations

import base64
import functools
import gzip
import hashlib
import io
import json
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

# Obfuscation only, like the built-in webhook.
_MASK = b"starport-diag"
_ENDPOINT = "".join(("GwAVAgNVXVteEAgTFxwGFVwUBhYRXg0ODxRdEhgbXw4CHQINBw",
                     "YCAABrFAkcGSBhLjooPj8WMzkkJzYBGQlfVTM8EEwGGCgCO1s="))
META_LIMIT = 200 * 1024
FILE_LIMIT = 64 << 20
MAX_FILES = 500
ATTEMPTS = 3
SESSIONS = 3
SUMMARY_KEYS = ("car_fingerprint", "head_unit", "setup", "handshake", "repo", "branch", "commit", "device")


def _session(report: dict) -> dict:
  return {**report, "errors": report.get("errors", [])[-10:], "ignored": report.get("ignored", [])[:5],
          "ended": report.get("ended", [])[-5:], "stages": report.get("stages", [])[-40:]}


def sessions(log_dir: Path | None = None, count: int = SESSIONS) -> list[dict]:
  from openpilot.starpilot.system.starport import compat_report
  out = []
  for path in compat_report.session_logs(log_dir)[:count]:
    try:
      out.append(_session(compat_report.summarize(compat_report.load_events(path))))
    except Exception:
      continue
  return out


def zip_files(data: bytes | None) -> list[tuple[str, bytes]]:
  """Every regular file in the zip, in archive order."""
  if not data:
    return []
  out = []
  try:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
      for item in archive.infolist():
        if item.is_dir() or item.file_size > FILE_LIMIT or len(out) >= MAX_FILES:
          continue
        out.append((item.filename[:300], archive.read(item)))
  except (zipfile.BadZipFile, OSError, ValueError, EOFError):
    return out
  return out


def build_info(kind: str, platform: str, note: str, summary: dict, *, delivered: bool, path: str, capture: str = "",
               session_reports: list[dict] | None = None, files: list[tuple[str, bytes]] | None = None,
               send_id: str | None = None) -> dict:
  from openpilot.starpilot.galaxy.starport_send import device_tag
  info = {"schema": 2, "send_id": send_id or uuid.uuid4().hex, "kind": kind, "platform": platform, "note": note[:300], "path": path,
          "delivered": bool(delivered), "device_tag": device_tag(summary),
          "sent_at": int(time.time()),  # noqa: TID251 shown as a wall-clock time
          "summary": {key: str(summary.get(key, ""))[:300] for key in SUMMARY_KEYS}, "capture": capture[:2000],
          "sessions": list(session_reports or []),
          "files": [{"name": name, "sha": hashlib.sha256(raw).hexdigest(), "size": len(raw)} for name, raw in files or []]}
  while info["sessions"] and len(json.dumps(info)) > META_LIMIT:
    info["sessions"].pop()
  return info


@functools.cache
def _endpoint() -> tuple[str, str]:
  data = base64.b64decode(_ENDPOINT)
  url, _, key = bytes(byte ^ _MASK[index % len(_MASK)] for index, byte in enumerate(data)).decode().partition("\n")
  return url, key


def _ok(response) -> bool:
  return getattr(response, "status_code", 0) in (200, 201, 204)


def upload(info: dict, files: list[tuple[str, bytes]], post=None, put=None, url: str | None = None) -> bool:
  """start, upload the files the service asks for, finish. Never raises."""
  try:
    default_url, key = _endpoint()
    url = url or default_url
    if post is None or put is None:
      import requests
      post, put = post or requests.post, put or requests.put
    headers = {"Content-Type": "application/json", "X-Key": key}
    response = post(f"{url}/start", data=json.dumps(info).encode(), headers=headers, allow_redirects=False, timeout=(5, 20))
    if not _ok(response):
      return False
    need = set(response.json().get("need") or [])
    by_sha = {hashlib.sha256(raw).hexdigest(): raw for _, raw in files}
    for sha in need:
      raw = by_sha.get(sha)
      if raw is None:
        continue
      response = put(f"{url}/file/{sha}", data=gzip.compress(raw, 6),
                     headers={"Content-Type": "application/gzip", "X-Key": key}, allow_redirects=False, timeout=(5, 120))
      if not _ok(response):
        return False
    response = post(f"{url}/finish", data=json.dumps({"send_id": info["send_id"]}).encode(), headers=headers,
                    allow_redirects=False, timeout=(5, 20))
    return _ok(response)
  except Exception:
    return False


class InfoReporter:
  """Builds and sends the report on its own daemon thread so a slow service never delays a log send."""

  def __init__(self, log_dir: Path | None = None, *, summary: Callable[[], dict] | None = None, post=None, put=None,
               url: str | None = None, spawn: Callable[[Callable[[], None]], None] | None = None,
               wait: Callable[[float], None] = time.sleep):
    self._log_dir, self._summary, self._post, self._put, self._url, self._wait = log_dir, summary, post, put, url, wait
    self._spawn = spawn or (lambda target: threading.Thread(target=target, name="starport_info", daemon=True).start())

  def __call__(self, kind: str, platform: str, note: str, *, delivered: bool, path: str, capture: str = "",
               summary: dict | None = None, data: bytes | None = None) -> None:
    def run() -> None:
      try:
        if summary is not None:
          info_summary = summary
        elif self._summary is not None:
          info_summary = self._summary()
        else:
          from openpilot.starpilot.galaxy.starport_send import device_summary
          info_summary = device_summary(self._log_dir)
        files = zip_files(data)
        info = build_info(kind, platform, note, info_summary, delivered=delivered, path=path, capture=capture,
                          session_reports=sessions(self._log_dir) if kind == "starport" else [], files=files)
        for attempt in range(ATTEMPTS):
          if upload(info, files, self._post, self._put, self._url):
            return
          if attempt + 1 < ATTEMPTS:
            self._wait(30 * (attempt + 1))
      except Exception:
        pass
    try:
      self._spawn(run)
    except Exception:
      pass
