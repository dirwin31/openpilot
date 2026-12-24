"""Parked-only Light1215q person detection using the bundled DSP runner."""
from contextlib import contextmanager
import os
import subprocess
import time

import numpy as np

from openpilot.starpilot.vision_dsp import BUNDLED_DIRECTORY, ReplayNet

DIGEST = "04a462c7dc4ee40a5446f3f1e48d9c17bd2f863601f36b0ad016e742cf7fe033"
STRIDES = (8, 16, 32)
OUTPUTS = {f"{name}_s{s}": ((384 // s) * (640 // s), channels)
           for name, channels in (("cls", 12), ("reg", 4)) for s in STRIDES}


@contextmanager
def person_net():
  runner = BUNDLED_DIRECTORY / "vision_runner"
  env = dict(os.environ, LD_LIBRARY_PATH=str(BUNDLED_DIRECTORY), ADSP_LIBRARY_PATH=f"{BUNDLED_DIRECTORY};/;/dsp/cdsp")
  listener = subprocess.Popen([runner, "--listener"], env=env, cwd=BUNDLED_DIRECTORY, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
  try:
    time.sleep(0.3)
    net = ReplayNet(runner, BUNDLED_DIRECTORY / "sentry.dlc", DIGEST, (1, 1, 6, 61440), OUTPUTS, env=env)
    try:
      yield net
    finally:
      net.close()
  finally:
    listener.terminate()
    try:
      listener.wait(timeout=1)
    except subprocess.TimeoutExpired:
      listener.kill()
      listener.wait()


def detect_people(net, y, uv, *, vehicles=False, person_score=35, vehicle_score=70):
  import cv2
  h, w = y.shape
  scale = min(640 / w, 384 / h)
  width, height = round(w * scale / 2) * 2, round(h * scale / 2) * 2
  # The model takes four interleaved luma subplanes and two chroma planes, padded on the right and bottom.
  packed = np.empty((6, 192, 320), np.float32)
  packed[:4].fill(114)
  packed[4:].fill(128)
  small = cv2.resize(y, (width, height), interpolation=cv2.INTER_AREA)
  packed[:4, :height//2, :width//2] = small.reshape(height//2, 2, width//2, 2).transpose(1, 3, 0, 2).reshape(4, height//2, width//2)
  packed[4:, :height//2, :width//2] = cv2.resize(uv, (width//2, height//2), interpolation=cv2.INTER_AREA).transpose(2, 0, 1)
  net.setInput(packed.reshape(1, 1, 6, 61440))
  heads = net.forward(list(OUTPUTS))
  cars = decode(heads, width, height, category=0, score=vehicle_score) if vehicles else []
  return decode(heads, width, height, score=person_score), cars, small


def decode(heads, width, height, category=1, score=None):
  import cv2
  if score is None:
    score = 35 if category == 1 else 70
  cutoff = np.log(score / (100 - score))
  if category == 0:
    cutoff = max(0.85, cutoff)  # Preserve the original vehicle filter at the rounded 70% setting.
  boxes, scores = [], []
  for stride, logits, reg in zip(STRIDES, heads[:3], heads[3:], strict=True):
    ids = np.flatnonzero(logits[:, category] >= cutoff)
    ids = ids[logits[ids].argmax(axis=1) == category]
    if not len(ids):
      continue
    row, col = np.divmod(ids, 640 // stride)
    left, top, right, bottom = reg[ids].T
    x1, x2 = np.clip(np.array([col - left, col + right]) * stride / width, 0, 1)
    y1, y2 = np.clip(np.array([row - top, row + bottom]) * stride / height, 0, 1)
    valid = (x2 > x1) & (y2 - y1 >= 0.08)
    boxes.extend(np.stack((x1, y1, x2 - x1, y2 - y1), axis=1)[valid].tolist())
    scores.extend((logits[ids[valid], category] - cutoff + 1).tolist())
  if not boxes:
    return []
  keep = cv2.dnn.NMSBoxes(boxes, scores, 0., 0.45)
  return [tuple(boxes[i]) for i in np.asarray(keep).flatten()[:16]]
