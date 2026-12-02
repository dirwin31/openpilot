from threading import Event
from unittest.mock import Mock, patch

import numpy as np

from openpilot.starpilot.spot_monitor.dsp_shadow import VASMShadow


def test_shadow_drops_busy_samples_and_disables_on_worker_failure(tmp_path):
  started, release = Event(), Event()
  worker = Mock()

  def forward():
    started.set()
    if not release.wait(3):
      raise RuntimeError("test synchronization timed out")
    return np.array([[0.2, 0.7, 0.1]])

  worker.forward.side_effect = forward
  image = np.zeros((1, 3, 352, 352), np.float32)
  with patch("openpilot.starpilot.spot_monitor.dsp_shadow.ReplayNet", return_value=worker) as factory, \
       patch("openpilot.starpilot.spot_monitor.dsp_shadow.cloudlog") as log:
    shadow = VASMShadow(tmp_path)
    try:
      shadow.submit(image, "left", 0.95)
      assert started.wait(2)
      first = shadow.pending
      shadow.submit(image, "right", 0.2)
      assert shadow.pending is first
      release.set()
      first.result(timeout=2)
      assert log.event.call_args.kwargs["cpu_score"] == 0.95
      assert log.event.call_args.kwargs["dsp_score"] == 0.7
      worker.forward.side_effect = EOFError("worker exited")
      shadow.submit(image, "right", 0.1)
      shadow.pending.result(timeout=2)
      shadow.submit(image, "left", 0.4)
      assert shadow.failed and worker.forward.call_count == 2
      factory.assert_called_once()
      worker.close.assert_called_once()
    finally:
      release.set()
      shadow.close()
