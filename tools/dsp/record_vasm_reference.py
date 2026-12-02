"""Record a CPU warning trace and the exact input tensors for offroad DSP replay."""

import argparse
import json
from pathlib import Path

import cv2

from openpilot.starpilot.spot_monitor.inference import DEFAULT_MODEL_PATH, VASMInference, prepare_nv12
from openpilot.starpilot.spot_monitor.policy import WarningPolicy
from openpilot.starpilot.spot_monitor.preferences import decode
from openpilot.starpilot.spot_monitor.runtime import BASE_INTERVAL_NS, FOLLOWUP_INTERVAL_NS, FOLLOWUP_WINDOW_NS
from vasm_calibration import bgr_to_nv12


def record(video, output, model, preferences, fps):
  annotation = preferences.annotation
  cap = cv2.VideoCapture(str(video))
  policy = WarningPolicy(threshold=preferences.confidence, smooth_seconds=preferences.smooth_seconds)
  previous = {}
  next_run = follow_until = 0.0
  rows = []
  index = -1
  try:
    while cap.grab():
      index += 1
      now = index / fps
      if now + 1e-8 < next_run:
        continue
      if Path("/data/params/d/IsOffroad").read_bytes() != b"1":
        raise RuntimeError("Device went onroad")
      ok, bgr = cap.retrieve()
      if not ok:
        raise ValueError(f"Could not decode frame {index} from {video}")
      height, width = bgr.shape[:2]
      side = annotation.configured_sides[len(rows) % len(annotation.configured_sides)]
      blob = prepare_nv12(bgr_to_nv12(bgr), width=width, height=height, annotation=annotation, side=side, cv2_module=cv2)
      name = f"{video.parent.name}-{index}-{side}.raw"
      blob.transpose(0, 2, 3, 1).astype("<f4", copy=False).tofile(output / name)
      model.net.setInput(blob)
      scores = model.net.forward()[0].tolist()
      interval = (FOLLOWUP_INTERVAL_NS if now < follow_until else BASE_INTERVAL_NS) / 1e9
      dt = now - previous[side] if side in previous else interval
      state = policy.update(side, scores, now=now, dt=dt)
      if state.display_left or state.display_right:
        follow_until = now + FOLLOWUP_WINDOW_NS / 1e9
      next_run = now + (FOLLOWUP_INTERVAL_NS if now < follow_until else BASE_INTERVAL_NS) / 1e9
      previous[side] = now
      rows.append(dict(name=name, seg=video.parent.name, idx=index, side=side, dt=dt, now=now,
                       scores=scores, left=state.display_left, right=state.display_right))
  finally:
    cap.release()
  if not rows:
    raise ValueError(f"No decoded frames in {video}")
  return rows


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("output", type=Path)
  parser.add_argument("videos", nargs="+", type=Path)
  parser.add_argument("--preferences", type=Path, default=Path("/data/params/d/VASMPreferences"))
  parser.add_argument("--fps", type=int, default=20)
  args = parser.parse_args()
  prefs = decode(args.preferences.read_bytes())
  if not prefs or not prefs.annotation or args.fps <= 0:
    parser.error("Configured camera polygons and a positive frame rate are required")
  if len({video.parent.name for video in args.videos}) != len(args.videos):
    parser.error("Each input must come from a distinct segment directory")
  model = VASMInference(DEFAULT_MODEL_PATH)
  if not model.load():
    raise RuntimeError(model.last_error)
  args.output.mkdir(mode=0o700)
  rows = []
  for video in args.videos:
    rows.extend(record(video, args.output, model, prefs, args.fps))
  (args.output / "reference.json").write_text(json.dumps(dict(confidence=prefs.confidence, smooth=prefs.smooth_seconds, rows=rows)))


if __name__ == "__main__":
  main()
