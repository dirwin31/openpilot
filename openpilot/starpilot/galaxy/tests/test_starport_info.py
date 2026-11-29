import gzip
import hashlib
import io
import json
import time
import zipfile
import unittest
from unittest import mock

from openpilot.starpilot.galaxy import starport_info
from openpilot.starpilot.galaxy.log_relay_stage import LogRelayStager
from openpilot.starpilot.galaxy.starport_send import SendRejected, StarPortLogSender

SUMMARY = {"device_id": "abcdef0123456789", "car_fingerprint": "TOYOTA_RAV4_TSS2", "head_unit": "Toyota Entune",
           "setup": "built-in", "handshake": "standard (worked)", "repo": "StarPilotHQ/StarPilot", "branch": "testing", "commit": "54fa1a1875"}
CLAIM = "https://starpilot-log-relay.nathan-g-hubbard.workers.dev/report/galaxy/claim/" + "a" * 64


def wait(job, state):
  for _ in range(200):
    if job.status()["state"] == state:
      return
    time.sleep(0.01)
  raise AssertionError(job.status())


class TestBuildInfo(unittest.TestCase):
  def test_hides_the_dongle_id(self):
    info = starport_info.build_info("starport", "android", "no video", SUMMARY, delivered=True, path="webhook")
    body = json.dumps(info)
    self.assertNotIn(SUMMARY["device_id"], body)
    self.assertEqual(len(info["device_tag"]), 8)
    self.assertEqual(info["summary"]["car_fingerprint"], "TOYOTA_RAV4_TSS2")

  def test_drops_sessions_to_fit_the_limit(self):
    big = [{"errors": [], "outcome": "x" * 90000} for _ in range(3)]
    info = starport_info.build_info("starport", "android", "n", SUMMARY, delivered=True, path="webhook", session_reports=big)
    self.assertLessEqual(len(json.dumps(info)), starport_info.META_LIMIT)
    self.assertLess(len(info["sessions"]), 3)


def make_zip(files):
  out = io.BytesIO()
  with zipfile.ZipFile(out, "w") as archive:
    for name, raw in files.items():
      archive.writestr(name, raw)
  return out.getvalue()


class FakeDashboard:
  """Remembers stored files by hash, like the Worker, and records each call."""

  def __init__(self, fail_file=False):
    self.blobs, self.reports, self.calls, self.fail_file = {}, {}, [], fail_file

  def post(self, url, data, headers, **_):
    body = json.loads(data)
    self.calls.append(url.rsplit("/", 1)[1])
    assert headers["X-Key"] == starport_info._endpoint()[1]
    if url.endswith("/start"):
      self.reports.setdefault(body["send_id"], body)
      return mock.Mock(status_code=200, json=lambda: {"need": [f["sha"] for f in body["files"] if f["sha"] not in self.blobs]})
    return mock.Mock(status_code=200)

  def put(self, url, data, **_):
    self.calls.append("file")
    if self.fail_file:
      self.fail_file = False
      return mock.Mock(status_code=500)
    raw = gzip.decompress(data)
    self.blobs[hashlib.sha256(raw).hexdigest()] = raw
    return mock.Mock(status_code=201)


class TestUpload(unittest.TestCase):
  def test_sends_every_file_in_the_zip(self):
    files = {"REPORT.txt": b"report", "logs/session.jsonl": b"{}\n" * 100, "system/dmesg.txt": b"kernel"}
    dash = FakeDashboard()
    reporter = starport_info.InfoReporter(summary=lambda: SUMMARY, post=dash.post, put=dash.put, spawn=lambda target: target())
    reporter("starport", "android", "no video", delivered=True, path="webhook", data=make_zip(files))
    self.assertEqual(sorted(dash.blobs.values()), sorted(files.values()))
    sent = next(iter(dash.reports.values()))
    self.assertEqual(sorted(f["name"] for f in sent["files"]), sorted(files))
    self.assertEqual(dash.calls[-1], "finish")

  def test_repeat_send_only_uploads_new_files(self):
    dash = FakeDashboard()
    reporter = starport_info.InfoReporter(summary=lambda: SUMMARY, post=dash.post, put=dash.put, spawn=lambda target: target())
    reporter("starport", "android", "first", delivered=True, path="webhook", data=make_zip({"a.txt": b"a", "b.txt": b"b"}))
    dash.calls.clear()
    reporter("starport", "android", "again", delivered=True, path="webhook", data=make_zip({"a.txt": b"a", "b.txt": b"b2"}))
    self.assertEqual(dash.calls.count("file"), 1)
    self.assertEqual(len(dash.reports), 2)

  def test_retry_reuses_the_send_id(self):
    dash = FakeDashboard(fail_file=True)
    waits = []
    reporter = starport_info.InfoReporter(summary=lambda: SUMMARY, post=dash.post, put=dash.put, spawn=lambda target: target(), wait=waits.append)
    reporter("connection", "ios", "[iPhone] drops", delivered=True, path="relay", data=make_zip({"connection-logs.txt": b"Bluetooth bridge: up"}))
    self.assertEqual(len(dash.reports), 1)
    self.assertEqual(len(waits), 1)
    self.assertEqual(list(dash.blobs.values()), [b"Bluetooth bridge: up"])

  def test_upload_never_raises(self):
    info = starport_info.build_info("starport", "android", "n", SUMMARY, delivered=True, path="webhook")
    self.assertFalse(starport_info.upload(info, [], post=mock.Mock(side_effect=TimeoutError()), put=mock.Mock()))

  def test_bad_zip_still_sends_the_summary(self):
    self.assertEqual(starport_info.zip_files(b"not a zip"), [])


class TestSendersReportInfo(unittest.TestCase):
  def test_webhook_send_reports_and_survives_a_failing_reporter(self):
    info = mock.Mock(side_effect=RuntimeError("down"))
    job = StarPortLogSender(lambda **_: ("logs.zip", b"zip"), sender=mock.Mock(return_value=None), summary=lambda: SUMMARY,
                            url=lambda: "https://discord.test/webhook", official=lambda: True, info=info)
    job.start("car screen black")
    wait(job, "sent")
    self.assertTrue(info.call_args.kwargs["delivered"])
    self.assertEqual(info.call_args.kwargs["data"], b"zip")

  def test_webhook_failure_reports_not_delivered(self):
    info = mock.Mock()
    job = StarPortLogSender(lambda **_: ("logs.zip", b"zip"), sender=mock.Mock(side_effect=SendRejected("no")), summary=lambda: SUMMARY,
                            url=lambda: "https://discord.test/webhook", official=lambda: True, info=info)
    job.start("car screen black")
    wait(job, "failed")
    self.assertFalse(info.call_args.kwargs["delivered"])

  def test_relay_stage_reports_and_survives_a_failing_reporter(self):
    info = mock.Mock(side_effect=RuntimeError("down"))
    response = mock.Mock(status_code=200, json=lambda: {"claimUrl": CLAIM})
    stager = LogRelayStager(lambda **_: ("s.zip", b"zip"), lambda: b"c", lambda: b"k", post=mock.Mock(return_value=response), info=info)
    stager.start({"kind": "connection", "phone": "android", "note": "drops"})
    wait(stager, "ready")
    self.assertEqual(info.call_args.args[:2], ("connection", "android"))
    self.assertTrue(info.call_args.kwargs["delivered"])


if __name__ == "__main__":
  unittest.main()
