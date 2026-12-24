"""Reads Waze's turn box and arrival card from the CarPlay picture.

Waze never sends CarPlay route guidance (its only 0x5201 names the app and says guidance is unsupported), but projectiond
already decodes its picture. The turn box is pure black with white lettering in a fixed place at the top left: an arrow and a
distance, the street, the lanes, then an "and then" row under a hairline. The arrival card sits at the bottom left, light or dark.

Letters are matched against the bundled Inter font, which is close to the one CarPlay uses; arrows against shapes drawn here.
Anything that does not match clearly is left out: an arrow that is not one of the known ones reads as '' and never as a guess.
"""
from __future__ import annotations

import functools
import re
import string
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from openpilot.starpilot.navigation.wire import WAZE_SCREEN_SOURCE
from openpilot.starpilot.system.phone_projection.guidance import CARPLAY_SOURCE, HeadUnitGuidance

INK = 150        # lettering; map labels showing through the arrival card are dimmer
GREY = 70        # arrows of the lanes not to take are about 145
BLACK = 12       # the turn box; Waze's dark map is 23 and up
BOX_LEFT, BOX_RIGHT, BOX_TOP = .0117, .4950, .0104   # where the box rests, as a share of the picture
BOX_INSET = .0172
CARD = (.74, .86, .035, .40)   # top, bottom, left, right
BOX_AREA = (.40, .60)          # the turn box is somewhere in this much of the height and width
FULL_RANGE = np.clip(np.rint((np.arange(256) - 16) * 255 / 219), 0, 255).astype(np.uint8)   # phone video is 16-235
CHARS = string.ascii_letters + string.digits + ".-&'/•:›"   # "»" is two of the last
TWO_PART = 'ij:'
GLYPH = 24
GLYPH_MIN = .45   # a letter that matches worse than this makes its line unreadable
SHIELD_MIN = 46   # route signs stand taller than lettering
DIGIT_MIN, DIGIT_LEAD = .65, .06   # signs use a narrower font, so a digit must also beat every other digit
ROUTE_MIN = .9
ARROW = 40
ARROW_MIN = .88
FLAG_MIN = .75    # the arrival flag has much more detail than an arrow, and nothing else comes near it
ARROW_LEAD = .06
CARDINALS = ('NORTH', 'SOUTH', 'EAST', 'WEST')
WORD_GAP = .28    # in capital heights
METERS = {'mi': 1609.344, 'ft': .3048, 'km': 1000., 'm': 1.}
TENTH_MILE = 160.9344


@dataclass(frozen=True)
class Turn:
  arrow: str = ''               # '', 'left', 'right', 'straight', 'slightLeft', 'slightRight' or 'arrive'
  distance: float | None = None
  road: str = ''
  lanes: tuple = ()             # (direction, lit) left to right
  unknown: np.ndarray | None = field(default=None, compare=False, repr=False)   # the picture of an arrow not recognized
  unread: tuple = field(default=(), compare=False, repr=False)                  # and of rows that were not read in full


@dataclass(frozen=True)
class Arrival:
  meters: float
  seconds: float


@dataclass(frozen=True)
class Screen:
  turn: Turn | None = None
  arrival: Arrival | None = None


def runs(profile, min_len: int = 1, min_gap: int = 1) -> list[tuple[int, int]]:
  """(start, end) of every stretch that is set, joining stretches less than min_gap apart."""
  edges = np.flatnonzero(np.diff(np.concatenate(([0], np.asarray(profile, np.int8), [0]))))
  out: list[tuple[int, int]] = []
  for start, end in zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True):
    if out and start - out[-1][1] < min_gap:
      out[-1] = (out[-1][0], end)
    else:
      out.append((start, end))
  return [run for run in out if run[1] - run[0] >= min_len]


def components(image, floor: int, min_height: int = 1):
  """(x, y, w, h, pixels) of every connected shape brighter than floor, left to right."""
  count, labels, stats, _ = cv2.connectedComponentsWithStats((image > floor).astype(np.uint8), 8)
  out = []
  for i in sorted(range(1, count), key=lambda i: stats[i, 0]):
    x, y, w, h, area = (int(v) for v in stats[i])
    if h >= min_height and area > 6:
      out.append((x, y, w, h, np.where(labels[y:y + h, x:x + w] == i, image[y:y + h, x:x + w], 0)))
  return out


