"""Sample saved cabin video into SNPE NHWC float32 V-ASM calibration inputs."""

import argparse
from pathlib import Path

import cv2
import numpy as np

from openpilot.starpilot.spot_monitor.inference import prepare_nv12
from openpilot.starpilot.spot_monitor.preferences import decode


def bgr_to_nv12(bgr: np.ndarray) -> np.ndarray:
  height, width = bgr.shape[:2]
  i420 = cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV_I420).reshape(-1)
  luma = width * height
  return np.concatenate((i420[:luma], i420[luma:].reshape(2, -1).T.ravel())).reshape(-1, width)


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("recordings", type=Path)
  parser.add_argument("preferences", type=Path)
  parser.add_argument("output", type=Path)
  parser.add_argument("--segments", type=int, default=160)
  args = parser.parse_args()
  prefs = decode(args.preferences.read_bytes())
  if prefs is None or prefs.annotation is None:
    parser.error("Expected V-ASM preferences with a configured side")
  videos = sorted(args.recordings.glob("*/dcamera.hevc"))
  if not 1 <= args.segments <= len(videos):
    parser.error(f"Specify between 1 and {len(videos)} segments")
  args.output.mkdir(mode=0o700)
  cv2.setNumThreads(1)
  manifest = []
  for index in np.linspace(0, len(videos) - 1, args.segments, dtype=int):
    offroad = Path("/data/params/d/IsOffroad")
    if offroad.exists() and offroad.read_bytes() != b"1":
      raise RuntimeError("Device went onroad")
    video = videos[index]
    cap = cv2.VideoCapture(str(video))
    try:
      ok, bgr = cap.read()
    finally:
      cap.release()
    if not ok:
      continue
    nv12 = bgr_to_nv12(bgr)
    height, width = bgr.shape[:2]
    for side in prefs.annotation.configured_sides:
      blob = prepare_nv12(nv12, width=width, height=height, annotation=prefs.annotation, side=side, cv2_module=cv2)
      name = f"{video.parent.name}-{side}.raw"
      blob.transpose(0, 2, 3, 1).astype("<f4", copy=False).tofile(args.output / name)
      manifest.append(name)
  if not manifest:
    raise RuntimeError("No decodable calibration frames")
  (args.output / "input_list.txt").write_text("\n".join(manifest) + "\n")
  print(f"Wrote {len(manifest)} calibration inputs")


if __name__ == "__main__":
  main()
