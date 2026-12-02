"""Measure conditional OpenCV confirmation of DSP V-ASM scores on recorded crops."""

import argparse
import json
import resource
import time
from pathlib import Path

import numpy as np

from openpilot.starpilot.spot_monitor.inference import DEFAULT_MODEL_PATH, VASMInference, _score, needs_cpu_confirmation, state_confirmation_range
from openpilot.starpilot.spot_monitor.policy import WarningPolicy
from replay_net import ReplayNet


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("runner", type=Path)
  parser.add_argument("model", type=Path)
  parser.add_argument("sha256")
  parser.add_argument("reference", type=Path)
  parser.add_argument("output", type=Path)
  parser.add_argument("--low", type=float, default=0.05)
  parser.add_argument("--high", type=float, default=0.99)
  parser.add_argument("--state-aware", action="store_true", help="use the driving range for each warning state")
  args = parser.parse_args()
  if not 0 <= args.low < args.high <= 1:
    parser.error("Expected 0 <= low < high <= 1")
  trace = json.loads(args.reference.read_text())
  model = VASMInference(DEFAULT_MODEL_PATH)
  if not model.load():
    raise RuntimeError(model.last_error)
  worker = ReplayNet(args.runner.resolve(), args.model.resolve(), args.sha256, (1, 3, 352, 352), {"output0": (1, 3)})
  rows = []
  child_start = resource.getrusage(resource.RUSAGE_CHILDREN)
  host_cpu = baseline_cpu = 0.0
  segment = None
  try:
    for row in trace["rows"]:
      if Path("/data/params/d/IsOffroad").read_bytes() != b"1":
        raise RuntimeError("Device went onroad")
      if row["seg"] != segment:
        segment = row["seg"]
        policy = WarningPolicy(threshold=trace["confidence"], smooth_seconds=trace["smooth"])
      blob = np.fromfile(args.reference.parent / row["name"], "<f4").reshape(1, 352, 352, 3).transpose(0, 3, 1, 2)
      start = time.perf_counter()
      host_start = time.process_time()
      dsp_score = _score(worker, blob)
      band = state_confirmation_range(policy.active[row["side"]], trace["confidence"]) if args.state_aware else (args.low, args.high)
      confirm = needs_cpu_confirmation(dsp_score, band)
      score = _score(model.net, blob) if confirm else dsp_score
      elapsed = time.perf_counter() - start
      host_cpu += time.process_time() - host_start
      baseline_start = time.process_time()
      original = _score(model.net, blob)
      baseline_cpu += time.process_time() - baseline_start
      if abs(original - row["scores"][1]) > 1e-5:
        raise ValueError(f"Reference mismatch on {row['name']}")
      state = policy.update(row["side"], [1 - score, score, 0.0], now=row["now"], dt=row["dt"])
      rows.append(dict(segment=segment, frame=row["idx"], side=row["side"], dsp_score=dsp_score, score=score,
                       confirmed=confirm, elapsed_ms=1000 * elapsed, opencv_score=row["scores"][1],
                       warning=[state.display_left, state.display_right], reference=[row["left"], row["right"]]))
  finally:
    worker.close()
  child_end = resource.getrusage(resource.RUSAGE_CHILDREN)
  worker_cpu = child_end.ru_utime + child_end.ru_stime - child_start.ru_utime - child_start.ru_stime
  with args.output.open("x") as stream:
    json.dump(dict(low=args.low, high=args.high, host_cpu_seconds=host_cpu, worker_cpu_seconds=worker_cpu,
                   opencv_cpu_seconds=baseline_cpu, rows=rows), stream)
  print(f"OpenCV CPU {baseline_cpu:.3f} s, hybrid host CPU {host_cpu:.3f} s, DSP worker CPU {worker_cpu:.3f} s")
  print(f'{len(rows)} crops, {sum(not r["confirmed"] for r in rows)} CPU forwards avoided, '
        f'{sum(r["warning"] != r["reference"] for r in rows)} warning disagreements')


if __name__ == "__main__":
  main()