# ---- letters --------------------------------------------------------------------------------------------------
def _vector(glyph):
  # The margin gives a plain bar ("l", "I") something to stand out from.
  inner = cv2.resize(glyph.astype(np.float32), (GLYPH - 4, GLYPH - 4), interpolation=cv2.INTER_AREA)
  out = cv2.copyMakeBorder(inner, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0).ravel()
  out -= out.mean()
  return out / (np.linalg.norm(out) + 1e-6)


def _two_part(glyph) -> bool:
  return len(runs((glyph > INK).any(1))) > 1


@functools.lru_cache(maxsize=4)
def letters(weight: str):
  from PIL import Image, ImageDraw, ImageFont
  from openpilot.common.basedir import BASEDIR
  font = ImageFont.truetype(f'{BASEDIR}/openpilot/selfdrive/assets/fonts/Inter-{weight}.ttf', 96)
  _, top, _, bottom = font.getbbox('H')
  cap = bottom - top
  vectors, shapes = [], []
  for char in CHARS:
    image = Image.new('L', (220, 220), 0)
    ImageDraw.Draw(image).text((50, 40), char, 255, font=font)
    pixels = np.array(image)
    ys, xs = np.nonzero(pixels > 128)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    vectors.append(_vector(pixels[y0:y1, x0:x1]))
    shapes.append((np.log((x1 - x0) / (y1 - y0)), (y1 - y0) / cap, (y0 - 40 - top) / cap, char in TWO_PART))
  return np.array(vectors), np.array(shapes)


def _match(glyph, drop: float, cap: float, weight: str) -> tuple[float, str]:
  vectors, shapes = letters(weight)
  h, w = glyph.shape
  # A thin "i" is 3 or 4 pixels wide, so a pixel either way must not count against it.
  aspect = np.maximum(0., np.abs(shapes[:, 0] - np.log(w / h)) - 1. / w)
  score = (vectors @ _vector(glyph) - .6 * aspect - 1.5 * np.abs(shapes[:, 1] - h / cap) -
           1.5 * np.abs(shapes[:, 2] - drop / cap))
  score[shapes[:, 3] != _two_part(glyph)] = -9.
  best = int(np.argmax(score))
  return float(score[best]), CHARS[best]


