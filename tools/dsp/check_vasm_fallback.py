"""Exercise V-ASM worker loss on three recorded frames while the device is offroad."""

import argparse
import signal
from pathlib import Path

import cv2

from openpilot.starpilot.spot_monitor.inference import DEFAULT_MODEL_PATH, VASMInference
from openpilot.starpilot.spot_monitor.preferences import decode
from replay_net import ReplayNet
from vasm_calibration import bgr_to_nv12


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("runner", type=Path)
  parser.add_argument("model", type=Path)
  parser.add_argument("sha256")
  parser.add_argument("video", type=Path)
  parser.add_argument("--preferences", type=Path, default=Path("/data/params/d/VASMPreferences"))
  parser.add_argument("--fault", choices=("exit", "stall"), default="exit")
  args = parser.parse_args()
  prefs = decode(args.preferences.read_bytes())
  if not prefs or not prefs.annotation or not prefs.annotation.configured_sides:
    parser.error("Configured cabin camera polygons are required")

  def launch():
    return ReplayNet(args.runner.resolve(), args.model.resolve(), args.sha256, (1, 3, 352, 352), {"output0": (1, 3)})

  accelerated = VASMInference(DEFAULT_MODEL_PATH, dsp_factory=launch)
  cpu = VASMInference(DEFAULT_MODEL_PATH)
  cap = cv2.VideoCapture(str(args.video))
  try:
    if not cpu.load() or not accelerated.load() or accelerated.dsp is None:
      raise RuntimeError(cpu.last_error or accelerated.last_error or accelerated.dsp_error)
    for index in range(3):
      if Path("/data/params/d/IsOffroad").read_bytes() != b"1":
        raise RuntimeError("Device went onroad")
      ok, bgr = cap.read()
      if not ok:
        raise ValueError(f"Could not decode frame {index}")
      nv12 = bgr_to_nv12(bgr)
      kwargs = dict(width=bgr.shape[1], height=bgr.shape[0], annotation=prefs.annotation, side=prefs.annotation.configured_sides[0])
      expected = cpu.infer_nv12(nv12, **kwargs)
      if index == 1:
        if args.fault == "stall":
          accelerated.dsp.process.send_signal(signal.SIGSTOP)
        else:
          accelerated.dsp.process.kill()
          accelerated.dsp.process.wait(timeout=2)
      actual = accelerated.infer_nv12(nv12, **kwargs)
      using_dsp = accelerated.dsp is not None
      if expected is None or actual is None or using_dsp != (index == 0) or (index > 0 and (actual != expected or not accelerated.dsp_error)):
        raise RuntimeError(f"Unexpected backend or score on frame {index}: {using_dsp=} {expected=} {actual=}")
      print(f"frame={index} backend={'dsp' if using_dsp else 'cpu'} score={actual:.8f} opencv={expected:.8f}")
  finally:
    accelerated.close()
    cap.release()


if __name__ == "__main__":
  main()
