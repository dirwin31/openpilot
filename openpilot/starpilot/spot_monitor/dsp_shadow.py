"""Compare DSP and CPU on the same driving crops without delaying V-ASM warnings."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.spot_monitor.inference import _score, needs_cpu_confirmation
from openpilot.starpilot.vision_dsp import ReplayNet

DLC_SHA256 = "65e96af30bd6564da3b9d313310ffc908d195e63610d22b7311b955104d73fb3"


class VASMShadow:
  def __init__(self, directory: Path):
    self.directory = directory
    self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vasm-shadow")
    self.pending = None
    self.worker = None
    self.failed = False

  def submit(self, blob, side, cpu_score, frame_id=None, source_mono_ns=None):
    if self.failed or (self.pending is not None and not self.pending.done()):
      return
    try:
      self.pending = self.executor.submit(self._compare, blob, side, cpu_score, frame_id, source_mono_ns)
    except RuntimeError:
      self.failed = True
      cloudlog.exception("Could not start V-ASM DSP shadow thread")

  def _compare(self, blob, side, cpu_score, frame_id, source_mono_ns):
    try:
      if self.worker is None:
        self.worker = ReplayNet(self.directory / "vision_runner", self.directory / "v_asm_axis.dlc", DLC_SHA256,
                                (1, 3, 352, 352), {"output0": (1, 3)}, vasm_shadow=True)
      start = perf_counter()
      score = _score(self.worker, blob)
      cloudlog.event("vasm.dsp_shadow", side=side, frame_id=frame_id, source_mono_ns=source_mono_ns, cpu_score=cpu_score, dsp_score=score,
                     confirmation=needs_cpu_confirmation(score, (0.05, 0.99)), dsp_ms=1000 * (perf_counter() - start))
    except Exception:
      self.failed = True
      cloudlog.exception("V-ASM DSP shadow unavailable")
      if self.worker is not None:
        self.worker.close()
        self.worker = None

  def close(self):
    self.executor.shutdown(wait=True, cancel_futures=True)
    if self.worker is not None:
      self.worker.close()
