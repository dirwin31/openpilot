"""Background loopback Galaxy settings client for StarPort."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
import http.client
import json
import threading
import time
from urllib.parse import quote

from openpilot.starpilot.system.starport import projection_tools


LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 8082
MAX_RESPONSE_BYTES = 512 * 1024
REQUEST_TIMEOUT_S = 10.0
POLL_INTERVAL_S = 2.5
TOAST_DURATION_S = 2.4
WRITE_COMMANDS = frozenset(("commit_value", "reset_default", "confirm_pending", "set_mode", "save_layout"))
MODES = ("simple", "advanced")


@dataclass(frozen=True)
class SettingsSnapshot:
  status: str = "idle"
  manifest: dict | None = None
  page_id: str = ""
  page_data: dict | None = None
  settings_mode: str = "simple"
  parked: bool = False
  pending_confirm: dict | None = None
  toast: tuple[str, str, float] | None = None
  error: str = ""
  revision: int = 0


class LoopbackTransport:
  """Authenticated HTTP client for Galaxy on loopback."""

  def __init__(
    self,
    host: str = LOCAL_HOST,
    port: int = LOCAL_PORT,
    timeout: float = REQUEST_TIMEOUT_S,
  ):
    self.host = host
    self.port = port
    self.timeout = timeout
    self.origin = f"http://{host}:{port}"
    self._cookie = ""

  def _http(self, method: str, path: str, *, cookie: str = "", payload: dict | None = None) -> tuple[int, dict, str]:
    connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
    headers = {"Host": f"{self.host}:{self.port}"}
    if cookie:
      headers["Cookie"] = cookie
    body = None
    if payload is not None:
      headers["Content-Type"] = "application/json"
      headers["Origin"] = self.origin
      body = json.dumps(payload)
    try:
      connection.request(method, path, body=body, headers=headers)
      response = connection.getresponse()
      raw = response.read(MAX_RESPONSE_BYTES + 1)
      if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Galaxy response exceeds size limit")
      data = json.loads(raw) if raw else {}
      if not isinstance(data, dict):
        raise ValueError("Invalid Galaxy JSON response")
      set_cookie = response.getheader("Set-Cookie", "")
      session = set_cookie.split(";", 1)[0] if set_cookie else ""
      return response.status, data, session
    finally:
      connection.close()

  def _ensure_session(self, *, force: bool = False) -> str:
    if self._cookie and not force:
      return self._cookie
    status, data, session = self._http("GET", "/api/auth/session")
    if status != 200 or not data.get("authenticated") or not data.get("localAccess") or not session.startswith("galaxy_session="):
      self._cookie = ""
      raise PermissionError("Local Galaxy session is unavailable")
    self._cookie = session
    return self._cookie

  def request(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    cookie = self._ensure_session()
    status, data, new_cookie = self._http(method, path, cookie=cookie, payload=payload)
    if new_cookie.startswith("galaxy_session="):
      self._cookie = new_cookie
    if status == 401:
      cookie = self._ensure_session(force=True)
      status, data, new_cookie = self._http(method, path, cookie=cookie, payload=payload)
      if new_cookie.startswith("galaxy_session="):
        self._cookie = new_cookie
    return status, data


def _mode(value, fallback: str = "simple") -> str:
  return value if isinstance(value, str) and value in MODES else fallback


def _first_visible_page_id(manifest: dict | None, mode: str) -> str:
  if not manifest:
    return ""
  advanced = mode == "advanced"
  for section in manifest.get("sections", []):
    for page in section.get("pages", []):
      levels = page.get("levels") or ["simple"]
      if advanced or "simple" in levels:
        return str(page.get("id", ""))
  for section in manifest.get("sections", []):
    for page in section.get("pages", []):
      return str(page.get("id", ""))
  return ""


class ProjectionSettingsClient:
  """Background worker syncing Galaxy settings over loopback HTTP."""

  def __init__(
    self,
    *,
    transport=None,
    clock: Callable[[], float] = time.monotonic,
    poll_interval: float = POLL_INTERVAL_S,
    start_worker: bool = True,
  ):
    self._transport = transport if transport is not None else LoopbackTransport()
    self._clock = clock
    self._poll_interval = poll_interval
    self._lock = threading.Lock()
    self._cond = threading.Condition(self._lock)
    self._commands: deque[tuple[str, dict]] = deque()
    self._active = False
    self._closed = False
    self._busy_worker = False
    self._next_poll_at = 0.0
    self._desired_page_id = ""
    self._snapshot = SettingsSnapshot()
    self._thread: threading.Thread | None = None
    if start_worker:
      self._thread = threading.Thread(target=self._run, name="starport-settings-api", daemon=True)
      self._thread.start()

  def snapshot(self) -> SettingsSnapshot:
    with self._lock:
      snap = self._snapshot
      if snap.toast is not None and self._clock() >= snap.toast[2]:
        snap = replace(snap, toast=None, revision=snap.revision + 1)
        self._snapshot = snap
      return snap

  def _update_snapshot(self, **changes) -> SettingsSnapshot:
    snap = self._snapshot
    changes["revision"] = snap.revision + 1
    self._snapshot = replace(snap, **changes)
    return self._snapshot

  def _enqueue(self, kind: str, **payload) -> None:
    with self._cond:
      if self._closed:
        return
      self._commands.append((kind, payload))
      self._cond.notify_all()

  def activate(self) -> None:
    with self._cond:
      if self._closed:
        return
      self._active = True
      if self._snapshot.manifest is None or self._snapshot.status == "error":
        self._update_snapshot(status="loading", error="")
        self._commands.append(("refresh_hub", {}))
      elif self._snapshot.page_id:
        self._commands.append(("load_page", {"page_id": self._snapshot.page_id, "quiet": True}))
      self._next_poll_at = self._clock() + self._poll_interval
      self._cond.notify_all()

  def deactivate(self) -> None:
    with self._cond:
      self._active = False
      self._commands = deque(command for command in self._commands if command[0] in WRITE_COMMANDS)
      if self._snapshot.pending_confirm is not None or self._snapshot.toast is not None:
        self._update_snapshot(pending_confirm=None, toast=None)
      self._cond.notify_all()

  def load_page(self, page_id: str, *, quiet: bool = False) -> None:
    with self._cond:
      if self._closed:
        return
      self._desired_page_id = page_id
      if not quiet:
        keep = self._snapshot.page_data if self._snapshot.page_id == page_id else None
        self._update_snapshot(
          page_id=page_id,
          page_data=keep,
          status="loading" if keep is None else self._snapshot.status,
          error="",
          pending_confirm=None,
        )
      self._commands.append(("load_page", {"page_id": page_id, "quiet": quiet}))
      self._cond.notify_all()

  def commit_value(self, page_id: str, view_id: str, row_index: int, value, label: str = "") -> None:
    with self._cond:
      if self._closed:
        return
      self._update_snapshot(status="saving", error="")
      self._commands.append((
        "commit_value",
        {"page_id": page_id, "view_id": view_id, "row_index": row_index, "value": value, "label": label},
      ))
      self._cond.notify_all()

  def reset_default(self, page_id: str, view_id: str, row_index: int, label: str = "") -> None:
    with self._cond:
      if self._closed:
        return
      self._update_snapshot(status="saving", error="")
      self._commands.append((
        "reset_default",
        {"page_id": page_id, "view_id": view_id, "row_index": row_index, "label": label},
      ))
      self._cond.notify_all()

  def preview_confirm(self, page_id: str, view_id: str, row_index: int, direction: int = 0, label: str = "") -> None:
    with self._cond:
      if self._closed:
        return
      self._update_snapshot(status="saving", error="")
      self._commands.append((
        "preview_confirm",
        {"page_id": page_id, "view_id": view_id, "row_index": row_index, "direction": direction, "label": label},
      ))
      self._cond.notify_all()

  def confirm_pending(self) -> None:
    with self._cond:
      pending = self._snapshot.pending_confirm
      if self._closed or not pending:
        return
      self._update_snapshot(status="saving", pending_confirm=None, error="")
      self._commands.append(("confirm_pending", dict(pending)))
      self._cond.notify_all()

  def cancel_pending(self) -> None:
    with self._cond:
      if self._snapshot.pending_confirm is not None:
        self._update_snapshot(pending_confirm=None)
        self._cond.notify_all()

  def set_mode(self, mode: str) -> None:
    if mode not in MODES:
      return
    with self._cond:
      if self._closed:
        return
      self._update_snapshot(status="saving", error="")
      self._commands.append(("set_mode", {"mode": mode}))
      self._cond.notify_all()

  def save_layout(self, revision: str, document: dict, done: Callable[[bool, str], None]) -> None:
    """Save an arranged StarPort layout; done(saved, message) runs on the worker thread."""
    self._enqueue("save_layout", revision=revision, document=document, done=done)

  def preview_sound(self, key: str) -> None:
    self._enqueue("preview_sound", key=key)

  def retry(self) -> None:
    with self._cond:
      if self._closed:
        return
      self._update_snapshot(status="loading", error="")
      self._commands.append(("refresh_hub", {}))
      if self._snapshot.page_id:
        self._commands.append(("load_page", {"page_id": self._snapshot.page_id, "quiet": False}))
      self._cond.notify_all()

  def process_one(self) -> bool:
    """Run one queued command on the caller's thread."""
    with self._cond:
      if not self._commands:
        return False
      cmd, payload = self._commands.popleft()
      self._busy_worker = True
    try:
      self._handle(cmd, payload)
    finally:
      with self._cond:
        self._busy_worker = False
        self._cond.notify_all()
    return True

  def close(self) -> None:
    with self._cond:
      self._closed = True
      self._active = False
      self._commands.clear()
      self._cond.notify_all()
    if self._thread is not None:
      self._thread.join(timeout=1.5)

  def _run(self) -> None:
    while True:
      cmd = ""
      payload = {}
      with self._cond:
        while not self._closed:
          if self._commands:
            cmd, payload = self._commands.popleft()
            self._busy_worker = True
            break
          if self._active and self._snapshot.pending_confirm is None:
            now = self._clock()
            wait_s = self._next_poll_at - now
            if wait_s <= 0:
              self._next_poll_at = now + self._poll_interval
              if self._snapshot.manifest is None:
                cmd, payload = "refresh_hub", {}
                self._busy_worker = True
                break
              if self._snapshot.page_id:
                cmd, payload = "load_page", {"page_id": self._snapshot.page_id, "quiet": True}
                self._busy_worker = True
                break
            self._cond.wait(timeout=max(0.05, wait_s))
          else:
            self._cond.wait()
        if self._closed:
          return
      try:
        self._handle(cmd, payload)
      finally:
        with self._cond:
          self._busy_worker = False
          self._next_poll_at = self._clock() + self._poll_interval
          self._cond.notify_all()

  def _toast(self, message: str, tone: str = "ok") -> tuple[str, str, float]:
    return (message, tone, self._clock() + TOAST_DURATION_S)

  def _handle(self, cmd: str, payload: dict) -> None:
    try:
      if cmd == "refresh_hub":
        self._do_refresh_hub()
      elif cmd == "load_page":
        self._do_load_page(payload["page_id"], quiet=bool(payload.get("quiet", False)))
      elif cmd == "commit_value":
        self._do_commit_value(payload)
      elif cmd == "reset_default":
        self._do_reset_default(payload)
      elif cmd == "preview_confirm":
        self._do_preview_confirm(payload)
      elif cmd == "confirm_pending":
        self._do_confirm_pending(payload)
      elif cmd == "set_mode":
        self._do_set_mode(payload["mode"])
      elif cmd == "preview_sound":
        self._do_preview_sound(payload["key"])
      elif cmd == "save_layout":
        self._do_save_layout(payload)
    except PermissionError:
      with self._lock:
        self._update_snapshot(status="error", error="Local Galaxy authentication unavailable.")
    except (OSError, ValueError, RuntimeError, http.client.HTTPException):
      with self._lock:
        has_data = self._snapshot.manifest is not None
        self._update_snapshot(
          status="ready" if has_data else "error",
          error="" if has_data else "Galaxy is not reachable on localhost:8082.",
          toast=self._toast("Could not reach Galaxy", "error") if has_data else self._snapshot.toast,
        )

  def _do_refresh_hub(self) -> None:
    status, data = self._transport.request("GET", "/api/settings/pages/hub")
    if status != 200:
      with self._lock:
        self._update_snapshot(status="error", error=str(data.get("error") or "Galaxy settings unavailable."))
      return
    manifest = projection_tools.with_tools(data.get("manifest"))
    mode = _mode(data.get("settingsMode"))
    with self._lock:
      target_page = self._desired_page_id or self._snapshot.page_id or _first_visible_page_id(manifest, mode)
      self._desired_page_id = target_page
      self._update_snapshot(
        status="ready" if not target_page or self._snapshot.page_data is not None else "loading",
        manifest=manifest,
        page_id=target_page,
        settings_mode=mode,
        parked=bool(data.get("parked", False)),
        error="",
      )
    if target_page:
      self._do_load_page(target_page, quiet=False)

  def _do_load_page(self, page_id: str, *, quiet: bool) -> None:
    if projection_tools.is_tool_page(page_id):
      self._do_load_tool_page(page_id, quiet=quiet)
      return
    status, data = self._transport.request("GET", f"/api/settings/pages/{quote(page_id, safe='')}")
    if status != 200:
      with self._lock:
        if quiet and self._snapshot.page_data is not None:
          return
        self._update_snapshot(
          status="ready" if self._snapshot.manifest is not None else "error",
          error=str(data.get("error") or f"Could not load {page_id}"),
        )
      return
    with self._lock:
      if self._desired_page_id and self._desired_page_id != page_id:
        return
      self._update_snapshot(
        status="ready",
        page_id=page_id,
        page_data=data,
        settings_mode=_mode(data.get("settingsMode"), self._snapshot.settings_mode),
        parked=bool(data.get("parked", False)),
        error="",
      )

  def _do_load_tool_page(self, page_id: str, *, quiet: bool) -> None:
    tool = projection_tools.BY_PAGE[page_id]
    status, data = self._transport.request("GET", tool.path) if tool.read is None else \
      self._transport.request("POST", tool.path, tool.read)
    with self._lock:
      if self._desired_page_id and self._desired_page_id != page_id:
        return
      if status != 200 and quiet and self._snapshot.page_data is not None:
        return
      if status == 200:
        page_data = projection_tools.page(page_id, data, self._snapshot.parked)
      else:
        page_data = {"page": page_id, "view": page_id, "title": tool.title, "subtitle": tool.subtitle, "parked": self._snapshot.parked,
                     "rows": [projection_tools.readout(tool.title, str(data.get("error") or "Unavailable"))]}
      self._update_snapshot(status="ready", page_id=page_id, page_data=page_data, error="")

  def _do_commit_tool(self, payload: dict) -> None:
    page_id, label = payload["page_id"], payload.get("label") or "Setting"
    with self._lock:
      page_data = self._snapshot.page_data
    if not isinstance(page_data, dict) or page_data.get("page") != page_id:
      self._do_load_page(page_id, quiet=False)
      return
    try:
      path, body = projection_tools.write(page_data, payload["row_index"], payload["value"])
    except ValueError as error:
      with self._lock:
        self._update_snapshot(status="ready", toast=self._toast(str(error), "error"))
      return
    status, result = self._transport.request("POST", path, body)
    done = f"Saved {label} → {payload['value']}" if payload["value"] not in ("run", "confirm") else f"{label}: requested"
    toast = self._toast(done, "ok") if status == 200 else self._toast(str(result.get("error") or "Save failed"), "error")
    self._do_load_page(page_id, quiet=False)
    with self._lock:
      self._update_snapshot(status="ready", toast=toast)

  def _apply_confirm(self, page_id: str, intent_id: str, success_toast: str) -> None:
    status, result = self._transport.request(
      "POST",
      "/api/settings/confirm",
      {"intent": intent_id, "confirmed": True, "page": page_id},
    )
    if status == 409:
      with self._lock:
        self._update_snapshot(status="ready", toast=self._toast("Settings changed; refreshing", "error"))
      self._do_load_page(page_id, quiet=False)
      return
    if status != 200 or result.get("saved") is not True:
      with self._lock:
        self._update_snapshot(status="ready", toast=self._toast(str(result.get("error") or "Save failed"), "error"))
      return
    fresh_page = result.get("page")
    with self._lock:
      if self._desired_page_id not in ("", page_id):
        self._update_snapshot(status="ready", toast=self._toast(success_toast, "ok"))
        return
      if isinstance(fresh_page, dict) and fresh_page.get("page") == page_id:
        self._update_snapshot(
          status="ready",
          page_id=page_id,
          page_data=fresh_page,
          settings_mode=_mode(fresh_page.get("settingsMode"), self._snapshot.settings_mode),
          parked=bool(fresh_page.get("parked", self._snapshot.parked)),
          toast=self._toast(success_toast, "ok"),
          error="",
        )
        return
    self._do_load_page(page_id, quiet=False)
    with self._lock:
      self._update_snapshot(toast=self._toast(success_toast, "ok"))

  def _preview(self, path: str, page_id: str, body: dict, fallback_error: str) -> dict | None:
    status, preview = self._transport.request("POST", path, body)
    if status == 409:
      with self._lock:
        self._update_snapshot(status="ready", toast=self._toast("Refreshing stale page…", "error"))
      self._do_load_page(page_id, quiet=False)
      return None
    if status != 200 or not preview.get("intent"):
      with self._lock:
        self._update_snapshot(status="ready", toast=self._toast(str(preview.get("error") or fallback_error), "error"))
      return None
    return preview

  def _do_commit_value(self, payload: dict) -> None:
    page_id = payload["page_id"]
    if projection_tools.is_tool_page(page_id):
      self._do_commit_tool(payload)
      return
    body = {"view": payload["view_id"], "row": payload["row_index"], "value": payload["value"]}
    preview = self._preview("/api/settings/preview", page_id, body, "Cannot update setting")
    if preview is not None:
      label = payload.get("label") or "Setting"
      self._apply_confirm(page_id, str(preview["intent"]), f"Saved {label} → {preview.get('proposed', payload['value'])}")

  def _do_reset_default(self, payload: dict) -> None:
    page_id = payload["page_id"]
    body = {"view": payload["view_id"], "row": payload["row_index"]}
    preview = self._preview("/api/settings/reset-default", page_id, body, "Default unavailable")
    if preview is not None:
      self._apply_confirm(page_id, str(preview["intent"]), f"Reset {payload.get('label') or 'Setting'} to default")

  def _do_preview_confirm(self, payload: dict) -> None:
    page_id = payload["page_id"]
    if projection_tools.is_tool_page(page_id):
      with self._lock:
        rows = (self._snapshot.page_data or {}).get("rows") or []
        row = rows[payload["row_index"]] if 0 <= payload["row_index"] < len(rows) else {}
        if self._active and self._desired_page_id in ("", page_id) and row.get("confirm"):
          self._update_snapshot(status="ready", pending_confirm={
            "question": str(row.get("question") or "Are you sure?"), "proposed": "", "page": page_id,
            "row_label": payload.get("label") or "Action", "tool_row": payload["row_index"]})
        else:
          self._update_snapshot(status="ready")
      return
    body = {"view": payload["view_id"], "row": payload["row_index"], "direction": payload.get("direction", 0)}
    preview = self._preview("/api/settings/preview", page_id, body, "Action unavailable")
    if preview is None:
      return
    with self._lock:
      if not self._active or self._desired_page_id not in ("", page_id):
        self._update_snapshot(status="ready")
        return
      self._update_snapshot(
        status="ready",
        pending_confirm={
          "intent": str(preview["intent"]),
          "question": str(preview.get("question") or "Confirm this change?"),
          "proposed": str(preview.get("proposed", "")),
          "page": page_id,
          "row_label": payload.get("label") or "Action",
        },
      )

  def _do_confirm_pending(self, pending: dict) -> None:
    if "tool_row" in pending:
      self._do_commit_tool({"page_id": pending["page"], "row_index": pending["tool_row"], "value": "confirm",
                            "label": pending.get("row_label")})
      return
    self._apply_confirm(pending["page"], pending["intent"], f"Confirmed {pending.get('row_label', 'Action')}")

  def _do_set_mode(self, mode: str) -> None:
    status, data = self._transport.request("POST", "/api/settings/mode", {"mode": mode})
    if status == 200 and data.get("mode") in MODES:
      new_mode = data["mode"]
      with self._lock:
        self._update_snapshot(
          status="ready",
          settings_mode=new_mode,
          toast=self._toast(f"{new_mode.title()} mode", "ok"),
        )
    else:
      with self._lock:
        self._update_snapshot(status="ready", toast=self._toast("Could not switch mode", "error"))

  def _do_save_layout(self, payload: dict) -> None:
    done = payload["done"]
    try:
      status, result = self._transport.request("POST", "/api/starport/layout",
                                               {"revision": payload["revision"], "document": payload["document"]})
    except (OSError, ValueError, RuntimeError, http.client.HTTPException):
      done(False, "Could not reach Galaxy")
      return
    done(status == 200, "Layout saved" if status == 200 else str(result.get("error") or "Layout could not be saved"))

  def _do_preview_sound(self, key: str) -> None:
    status, data = self._transport.request("POST", "/api/sounds/preview", {"key": key})
    with self._lock:
      if status == 200:
        self._update_snapshot(toast=self._toast("Playing alert on comma…", "ok"))
      else:
        self._update_snapshot(toast=self._toast(str(data.get("error") or "Preview unavailable"), "error"))

