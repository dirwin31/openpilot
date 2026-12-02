"""Compare the DSP car score and warning state with a saved CPU reference trace."""

import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from openpilot.starpilot.spot_monitor.policy import WarningPolicy
from replay_net import ReplayNet


def compare(runner, trace_path):
  trace = json.loads(trace_path.read_text())
  segment = None
  rows = []
  for sample in trace["rows"]:
    if sample["seg"] != segment:
      policy = WarningPolicy(threshold=trace["confidence"], smooth_seconds=trace["smooth"])
      segment = sample["seg"]
    image = np.fromfile(trace_path.parent / sample["name"], dtype="<f4").reshape(1, 352, 352, 3)
    start = perf_counter()
    runner.setInput(image.transpose(0, 3, 1, 2))
    scores = runner.forward()[0].tolist()
    elapsed = 1000 * (perf_counter() - start)
    state = policy.update(sample["side"], scores, now=sample["now"], dt=sample["dt"])
    rows.append({
      "segment": segment, "frame": sample["idx"], "side": sample["side"],
      "opencv_score": sample["scores"][1], "dsp_score": scores[1], "elapsed_ms": elapsed,
      "opencv_warning": [sample["left"], sample["right"]],
      "dsp_warning": [state.display_left, state.display_right],
    })
  return rows


def warning_errors(rows):
  """Count missing and extra displayed warnings independently for each side."""
  counts = {side: {"missing": 0, "extra": 0} for side in ("left", "right")}
  for row in rows:
    for i, side in enumerate(counts):
      reference = row["opencv_warning"][i]
      observed = row["dsp_warning"][i]
      if reference != observed:
        counts[side]["missing" if reference else "extra"] += 1
  return counts


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("runner", type=Path)
  parser.add_argument("model", type=Path)
  parser.add_argument("sha256")
  parser.add_argument("reference", type=Path)
  parser.add_argument("output", type=Path)
  args = parser.parse_args()
  runner = ReplayNet(args.runner.resolve(), args.model.resolve(), args.sha256, (1, 3, 352, 352), {"output0": (1, 3)})
  try:
    rows = compare(runner, args.reference)
  finally:
    runner.close()
  with args.output.open("x") as stream:
    json.dump(rows, stream)
  print(f'{len(rows)} frames, {sum(r["opencv_warning"] != r["dsp_warning"] for r in rows)} warning-state disagreements')

  print(json.dumps(warning_errors(rows)))


if __name__ == "__main__":
  main()
