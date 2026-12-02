"""Compare V-ASM intermediate tensors between OpenCV and the DSP on recorded crops."""

import argparse
import json
from pathlib import Path

import numpy as np

from openpilot.starpilot.spot_monitor.inference import DEFAULT_MODEL_PATH, VASMInference
from replay_net import ReplayNet

LAYERS = ["/model.0/act/Mul", "/model.1/act/Mul", "/model.2/Concat", "/model.2/cv2/conv/Conv", "/model.2/cv2/act/Mul",
          "/model.4/cv2/act/Mul", "/model.6/cv2/act/Mul", "/model.8/cv2/act/Mul", "/model.9/cv2/act/Mul",
          "/model.10/conv/act/Mul", "/model.10/linear/Gemm"]


def sqnr(reference, test):
  reference, test = np.asarray(reference, np.float64).ravel(), np.asarray(test, np.float64).ravel()
  return 10 * np.log10((reference ** 2).sum() / max(((reference - test) ** 2).sum(), 1e-20))


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("runner", type=Path)
  parser.add_argument("model", type=Path)
  parser.add_argument("sha256")
  parser.add_argument("reference", type=Path)
  parser.add_argument("--stride", type=int, default=6)
  args = parser.parse_args()
  rows = json.loads(args.reference.read_text())["rows"][::args.stride]
  cpu = VASMInference(DEFAULT_MODEL_PATH)
  if not cpu.load():
    raise RuntimeError(cpu.last_error)

  def blob(row):
    return np.fromfile(args.reference.parent / row["name"], "<f4").reshape(1, 352, 352, 3).transpose(0, 3, 1, 2)

  cpu.net.setInput(blob(rows[0]))
  names = [f"{layer}_output_0" for layer in LAYERS] + ["output0"]
  shapes = {name: tuple(out.shape) for name, out in zip(names, cpu.net.forward([f"onnx_node!{layer}" for layer in LAYERS]), strict=False)}
  shapes["output0"] = (1, 3)
  worker = ReplayNet(args.runner.resolve(), args.model.resolve(), args.sha256, (1, 3, 352, 352), shapes)
  results = {name: [] for name in names}
  try:
    for row in rows:
      image = blob(row)
      cpu.net.setInput(image)
      expected = list(cpu.net.forward([f"onnx_node!{layer}" for layer in LAYERS]))
      cpu.net.setInput(image)
      expected.append(cpu.net.forward())
      worker.setInput(image)
      for name, reference, test in zip(names, expected, worker.forward(names), strict=True):
        results[name].append(sqnr(reference, test))
  finally:
    worker.close()
  print(f"{len(rows)} crops; SQNR in dB (median, 10th percentile)")
  for name, values in results.items():
    print(f"{name:45s} {np.median(values):6.1f} {np.quantile(values, 0.1):6.1f}")


if __name__ == "__main__":
  main()