def _letters_in(glyph, drop: float, cap: float, weight: str, depth: int = 0) -> str:
  """The letter in a shape, or the letters when neighbors such as "kw" touch; '' when unclear."""
  score, char = _match(glyph, drop, cap, weight)
  if score >= GLYPH_MIN:
    return char
  width = glyph.shape[1]
  if width < .8 * cap or depth >= 2:
    return ''
  ink = (glyph > INK).sum(0)
  best = (GLYPH_MIN, '')
  for cut in sorted(range(int(.25 * width), int(.75 * width)), key=lambda x: ink[x])[:8]:
    found, scores = '', []
    for side in (glyph[:, :cut], glyph[:, cut:]):
      ys, xs = np.nonzero(side > INK)
      if not len(ys):
        break
      part = side[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
      score, char = _match(part, drop + ys.min(), cap, weight)
      if score < GLYPH_MIN:
        char = _letters_in(part, drop + ys.min(), cap, weight, depth + 1)
        score = GLYPH_MIN
      if not char:
        break
      found += char
      scores.append(score)
    if len(scores) == 2 and min(scores) >= best[0]:
      best = (min(scores), found)
  return best[1]


def _boxes(image) -> list[list[int]]:
  """[left, top, right, bottom] of every letter in a row."""
  boxes: list[list[int]] = []
  for x, y, w, h, _ in components(image, INK):
    last = boxes[-1] if boxes else None
    if last is not None and x < last[2] - 2 and x + w <= last[2] + 3:   # the dot of an i or j
      boxes[-1] = [min(last[0], x), min(last[1], y), max(last[2], x + w), max(last[3], y + h)]
    else:
      boxes.append([x, y, x + w, y + h])
  return boxes


def _measure(boxes) -> tuple[int, float]:
  """The top of a row's letters and the height of its capitals."""
  top = min(b[1] for b in boxes)
  return top, float(np.median([b[3] for b in boxes])) - top


def _words(boxes, cap: float) -> list[list[list[int]]]:
  words: list[list[list[int]]] = []
  for box in boxes:
    if words and box[0] - words[-1][-1][2] <= cap * WORD_GAP:
      words[-1].append(box)
    else:
      words.append([box])
  return words


def _cardinal(image, word, weight: str) -> str:
  """"North" as freeway signs write it, a large N and then small capitals; '' for any other word."""
  if len(word) not in (4, 5):
    return ''
  (x0, y0, x1, y1), rest = word[0], word[1:]
  small, slack = float(np.median([b[3] - b[1] for b in rest])), max(2., .06 * (y1 - y0))
  top, bottom = float(np.median([b[1] for b in rest])), float(np.median([b[3] for b in rest]))
  if (not .6 <= small / (y1 - y0) <= .95 or abs(bottom - y1) > slack or
      any(abs(b[1] - top) > slack or abs(b[3] - bottom) > slack for b in rest)):
    return ''
  text = _letters_in(image[y0:y1, x0:x1], 0., y1 - y0, weight)
  for left, up, right, down in rest:
    text += _letters_in(image[up:down, left:right], up - top, small, weight)
  text = text.upper().replace('0', 'O')
  return text.capitalize() if text in CARDINALS else ''


def read_line(image, weight: str = 'Bold') -> str:
  """The text in one row of lettering, or '' when any letter is unclear."""
  boxes = _boxes(image)
  if not boxes:
    return ''
  top, cap = _measure(boxes)
  if cap < 12:
    return ''
  text = []
  for word in _words(boxes, cap):
    letters_read = [] if (found := _cardinal(image, word, weight)) else [
      _letters_in(image[y0:y1, x0:x1], y0 - top, cap, weight) for x0, y0, x1, y1 in word]
    if not found and not all(letters_read):
      return ''
    text.append(found or ''.join(letters_read))
  return re.sub(r'\bl(?=[a-z-])', 'I', ' '.join(text))   # a capital I and a small l are the same bar; no street word starts with a small l


# ---- route signs ----------------------------------------------------------------------------------------------
def _outline(solid):
  out = cv2.resize(solid.astype(np.float32), (GLYPH, GLYPH), interpolation=cv2.INTER_AREA).ravel()
  out -= out.mean()
  return out / (np.linalg.norm(out) + 1e-6)


US_SIGN = ((.50, .05), (.40, .08), (.28, .08), (.19, .00), (.04, .17), (.09, .30), (.02, .48), (.01, .64), (.08, .79),
           (.22, .88), (.38, .92), (.50, 1.))   # the left half, from the top: pointed ears, a waist, a round foot
INTERSTATE_SIGN = ((.50, .05), (.33, .06), (.15, .00), (.04, .20), (.00, .42), (.05, .62), (.16, .78), (.32, .90), (.50, 1.))


@functools.lru_cache(maxsize=2)
def _sign_outline(half):
  half = list(half)
  points = half + [(1. - x, y) for x, y in half[-2:0:-1]]
  image = np.zeros((240, 240), np.uint8)
  cv2.fillPoly(image, [np.round(np.array(points) * 239).astype(np.int32)], 1)
  return _outline(image)


def _number(image) -> str:
  """The one to three digits on a route sign, or '' when any is unclear."""
  h = image.shape[0]
  digits = [c for c in components(image, INK) if c[3] >= .28 * h]
  if not 1 <= len(digits) <= 3 or any(abs(c[3] - digits[0][3]) > .06 * h or abs(c[1] - digits[0][1]) > .06 * h for c in digits):
    return ''
  if abs(digits[0][0] + digits[-1][0] + digits[-1][2] - image.shape[1]) > .16 * image.shape[1]:   # off center: a digit was missed
    return ''
  known = [i for i, char in enumerate(CHARS) if char.isdigit()]
  text = ''
  for *_, glyph in digits:
    scores = letters('Bold')[0][known] @ _vector(glyph)
    second, best = np.argsort(scores)[-2:]
    if scores[best] < DIGIT_MIN or scores[best] - scores[second] < DIGIT_LEAD:
      return ''
    text += CHARS[known[best]]
  return '' if text.startswith('0') else text


def read_shield(sign) -> str:
  """"I-11" or "US-95" for a route sign, only the number for another kind, or '' when it is not one or is unclear."""
  h, w = sign.shape
  contours, _ = cv2.findContours((sign > GREY).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
  solid = cv2.drawContours(np.zeros((h, w), np.uint8), contours, -1, 1, -1)
  if solid.mean() < .6:
    return ''
  inside = cv2.erode(cv2.copyMakeBorder(solid, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0),
                     np.ones((3, 3), np.uint8), iterations=max(2, round(.07 * h)))[1:-1, 1:-1] > 0
  if not inside.any():
    return ''
  white = np.median(sign[inside]) > 200
  number = _number(np.where(inside, 255 - sign if white else sign, 0).astype(np.uint8))
  if not number:
    return ''
  kind, half = ('US', US_SIGN) if white else ('I', INTERSTATE_SIGN)
  return f'{kind}-{number}' if float(_outline(solid) @ _sign_outline(half)) >= ROUTE_MIN else number


def read_shields(row) -> tuple[str, np.ndarray]:
  """The route signs in a row, and the row without them or the solid tab that says which side an exit is on."""
  names, rest = [], row.copy()
  for x, y, w, h, pixels in components(row, GREY, SHIELD_MIN):
    name = read_shield(row[y:y + h, x:x + w]) if .8 <= w / h <= 1.7 else ''
    if name or w > 1.7 * h and (pixels > 0).mean() > .95:
      rest[y:y + h, x:x + w] = 0
    if name:
      names.append(name)
  return ' / '.join(names), rest


def read_road(row) -> tuple[str, bool]:
  """A row of a street name with its route signs first ("US-95 North"), and whether all of it was read."""
  signs, rest = read_shields(row)
  if not (rest > INK).any():
    return signs, True
  street, whole = _read_street(rest)
  return f'{signs} {street}'.strip(), whole


def _read_street(row) -> tuple[str, bool]:
  """A row of lettering and whether all of it was read. A sign or word at either end that cannot be read is left out."""
  if text := read_line(row):
    return text, True
  boxes = _boxes(row)
  words = _words(boxes, _measure(boxes)[1]) if boxes else []
  if len(words) > 1:
    for part in (row[:, words[1][0][0]:], row[:, :words[-2][-1][2]]):
      if text := read_line(part):
        return text, False
  return '', False


def _units(text: str) -> str:
  text = re.sub(r'\bm[il1I]n\b', 'min', text)
  return re.sub(r'(\d)\s*m[il1I]\b', r'\1 mi', text)


def parse_distance(text: str) -> float | None:
  found = re.fullmatch(r'(\d{1,4}(?:\.\d)?)\s*(mi|ft|km|m)', _units(text).strip())
  return float(found[1]) * METERS[found[2]] if found else None


# ---- arrows ---------------------------------------------------------------------------------------------------
def _shape(image):
  """A shape scaled into a square, keeping its proportions."""
  ys, xs = np.nonzero(image > 60)
  if not len(ys):
    return None
  a = image[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.float32)
  scale = (ARROW - 6) / max(a.shape)
  a = cv2.resize(a / a.max(), (max(1, round(a.shape[1] * scale)), max(1, round(a.shape[0] * scale))), interpolation=cv2.INTER_AREA)
  out = np.zeros((ARROW, ARROW), np.float32)
  y, x = (ARROW - a.shape[0]) // 2, (ARROW - a.shape[1]) // 2
  out[y:y + a.shape[0], x:x + a.shape[1]] = a
  out = cv2.GaussianBlur(out, (5, 5), 0).ravel()
  out -= out.mean()
  return out / (np.linalg.norm(out) + 1e-6)


def _bend(corner, start, end, steps: int = 12):
  """A rounded corner between two points."""
  t = np.linspace(0., 1., steps)[:, None]
  return (1 - t) ** 2 * np.array(start) + 2 * t * (1 - t) * np.array(corner) + t ** 2 * np.array(end)


def _px(points):
  return np.round(np.asarray(points, np.float32) * 200 + 40).astype(np.int32)


def _draw(path, stroke: float, head: float, half: float, ghost=None):
  """A round-ended line along path, in shares of the arrow's height, with a triangular head at its end."""
  image = np.zeros((300, 300), np.uint8)
  path = np.asarray(path, np.float32)
  end, along = path[-1], (path[-1] - path[-2]) / np.linalg.norm(path[-1] - path[-2])
  across, base = np.array([-along[1], along[0]]), end - along * head
  if ghost is not None:   # the road not taken, fading out
    cv2.line(image, *(tuple(p) for p in _px(ghost).tolist()), 90, round(stroke * 200), cv2.LINE_AA)
  cv2.polylines(image, [_px(np.vstack((path[:-1], base)))], False, 255, round(stroke * 200), cv2.LINE_AA)
  tip = [_px([end, base + across * half, base - across * half])]
  cv2.fillPoly(image, tip, 255, cv2.LINE_AA)
  cv2.polylines(image, tip, True, 255, 9, cv2.LINE_AA)
  return image


def _flag():
  """The arrival mark: a chequered disc with a pin over its lower right."""
  image = np.zeros((300, 300), np.uint8)
  disc = np.zeros_like(image)
  cv2.circle(disc, (134, 134), 94, 255, -1, cv2.LINE_AA)
  for column, x in enumerate((36, 84, 136, 188)):
    for row in range(-1, 5):
      if (row + column) % 2 == 0:
        y = 30 + row * 50 - column * 17
        cv2.fillPoly(image, [np.array([(x, y + 17), (x + 52, y), (x + 52, y + 50), (x, y + 67)], np.int32)], 210)
  image = np.where(disc > 0, 255 - image, 0).astype(np.uint8)
  cv2.circle(image, (134, 134), 90, 255, 8, cv2.LINE_AA)
  cv2.circle(image, (201, 182), 37, 170, -1, cv2.LINE_AA)
  cv2.fillPoly(image, [np.array([(168, 198), (234, 198), (201, 240)], np.int32)], 170, cv2.LINE_AA)
  cv2.circle(image, (201, 182), 18, 255, -1, cv2.LINE_AA)
  return image


@functools.lru_cache(maxsize=1)
def arrows():
  """(names, shapes). Only arrows seen on a real Waze screen; the rest read as unknown."""
  turn = np.vstack(([(.06, .94)], _bend((.06, .16), (.06, .68), (.56, .16)), [(.86, .16)]))
  lane = np.vstack(([(.06, .94)], _bend((.06, .18), (.06, .50), (.40, .18)), [(.66, .18)]))
  bear = np.vstack(([(.06, .94)], _bend((.06, .45), (.06, .56), (.13, .38)), [(.53, .01)]))
  straight = _draw([(.22, .94), (.22, .5), (.22, .02)], .13, .25, .20)
  drawn = {'right': (_draw(turn, .115, .22, .20), _draw(lane, .125, .22, .21)),
           'slightRight': (_draw(bear, .13, .20, .20, ghost=((.06, .06), (.06, .5))),)}
  mirror = {'right': 'left', 'slightRight': 'slightLeft'}
  known = [('straight', straight), ('arrive', _flag())]
  for name, images in drawn.items():
    for image in images:
      known += [(name, image), (mirror[name], image[:, ::-1])]
  return [name for name, _ in known], np.array([_shape(image) for _, image in known])


def read_arrow(image) -> str:
  """The arrow's name, or '' unless one name matches well and clearly better than every other."""
  shape = _shape(image)
  if shape is None:
    return ''
  names, shapes = arrows()
  scores = shapes @ shape
  best = int(np.argmax(scores))
  others = [s for name, s in zip(names, scores, strict=True) if name != names[best]]
  return names[best] if scores[best] >= (FLAG_MIN if names[best] == 'arrive' else ARROW_MIN) and scores[best] - max(others) >= ARROW_LEAD else ''


# ---- the turn box ---------------------------------------------------------------------------------------------
def find_box(area, w: int, h: int) -> tuple[int, int, int, int] | None:
  """(left, top, right, bottom) of the box once it is in its place; None without one or while it slides in."""
  step = 4
  dark = (area[::step, ::step] < BLACK).astype(np.uint8)
  dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
  dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((11, 11), np.uint8))
  count, _, stats, _ = cv2.connectedComponentsWithStats(dark)
  if count < 2:
    return None
  x, top, bw, bh = (int(v) * step for v in stats[1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA])), :4])
  if bw < .3 * w or bh < .08 * h:
    return None
  # On the dark map the box joins the screen's black corner, so its left and top are where it rests.
  if x > .022 * w or abs(x + bw - BOX_RIGHT * w) > .015 * w:
    return None
  return round(BOX_LEFT * w), round(BOX_TOP * h), round(BOX_RIGHT * w), top + bh


