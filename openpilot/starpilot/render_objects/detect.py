"""Road detector geometry, non-maximum suppression and lamp evidence."""
from __future__ import annotations

from functools import lru_cache
from typing import NamedTuple

import numpy as np

try:
  import cv2
except ImportError:  # the numpy path below is slower but gives the same layout
  cv2 = None

from openpilot.starpilot.render_objects.classes import HEADLIGHTS, ON_GROUND, PERSON, TAILLIGHTS, VEHICLE
INPUT_W, INPUT_H = 640, 384
STRIDES = (8, 16, 32)
SCORE = 0.35
NMS_IOU = 0.6
SKY_LINE = 0.38  # a vehicle, person or cyclist whose bottom edge is above this share of the frame is a false box
MAX_BOXES = 40


class Box(NamedTuple):
  cls: int
  score: float
  x0: float
  y0: float
  x1: float
  y1: float
  lamp: int = 0  # the detector's own signal class: 1 red, 2 green, 0 none


class Letterbox(NamedTuple):
  width: int   # resized image inside the 544x320 input, even so the NV12 planes stay aligned
  height: int
  sx: float    # input pixels per frame pixel
  sy: float


@lru_cache(maxsize=2)
def priors(width=INPUT_W, height=INPUT_H) -> np.ndarray:
  points = []
  for stride in STRIDES:
    ys, xs = np.meshgrid(np.arange(height // stride), np.arange(width // stride), indexing="ij")
    points.append(np.stack((xs.ravel() * stride, ys.ravel() * stride), 1))
  return np.concatenate(points).astype(np.float32)


def _nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
  keep, order = [], scores.argsort()[::-1]
  if len(order) <= 1:
    return order.tolist()
  area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
  while order.size:
    i, rest = order[0], order[1:]
    keep.append(int(i))
    if not rest.size:
      break
    w = np.maximum(np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0]), 0)
    h = np.maximum(np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1]), 0)
    inter = w * h
    order = rest[inter / (area[i] + area[rest] - inter + 1e-9) < iou]
  return keep


