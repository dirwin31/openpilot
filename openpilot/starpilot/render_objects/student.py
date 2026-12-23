"""Display-only NV12 student encoder, DSP heads and matching camera regions."""

import numpy as np
from openpilot.starpilot.render_objects import detect
from openpilot.starpilot.render_objects.classes import CLASSES, TRAFFIC_LIGHT
from openpilot.starpilot.render_objects.detect import cv2

WIDTH, HEIGHT = 640, 384
INPUT = (1, 6, HEIGHT // 2, WIDTH // 2)
SIZES = (3840, 960, 240)
OUTPUTS = {f"{name}_s{stride}": (size, channels) for name, channels in (("cls", 12), ("reg", 4)) for size, stride in zip(SIZES, detect.STRIDES, strict=True)}
RED, GREEN = 10, 11
THRESHOLD = np.log(detect.SCORE / (1 - detect.SCORE))


def decode(heads, lb, frame_h):
  """SNPE gives contiguous NHWC heads. Gather only candidate rows, without repacking 5040 anchors."""
  ids, scores, distances = [], [], []
  offset = 0
  for stride, logits, reg in zip(detect.STRIDES, heads[:3], heads[3:], strict=True):
    rows = np.flatnonzero(logits.ravel() >= THRESHOLD) // 12
    if rows.size:
      # Multiple classes can clear the threshold at one anchor.
      if rows.size > 1:
        rows = rows[np.concatenate(([True], rows[1:] != rows[:-1]))]
      ids.append(rows + offset)
      scores.append(logits[rows])
      distances.append(reg[rows] * stride)
    offset += len(logits)
  if not scores:
    return []
  logits = np.concatenate(scores)
  best = logits.argmax(1)
  top = logits[np.arange(len(best)), best]
  lamps = np.where(best == RED, 1, np.where(best == GREEN, 2, 0)).astype(np.int8)
  best[lamps > 0] = TRAFFIC_LIGHT
  keep = np.isfinite(top) & (top >= THRESHOLD) & (best < len(CLASSES))
  pts = detect.priors()[np.concatenate(ids)]
  return detect._boxes(best, top, keep, pts, np.concatenate(distances), lb, frame_h, lamps)


def prepare(y, uv, dst, lb, cv):
  h, w = y.shape
  H, W = lb.height, lb.width
  if y.dtype != np.uint8 or uv.dtype != np.uint8 or h % 2 or w % 2 or uv.shape != (h // 2, w // 2, 2):
    raise ValueError('NV12 frame')
  if dst.shape != (1, 6, 192, 320) or dst.dtype != np.uint8 or not dst.flags.c_contiguous:
    raise ValueError('packed input')
  if not (0 < H <= 384 and 0 < W <= 640 and H % 2 == 0 and W % 2 == 0):
    raise ValueError('letterbox')
  z = dst[0]
  for half, pad in ((z[:4], 114), (z[4:], 128)):
    half[:, H // 2 :, :] = pad
    half[:, : H // 2, W // 2 :] = pad
  yout = cv.resize(y, (W, H), interpolation=cv.INTER_AREA)
  z[:4, : H // 2, : W // 2].reshape(2, 2, H // 2, W // 2)[:] = yout.reshape(H // 2, 2, W // 2, 2).transpose(1, 3, 0, 2)
  z[4:, : H // 2, : W // 2] = cv.resize(uv, (W // 2, H // 2), interpolation=cv.INTER_AREA).transpose(2, 0, 1)


class Regions:
  def __init__(self, packed, lb):
    if packed.shape != (1, 6, 192, 320) or packed.dtype != np.uint8 or not packed.flags.c_contiguous:
      raise ValueError("student input")
    if not (0 < lb.width <= 640 and 0 < lb.height <= 384 and not (lb.width | lb.height) & 1):
      raise ValueError("letterbox")
    self.pixels, self.lb = packed[0], lb
    self.previous = None

  def __getitem__(self, key):
    batch, channels, rows, cols = key
    if batch != 0 or channels != slice(None) or rows.step is not None or cols.step is not None:
      raise ValueError("region layout")
    x, y, r, b = cols.start, rows.start, cols.stop, rows.stop
    if not (0 <= x < r <= self.lb.width and 0 <= y < b <= self.lb.height):
      raise ValueError("outside image")
    if self.previous == key:
      return self.patch
    top, left = y // 2, x // 2
    planes = self.pixels[:, top : (b + 1) // 2, left : (r + 1) // 2]
    _, h, w = planes.shape
    luma = planes[:4].reshape(2, 2, h, w).transpose(2, 0, 3, 1).reshape(2 * h, 2 * w)
    chroma = np.ascontiguousarray(planes[4:].transpose(1, 2, 0))
    if cv2 is None:
      raise RuntimeError("OpenCV unavailable")
    pic = cv2.cvtColorTwoPlane(luma, chroma, cv2.COLOR_YUV2BGR_NV12)
    self.patch = pic[y % 2 : b - 2 * top, x % 2 : r - 2 * left].transpose(2, 0, 1)
    self.previous = key
    return self.patch