def _rounded(box):
  """The box with the map outside its rounded corners blacked out."""
  r = int(.115 * box.shape[1])
  out = box.copy()
  if min(box.shape) < 2 * r:
    return out
  ys, xs = np.mgrid[0:r, 0:r]
  outside = (r - xs) ** 2 + (r - ys) ** 2 > (r - 6) ** 2
  for flip_y in (1, -1):
    for flip_x in (1, -1):
      out[::flip_y, ::flip_x][:r, :r][outside] = 0
  return out


def _hairline(box) -> int | None:
  """The row of the line above "and then", if the box has one."""
  middle = box[60:-30, int(.08 * box.shape[1]):int(.92 * box.shape[1])]
  if not middle.size:
    return None
  low, high = middle.min(1), middle.max(1)
  rows = np.flatnonzero((low > 22) & (high < 130) & (high - low < 12))
  return 60 + int(rows[0]) if len(rows) else None


def _lanes(row) -> tuple:
  height = row.shape[0]
  every = components(row, GREY, 6)
  marks = [c for c in every if c[3] >= .7 * height]
  if (height < 45 or len(marks) < 2 or any(c[2] >= 9 for c in every if c[3] < .7 * height) or
      np.median([b[0] - a[0] - a[2] for a, b in zip(marks, marks[1:], strict=False)]) <= .6 * height):
    return ()
  lanes = tuple((read_arrow(c[4]), bool(np.percentile(c[4][c[4] > GREY], 60) > 200)) for c in marks)
  return lanes if len(lanes) <= 8 and all(direction for direction, _ in lanes) else ()   # one unknown lane would be drawn wrong