def _boxes(best, top, keep, pts, dist, lb, frame_h, lamps=None):
  classes, scores = best[keep], 1 / (1 + np.exp(-top[keep]))
  lamps = np.zeros(len(classes), np.int8) if lamps is None else np.asarray(lamps)[keep]
  p, d = pts[keep], dist[keep]
  boxes = np.concatenate((p - d[:, :2], p + d[:, 2:]), 1)
  boxes[:, ::2] /= lb.sx
  boxes[:, 1::2] /= lb.sy
  ground = classes == ON_GROUND[0]
  for cls in ON_GROUND[1:]:
    ground |= classes == cls
  sky = ground & (boxes[:, 3] < SKY_LINE * frame_h)
  valid = ~sky & np.isfinite(boxes).all(1) & (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
  classes, scores, boxes, lamps = classes[valid], scores[valid], boxes[valid], lamps[valid]
  out: list[Box] = []
  for c in np.unique(classes):
    idx = np.nonzero(classes == c)[0]
    for i in _nms(boxes[idx], scores[idx], NMS_IOU):
      b = boxes[idx[i]]
      out.append(Box(int(c), float(scores[idx[i]]), float(b[0]), float(b[1]), float(b[2]), float(b[3]), int(lamps[idx[i]])))
  out.sort(key=lambda b: -b.score)
  return resolve_people(out[:MAX_BOXES])


def resolve_people(boxes: list[Box]) -> list[Box]:
  """Resolve conflicting labels before combining nested pedestrian boxes."""
  # The cab of a passing pickup can also fire as a smaller rear view.
  # Do this before ground projection. Size-based depth separates the two.
  wide = [b for b in boxes if b.cls == VEHICLE and b.score >= .78 and
          b.x1 - b.x0 >= 2.4 * (b.y1 - b.y0) and b.y1 - b.y0 > 40.]
  if wide:
    def fragment(b):
      if b.cls != VEHICLE or b.score >= .5:
        return False
      w, h = b.x1 - b.x0, b.y1 - b.y0
      for parent in wide:
        if not (.65 * (parent.y1 - parent.y0) < h < 1.05 * (parent.y1 - parent.y0)
                and 0. < w < .55 * (parent.x1 - parent.x0)):
          continue
        dx = min(b.x1, parent.x1) - max(b.x0, parent.x0)
        dy = min(b.y1, parent.y1) - max(b.y0, parent.y0)
        if dx > .85 * w and dy > .9 * h and dx * dy > .84 * w * h:
          return True
      return False
    boxes = [b for b in boxes if not fragment(b)]
  people = [b for b in boxes if b.cls == PERSON and b.score >= .48]
  if not people:
    return individual_people(boxes)

  def walker(b):
    # Only discard weak, tall vehicle labels contained by a clearer silhouette.
    if b.cls != VEHICLE or b.score >= .5:
      return False
    w, h = b.x1 - b.x0, b.y1 - b.y0
    return (w < .8 * h and h > 40. and
            any(p.score > b.score and min(p.x1, b.x1) - max(p.x0, b.x0) > .55 * w and
                min(p.y1, b.y1) - max(p.y0, b.y0) > .80 * h for p in people))

  return individual_people([b for b in boxes if not walker(b)])


def individual_people(boxes: list[Box]) -> list[Box]:
  """Remove person boxes nested in stronger silhouettes before ground projection."""
  people = []
  result = []
  for box in boxes:  # decoder already sorts by descending score
    if box.cls == PERSON:
      for other in people:
        overlap_y = min(box.y1, other.y1) - max(box.y0, other.y0)
        if overlap_y < .7 * min(box.y1 - box.y0, other.y1 - other.y0):
          continue
        overlap_x = min(box.x1, other.x1) - max(box.x0, other.x0)
        if overlap_x > .62 * min(box.x1 - box.x0, other.x1 - other.x0):
          break
      else:
        people.append(box)
        result.append(box)
      continue
    result.append(box)
  return result



def lamp_evidence(patch):
  """Color of a bright lens on a vertical head, or 0 for uncertain / unlit."""
  h, w = patch.shape[:2]
  if not (6 <= w <= 42 and 12 <= h <= 82 and 1.45 * w <= h <= 3.2 * w):
    return 0
  band = patch[:, w // 5:w - w // 5].astype(np.int16)
  blue, green, red = band.transpose(2, 0, 1)
  upper = slice(0, int(.47 * h))
  lower = slice(int(.57 * h), h)
  r = red - np.maximum(green, blue)
  g = np.minimum(green, blue) - red
  hot = ((red[upper] > 184) & (r[upper] > 45)).sum() >= 2 and red[upper].max() >= 220
  cool = ((green[lower] > 155) & (g[lower] > 54)).sum() >= 2 and green[lower].max() >= 181
  if hot == cool:
    return 0
  if hot and g.max() < 54 and int(red[upper].max()) - int(red[lower].max()) > 42:
    return 1
  if cool and r.max() < 65 and int(green[lower].max()) - int(green[upper].max()) > 42:
    return 2
  return 0


def _red_glare(patch):
  """A saturated lens near the top of a signal with a red halo and dark lower housing."""
  h, w = patch.shape[:2]
  if not (8 <= w <= 36 and 14 <= h <= 62 and 1.15 * w <= h <= 3.2 * w):
    return False
  blue, green, red = patch.astype(np.int16).transpose(2, 0, 1)
  white = (red >= 247) & (np.minimum(blue, green) >= 150)
  halo = red - np.maximum(blue, green) > 60
  lower = slice(int(.60 * h), h)
  if (green > red + 45).any() or white[lower].any() or halo.mean() < .55:
    return False
  # Exclude orange glare. The core can be clipped white, so measure the halo.
  ring = halo & (red > 150)
  if ring.sum() < 6 or ((green - blue > 20) & ring).sum() * 2 >= ring.sum():
    return False
  core = white[:h // 2, w // 4:w - w // 4]
  return bool(core.sum() >= 4 and red[lower].mean() < 180 and red[:h // 2].mean() > red[lower].mean() + 40)





def vehicle_lights(patch):
  """HEADLIGHTS or TAILLIGHTS when a dark car shows only lit lamps of one kind, else 0 (daylight, side views, mixed)."""
  h, w = patch.shape[:2]
  if h < 6 or w < 8 or patch.mean() > 95:
    return 0
  blue, green, red = patch[int(.3 * h):].astype(np.int16).transpose(2, 0, 1)
  white = int((np.minimum(np.minimum(blue, green), red) >= 225).sum())
  lit = int(((red >= 150) & (red - np.maximum(green, blue) >= 60)).sum())
  if white > .15 * blue.size:
    return 0
  if white >= 3 and 3 * lit <= white:
    return HEADLIGHTS
  if lit >= 4 and 3 * white <= lit:
    return TAILLIGHTS
  return 0


def observed_lamp(host, lb, box):
  """Read only the detected region of the same, already resized detector input."""
  from openpilot.starpilot.render_objects.classes import TRAFFIC_LIGHT
  if box.cls not in (TRAFFIC_LIGHT, VEHICLE) or box.score < .39:
    return 0
  x, y, r, b = round(box.x0 * lb.sx), round(box.y0 * lb.sy), round(box.x1 * lb.sx), round(box.y1 * lb.sy)
  if box.cls == VEHICLE:
    x, y, r, b = max(x, 0), max(y, 0), min(r, lb.width), min(b, lb.height)
    if not (x < r and y < b) or x == 0 or r == lb.width:
      return 0
    return vehicle_lights(host[0, :, y:b, x:r].transpose(1, 2, 0))
  if not (0 < x < r < lb.width and 0 < y < b < lb.height):
    return 0
  patch = host[0, :, y:b, x:r].transpose(1, 2, 0)
  lamp = lamp_evidence(patch)
  if lamp == 0 and b < .45 * lb.height and _red_glare(patch):
    lamp = 1
  if lamp and box.lamp and lamp != box.lamp:
    return 0
  lamp = lamp or box.lamp
  # A dim off-axis green can be a side view of a different approach.
  # Keep the housing visible and leave the phase unknown.
  if lamp == 2 and abs((x + r) / lb.width - 1.) > .60:
    lower = patch[int(.57 * (b-y)):]
    if patch.mean() < 70 and not ((lower[:, :, 1] >= 181) & (lower[:, :, 2] >= 180)).any():
      return 0
  return lamp
