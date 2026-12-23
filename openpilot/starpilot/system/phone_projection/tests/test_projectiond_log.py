"""projectiond keeps its log lines on disk, and the StarPort log bundle carries them with the newest phone sessions."""
import io
import zipfile

from openpilot.starpilot.system.phone_projection import daemon
from openpilot.starpilot.system.starport import compat_report


def test_log_lines_are_appended_and_rotated(tmp_path):
  path = tmp_path / "logs" / "projectiond.log"
  daemon.append_log("android: waiting_projection", path, rotate_bytes=40)
  daemon.append_log("android: connecting Connecting to moto g", path, rotate_bytes=40)
  daemon.append_log("android: active", path, rotate_bytes=40)
  assert path.read_text() == "android: active\n"
  assert path.with_name("projectiond.1.log").read_text() == "android: waiting_projection\nandroid: connecting Connecting to moto g\n"


def test_unwritable_log_never_raises(tmp_path):
  blocker = tmp_path / "logs"
  blocker.write_text("not a directory")
  daemon.append_log("carplay: active", blocker / "projectiond.log")


def test_bundle_carries_projectiond_log_settings_and_newest_phone_sessions(tmp_path):
  root = tmp_path / "phone_projection"
  logs = root / "logs"
  logs.mkdir(parents=True)
  (root / "settings.json").write_text('{"enabled": true, "android": "AA:BB:CC:00:00:01"}')
  (logs / "projectiond.log").write_text("2026-12-04T06:10:00-0800 android: waiting_projection on AA:BB:CC:00:00:01\n")
  names = ["carplay-20261201-165923.jsonl", "android-20261203-152929.jsonl", "carplay-20261204-061038.jsonl",
           "carplay-20261204-061211.jsonl"]
  for name in names:
    (logs / name).write_text('{"event": "session_start"}\n')
  (logs / "notes.txt").write_text("not a projection log")
  data = compat_report.bundle(tmp_path / "starport", tmp_path / "config.json", snapshot=None, phone_log_dir=logs)
  with zipfile.ZipFile(io.BytesIO(data)) as archive:
    kept = sorted(name for name in archive.namelist() if name.startswith("phone_projection/"))
    log = archive.read("phone_projection/projectiond.log").decode()
    settings = archive.read("phone_projection/settings.json").decode()
  assert kept == ["phone_projection/android-20261203-152929.jsonl", "phone_projection/carplay-20261204-061038.jsonl",
                  "phone_projection/carplay-20261204-061211.jsonl", "phone_projection/projectiond.log",
                  "phone_projection/settings.json"]
  assert "AA:BB:CC:00:00:01" not in log + settings
  assert "waiting_projection" in log


def test_a_failed_phone_send_is_logged_and_never_raises(monkeypatch):
  # 2026-12-16: the phone dropped Android Auto mid-drive and a touch sent to the closing session killed projectiond
  lines = []
  monkeypatch.setattr(daemon, "log", lines.append)

  def send(touches):
    raise BrokenPipeError(32, "Broken pipe")

  daemon.forward_input(send, ["down"])
  assert lines == ["phone input not sent: BrokenPipeError: [Errno 32] Broken pipe"]