def read_turn(area, w: int, h: int) -> Turn | None:
  box = find_box(area, w, h)
  if box is None:
    return None
  left, top, right, bottom = box
  inset = round(BOX_INSET * w)
  image = _rounded(area[top:bottom, left:right])[14:-14, inset:-inset]
  line = _hairline(image)
  if line is not None:
    image = image[:line - 2]
  rows = runs((image > GREY).any(1), min_len=12, min_gap=4)
  if not rows:
    return None
  head = image[rows[0][0]:rows[0][1]]
  words = runs((head > INK).any(0), min_gap=12)
  if len(words) < 2:
    return None
  distance = parse_distance(read_line(head[:, words[1][0]:]))
  if distance is None:
    return None   # "Proceed to route" and anything else that is not a turn
  lanes, road, unread = (), [], []
  for start, end in rows[1:]:
    row = image[start:end]
    if found := _lanes(row):
      lanes = found
    else:
      text, whole = read_road(row)
      if text:
        road.append(text)
      if not whole:
        unread.append(row.copy())
  mark = head[:, words[0][0]:words[0][1]]
  arrow = read_arrow(mark)
  # "I-15 N » Salt Lake City" as phones word it, which navigation splits into the road and where it leads.
  name = re.sub(r'\s*››\s*', ' toward ', ' '.join(road).replace(' •', '')).removesuffix(' toward ').strip()
  return Turn(arrow, distance, name, lanes, None if arrow else mark.copy(), tuple(unread))


# ---- the arrival card -----------------------------------------------------------------------------------------
def read_arrival(image) -> Arrival | None:
  if np.median(image) > 127:
    image = 255 - image
  image = np.where(image > 175, image, 0).astype(np.uint8)   # drops map labels under the card
  lines = [read_line(image[a:b], 'Regular') for a, b in runs((image > INK).any(1), min_len=12, min_gap=4)]
  # The gap after a 1 can pass for a space: "13" reads as "1 3".
  text = _units(re.sub(r'(?<=\d) (?=\d)', '', lines[-1]).replace('•', ' ')) if len(lines) >= 2 else ''
  found = re.fullmatch(r'(?:(\d+)\s*hr?\s*)?(\d+)\s*min\s+(\d+(?:\.\d+)?)\s*(mi|ft|km|m)', text.strip())
  if found is None:
    return None
  return Arrival(float(found[3]) * METERS[found[4]], 60. * (60 * int(found[1] or 0) + int(found[2])))


def read_screen(luma) -> Screen:
  """What a CarPlay frame's luma plane (video range) shows."""
  h, w = luma.shape
  turn = read_turn(FULL_RANGE[luma[:int(h * BOX_AREA[0]), :int(w * BOX_AREA[1])]], w, h)
  if turn is None:
    return Screen()
  return Screen(turn, read_arrival(FULL_RANGE[luma[int(h * CARD[0]):int(h * CARD[1]), int(w * CARD[2]):int(w * CARD[3])]]))


# ---- to navigation --------------------------------------------------------------------------------------------
MANEUVERS = {'left': ('turn', 'left'), 'right': ('turn', 'right'), 'slightLeft': ('turn', 'slightLeft'),
             'slightRight': ('turn', 'slightRight'), 'straight': ('continue', 'straight'), 'arrive': ('arrive', '')}
GONE_S = 4.          # the box hides for a moment between steps
TOTALS_S = 60.       # how long the last arrival time stands in for a card that could not be read
READ_EVERY_S = 1.
MAX_ERRORS = 5       # failed reads in a row


def junction_distance(before: float, now: float) -> float | None:
  """Waze drops the rest of a tenth of a mile, so as 0.3 mi becomes 0.2 the turn is still 0.3 away. Feet are not cut."""
  tenths = now / TENTH_MILE
  if abs(before - now - TENTH_MILE) > 1. or abs(tenths - round(tenths)) > .01:
    return None
  return before


class WazeGuidance(HeadUnitGuidance):
  """Waze's steps as phone guidance. Navigation acts on a turn only once the comma's own map confirms it."""
  def __init__(self, publisher=None, log: Callable[[str], None] = print, trace=None, **kwargs):
    super().__init__(publisher, source=WAZE_SCREEN_SOURCE, log=log, **kwargs)
    self.trace = trace
    self.turn: Turn | None = None
    self.pending: Turn | None = None
    self.junction: float | None = None   # the turn's real distance, when more is known than Waze shows
    self.gone_since: int | None = None
    self.totals: tuple[dict, int] = ({}, 0)   # and when they were read

  def _foreign(self, now: int) -> bool:
    from openpilot.starpilot.navigation.phone import _read
    old = _read(self.publisher.path)
    # Another app's CarPlay route that has ended does not hold Waze back; a companion app's pause between prompts does.
    return not (old is not None and old.get('source') == CARPLAY_SOURCE and not old['active']) and super()._foreign(now)

  def _note(self, name: str, **fields) -> None:
    if self.trace is not None:
      self.trace.event(name, **fields)

  def update(self, screen: Screen) -> None:
    """The latest read, about once a second; an unchanged picture is given again."""
    with self.lock:
      if self.closed:
        return
      now, turn = self.clock(), screen.turn
      if turn is None:
        self.pending = None
        self.gone_since = now if self.gone_since is None else self.gone_since
        if self.turn is not None and now - self.gone_since >= GONE_S * 1e9:
          self.turn, self.step, self.position, self.totals = None, {}, {}, ({}, 0)
          self._note('waze_end')
          self._end()
        return
      self.gone_since = None
      same = self.turn is not None and (turn.arrow, turn.road) == (self.turn.arrow, self.turn.road)
      if same and turn.distance == self.turn.distance:
        self.pending = None
        if self.published is None:   # expired at a long stop, or another app had the handoff
          self.junction = None       # true when the reading changed, not now
        self._read_totals(screen.arrival)
        if self.published is None:
          self._publish()
        else:
          self._publish_totals()
        return
      if not same or turn.distance > self.turn.distance:
        # A new step, or one that moved away: shown once two reads agree, since the box may be mid-change.
        if self.pending is None or (turn.arrow, turn.road) != (self.pending.arrow, self.pending.road) or turn.distance > self.pending.distance:
          self.pending = turn
          return
      self.pending = None
      self._accept(turn, screen.arrival, new=not same)

  def _accept(self, turn: Turn, arrival: Arrival | None, new: bool) -> None:
    kind, modifier = MANEUVERS.get(turn.arrow, ('', ''))
    self.junction = None if new else junction_distance(self.turn.distance, turn.distance)
    self.turn = turn
    self.step = {'maneuverType': kind, 'maneuverModifier': modifier,
                 'roadName': '' if kind == 'arrive' else turn.road,   # the destination's name stays on the phone
                 'lanes': [{'active': lit, 'directions': [direction], 'activeDirection': direction if lit else ''}
                           for direction, lit in turn.lanes]}
    self._read_totals(arrival)
    if self.trace is not None and (new or self.trace.distance_due()):
      self.trace.steps += new
      self._note('waze_step' if new else 'waze_distance', **self.step, **self.position)
      if new:
        for picture in (turn.unknown, *(turn.unread if kind != 'arrive' else ())):   # nor is the destination's name saved
          if picture is not None and (png := cv2.imencode('.png', picture))[0]:
            self.trace.picture(png[1].tobytes())
    was = self.published is not None
    self._publish()
    if self.published is not None and not was and self.trace is not None:
      self.trace.published += 1

  def _read_totals(self, arrival: Arrival | None) -> None:
    if arrival is not None:
      self.totals = {'remainingMeters': round(arrival.meters), 'remainingSeconds': round(arrival.seconds)}, self.clock()
    totals, read = self.totals
    self.position = {'distanceMeters': round(self.turn.distance, 1),
                     **({} if self.junction is None else {'junctionMeters': round(self.junction, 1)}),
                     **(totals if self.clock() - read <= TOTALS_S * 1e9 else {})}

  def _publish_totals(self) -> None:
    """New totals beside an unchanged distance, which keeps its time: navigation counts it down from when it was read."""
    from openpilot.starpilot.navigation.phone import observation_limit
    old, observed = self.published
    fields = {**self.payload(), 'session': self.session, 'sequence': old['sequence'], 'active': True}
    age = self.clock() - observed
    if fields == old or age > observation_limit(fields):
      return
    self.sequence += 1
    fields['sequence'] = self.sequence
    # Refused when another app has taken the handoff; the next read goes through _publish, which waits for it.
    self.published = (fields, observed) if self._send(fields, age / 1e6) else None

  def payload(self) -> dict:
    fields = super().payload()
    if 'distanceMeters' in fields and 'junctionMeters' in self.position:
      fields['junctionMeters'] = self.position['junctionMeters']
    if not self.step.get('maneuverType') and not self.step.get('roadName'):
      fields['instruction'] = 'Next turn'
    if self.step.get('lanes'):
      fields['lanes'] = self.step['lanes']
    return fields


def carplay_frames():
  from msgq.visionipc import VisionIpcClient
  from openpilot.starpilot.system.phone_projection.ipc import VIPC_NAME
  from openpilot.starpilot.system.phone_projection.video import CARPLAY_STREAM
  return VisionIpcClient(VIPC_NAME, CARPLAY_STREAM, True)


class WazeReader:
  """A quiet thread that reads the CarPlay picture while Waze is the iPhone's navigation app."""
  def __init__(self, guidance: WazeGuidance, log: Callable[[str], None] = print, client_factory=carplay_frames):
    self.guidance, self.log, self.client_factory = guidance, log, client_factory
    self.stop = threading.Event()
    self.paused = False   # the phone's picture is hidden and not decoded
    self.reads, self.spent = 0, 0.
    self.thread = threading.Thread(target=self._run, name='projection-waze', daemon=True)

  def start(self) -> WazeReader:
    self.thread.start()
    return self

  def close(self) -> None:
    self.stop.set()
    self.guidance.close()

  def _run(self) -> None:
    # At normal priority on purpose: a background thread paused while it holds Python's lock would stall the phone's sound.
    failed = 0
    try:
      cv2.setNumThreads(1)
      client, screen = self.client_factory(), None
      while not self.stop.wait(READ_EVERY_S):
        try:
          if self.paused:
            self._frame(client)   # an old picture left waiting must not be read when it shows again
            screen = Screen() if screen is not None else None   # ends the step instead of holding an old one
          else:
            screen = self._read(client) or screen
          if screen is not None:
            self.guidance.update(screen)
          failed = 0
        except Exception as error:   # one odd picture is skipped
          failed += 1
          if failed == 1:
            self.log(f"waze: picture not read: {type(error).__name__}: {error}")
          if failed >= MAX_ERRORS:
            raise
    except Exception as error:   # reading a picture must never cost CarPlay
      self.log(f"waze: stopped reading: {type(error).__name__}: {error}")
      self.guidance.close()
    finally:
      if self.reads:
        self.log(f"waze: {self.reads} pictures, {1000 * self.spent / self.reads:.0f} ms each")

  @staticmethod
  def _frame(client):
    # Never wait for a frame here: the wait could hold up the thread carrying the phone's sound and picture.
    return client.recv(timeout_ms=0) if client.is_connected() or client.connect(False) else None

  def _read(self, client) -> Screen | None:
    started = time.thread_time()
    frame = self._frame(client)
    if frame is None:
      return None
    luma = np.frombuffer(frame.data, np.uint8, frame.stride * frame.height).reshape(frame.height, frame.stride)[:, :frame.width]
    screen = read_screen(luma)
    self.reads, self.spent = self.reads + 1, self.spent + time.thread_time() - started
    return screen
