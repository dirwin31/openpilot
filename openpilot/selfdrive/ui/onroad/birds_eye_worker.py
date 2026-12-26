"""Build map geometry in a helper process that stays available until its parent closes the request pipe."""

import math
import os
import pickle
import struct
import subprocess
import sys
import threading

import numpy as np

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem

MAP_CELL = 100.0          # m: map lines are drawn in cells this size, only those in front of the car
MAP_EDGE_KEY = 10         # layer key offset for the gap around a bridge deck
MAP_TUNNEL_KEY = 20       # road class + this: a tunnel, drawn faint and under everything
MAP_DECK_KEY = 100        # level * this + road class: a bridge deck at that level, drawn over the ground roads;
                          # + MAP_EDGE_KEY its shadowed edge
MAP_DECK_LEVELS = 3       # bridges stacked deeper than this share the top level
MAP_DECK_EDGE = 0.7       # m of gap each side of a bridge deck
MAP_TUNNEL_SCALE = 0.7    # a tunnel's width, as a share of its class's
BRIDGE, TUNNEL = 1, 2     # road_tiles line flags (not imported: this module runs alone in the helper process)
OPEN_START, OPEN_END = 64, 128  # added to a line's flags by round_roads: that end gets a round tip
ROUND_FROM = math.radians(6.0)  # a road bending less than this at a point is left alone
ROUND_STEP = math.radians(20.0)  # a rounded corner turns about this much at each of its points
ROUND_CUT_M = 12.0        # m: a corner's curve starts at most this far before it ...
ROUND_OFF_M = 0.8         # ... and passes this close to it on a gentle bend ...
ROUND_OFF_SHARE = 0.35    # ... or within this share of the road's width at a street corner
ROUND_CORNER = (math.radians(30.0), math.radians(60.0))  # what counts as the one and as the other
ROUND_JOIN = 0.27         # two roads meeting end to end within about this angle (rad) run straight on: no tip there
ROUND_TIP = ((1.0, 0.3), (0.72, 0.72))  # (along, across) of a round tip's rows, in half widths, from the tip back
ROUTE_SNAP_M = 20.0                            # m: the route is moved onto the map road it follows, within this
ROUTE_SNAP_AMBIGUOUS = (3.0, 10.0)             # m: another road this much farther and this far from the best is a tie
ROUTE_SNAP_COS = math.cos(math.radians(35.0))  # and only onto a road heading within this of the route's
ROUTE_SNAP_HOLD_M = 8.0   # m: a stretch with no road to snap to keeps its neighbours' shift this far, then eases off
ROUTE_SNAP_EASE_M = 16.0
ROUTE_SHIFT_SIGMA_M = 8.0  # m: the shift onto the road changes no faster than this, so the line never jogs
ROUTE_SMOOTH_SIGMA_M = 4.0  # m: smooths the coarse route points and the road's own corners
ROUTE_DASH = (14.0, 9.0)   # m: dash period and lit length, shown while the GPS placement is approximate
ROUTE_LOCK_Y = 8.0         # m: once snapped onto the car's road, the route is at most this far from the car's lane
ROUTE_LOCK_ANGLE = math.radians(30.0)
ROUTE_LOCK_HOLD = 30.0     # m ahead: the route runs through the car's lane up to here,
ROUTE_LOCK_FADE = 150.0    # then eases back to its place on the map by here, so turns ahead stay where they are
ROUTE_LOCK_TAU = 0.4       # s: how quickly the shift follows when it locks, moves or lets go
HELPER_NICE = 10
_HEAD = struct.Struct("<I")


# ---- map cells ----------------------------------------------------------------------------------

def densify(line: np.ndarray, step: float) -> np.ndarray:
  """The polyline with segments longer than `step` split evenly."""
  steps = np.linalg.norm(np.diff(line, axis=0), axis=1)
  if not steps.size or steps.max() <= step:
    return line
  dense = [line[:1]]
  for a, b, d in zip(line[:-1], line[1:], steps, strict=True):
    n = max(1, math.ceil(d / step))
    dense.append(a + np.outer(np.arange(1, n + 1) / n, b - a))
  return np.concatenate(dense)


def cuts(line: np.ndarray, length: float) -> list[tuple[int, int]]:
  """Row ranges [lo, hi) of pieces about `length` long, each sharing its last row with the next one's first."""
  along = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))
  bounds = np.searchsorted(along, np.arange(length, along[-1], length))
  edges = [0, *sorted(set(bounds.tolist()) - {0, line.shape[0] - 1}), line.shape[0] - 1]
  return [(lo, hi + 1) for lo, hi in zip(edges[:-1], edges[1:], strict=True) if hi > lo]


def ribbon(points: np.ndarray, half: float) -> tuple[np.ndarray, np.ndarray]:
  """The two sides of a line `half` to each side of it, mitred so the road keeps its width through a bend."""
  step = np.diff(points, axis=0)
  length = np.hypot(step[:, 0], step[:, 1])
  unit = step / np.maximum(length, 1e-6)[:, None]
  if len(length) and length.min() <= 1e-6:  # a repeated point has no direction: it takes the one before it
    unit = unit[np.maximum.accumulate(np.where(length > 1e-6, np.arange(len(length)), 0))]
  tangent = np.vstack((unit[:1], unit)) + np.vstack((unit, unit[-1:]))
  size = np.hypot(tangent[:, 0], tangent[:, 1])
  tangent *= (half / (np.maximum(size, 1e-6) * np.clip(size / 2, 0.67, 1.0)))[:, None]
  normal = np.stack((-tangent[:, 1], tangent[:, 0]), axis=1)
  return points + normal, points - normal


def round_corners(points: np.ndarray, offsets: np.ndarray, width: float) -> tuple[np.ndarray, np.ndarray]:
  """Many polylines (points in meters, line start offsets) with each corner replaced by a short curve. Map lines are
  sparse points joined by straight pieces, so a street corner is a spike and a curving road a row of kinks. The curve
  stays close to the corner it replaces, so side streets still meet the road. One vectorized pass for a whole tile."""
  count = len(points)
  p = np.asarray(points, dtype=np.float64)
  inner = np.ones(count, bool)
  inner[offsets[:-1]] = inner[offsets[1:] - 1] = False
  at = np.flatnonzero(inner)
  if not len(at):
    return p, offsets
  back, ahead = p[at] - p[at - 1], p[at + 1] - p[at]
  len_back, len_ahead = np.hypot(back[:, 0], back[:, 1]), np.hypot(ahead[:, 0], ahead[:, 1])
  room = np.minimum(len_back, len_ahead)
  back /= np.maximum(len_back, 1e-6)[:, None]
  ahead /= np.maximum(len_ahead, 1e-6)[:, None]
  turn = np.arccos(np.clip((back * ahead).sum(axis=1), -1.0, 1.0))
  bent = (turn > ROUND_FROM) & (room > 0.5)
  at, back, ahead, turn, room = at[bent], back[bent], ahead[bent], turn[bent], room[bent]
  off = np.interp(turn, ROUND_CORNER, (min(ROUND_OFF_M, ROUND_OFF_SHARE * width), ROUND_OFF_SHARE * width))
  cut = np.minimum(np.minimum(ROUND_CUT_M, 0.5 * room), off / (0.5 * np.sin(turn / 2)))
  pieces = np.ones(count, np.intp)
  pieces[at] = np.maximum(np.rint(turn / ROUND_STEP), 1).astype(np.intp) + 1
  first = np.cumsum(pieces) - pieces
  out = np.repeat(p, pieces, axis=0)
  size = pieces[at]
  row = np.repeat(np.arange(len(at)), size)
  k = np.arange(len(row)) - np.repeat(np.cumsum(size) - size, size)
  t = (k / (size[row] - 1))[:, None]
  # A quadratic curve from `cut` before the corner to `cut` after it, pulled toward the corner itself.
  out[np.repeat(first[at], size) + k] += cut[row][:, None] * (t * t * ahead[row] - (1 - t) ** 2 * back[row])
  ends = np.append(first, len(out))
  return out, ends[offsets].astype(offsets.dtype)


def open_ends(lines: dict, widths: dict) -> dict:
  """{road class: per line OPEN_START / OPEN_END} for the line ends nothing else covers: dead ends, and roads meeting
  end to end at an angle, where two square ends leave a notch. One tip, on the widest road there, closes it.
  lines: tile-unit points, so shared points are equal."""
  parts = [(c, np.asarray(p), np.asarray(o), widths.get(c, 4.0)) for c, (p, o) in lines.items() if len(o) > 1]
  if not parts:
    return {}
  points = np.concatenate([p for _, p, _, _ in parts]).astype(np.float64)
  width = np.repeat([w for *_, w in parts], [len(p) for _, p, _, _ in parts])
  base = np.cumsum([0] + [len(p) for _, p, _, _ in parts])
  starts = np.concatenate([o[:-1] + b for (_, _, o, _), b in zip(parts, base[:-1], strict=True)])
  stops = np.concatenate([o[1:] - 1 + b for (_, _, o, _), b in zip(parts, base[:-1], strict=True)])
  _, place = np.unique(np.round(points).astype(np.int64) @ (1 << 24, 1), return_inverse=True)
  place = place.ravel()
  through, widest, facing = np.zeros(place.max() + 1), np.zeros(place.max() + 1, np.intp), np.ones(place.max() + 1)
  inner = np.ones(len(points), bool)
  inner[starts] = inner[stops] = False
  np.maximum.at(through, place[inner], width[inner])
  ends, inward = np.concatenate((starts, stops)), np.concatenate((starts + 1, stops - 1))
  away = points[ends] - points[inward]
  away /= np.maximum(np.hypot(away[:, 0], away[:, 1]), 1e-6)[:, None]
  order = np.argsort(width[ends], kind='stable')
  widest[place[ends][order]] = order  # the last one written, so the widest, stays
  first = widest[place[ends]]
  same = width[ends] >= width[ends][first]
  np.minimum.at(facing, place[ends][same], (away * away[first]).sum(axis=1)[same])
  straight = facing[place[ends]] < -math.cos(ROUND_JOIN)
  low, high = points.min(axis=0), points.max(axis=0)
  clipped = ((points[ends] <= np.maximum(low, 0) + 1) | (points[ends] >= high - 1)).any(axis=1)  # goes on in the next tile
  tip = (first == np.arange(len(ends))) & ~(clipped | straight | (through[place[ends]] >= width[ends]))
  flags = tip[:len(starts)] * OPEN_START + tip[len(starts):] * OPEN_END
  sizes = np.cumsum([len(o) - 1 for _, _, o, _ in parts])[:-1]
  return {c: f.astype(np.uint8) for (c, *_), f in zip(parts, np.split(flags, sizes), strict=True)}


def round_roads(lines: dict, flags: dict, widths: dict, unit: float) -> tuple[dict, dict]:
  """A road tile's (lines, flags) with rounded corners and its open ends marked. unit: meters per tile unit."""
  tips = open_ends(lines, widths)
  rounded, marked = {}, dict(flags)
  for road_class, (points, offsets) in lines.items():
    smooth, starts = round_corners(np.asarray(points, np.float64) * unit, np.asarray(offsets), widths.get(road_class, 4.0))
    rounded[road_class] = (smooth / unit).astype(np.float32), starts
    if road_class in tips:
      held = flags.get(road_class)
      marked[road_class] = tips[road_class] | held if held is not None and len(held) == len(tips[road_class]) else tips[road_class]
  return rounded, marked


def _with_tips(line: np.ndarray, left: np.ndarray, right: np.ndarray, flags: int) -> tuple:
  """The line and its two sides, longer by a round tip at each end marked open."""
  rows = [(line, left, right)]
  for flag, end in ((OPEN_START, 0), (OPEN_END, -1)):
    if not flags & flag:
      continue
    side = left[end] - line[end]
    out = np.array((-side[1], side[0])) if end == 0 else np.array((side[1], -side[0]))
    shape = np.array(ROUND_TIP if end == 0 else ROUND_TIP[::-1])
    middle = line[end] + shape[:, :1] * out
    tip = middle, middle + shape[:, 1:] * side, middle - shape[:, 1:] * side
    rows = [tip, *rows] if end == 0 else [*rows, tip]
  return tuple(np.concatenate(part) for part in zip(*rows, strict=True)) if len(rows) > 1 else rows[0]


def line_keys(road_class: int, flags: int = 0, layer: int = 0) -> tuple[int, int | None, float, float]:
  """Return the fill and shadow keys, width scale and shadow width in meters."""
  if flags & TUNNEL:
    return MAP_TUNNEL_KEY + road_class, None, MAP_TUNNEL_SCALE, 0.0
  if flags & BRIDGE:
    base = MAP_DECK_KEY * min(max(int(layer), 1), MAP_DECK_LEVELS)
    return base + road_class, base + MAP_EDGE_KEY + road_class, 1.0, MAP_DECK_EDGE
  return road_class, None, 1.0, 0.0


def key_order(key: int) -> tuple:
  """Draw tunnels, ground roads and bridge decks in order, with major roads on top."""
  level, rest = divmod(key, MAP_DECK_KEY)
  if rest >= MAP_TUNNEL_KEY:
    return -1, 1, -(rest - MAP_TUNNEL_KEY)
  return level, 0 if rest >= MAP_EDGE_KEY else 1, -(rest % MAP_EDGE_KEY)


def map_cells_data(lines, widths: dict) -> tuple:
  """(centres, radii, layers) of a tile's lines as ribbons of their class's width, cut into MAP_CELL pieces.

  lines: (road class, points) or (road class, points, flags, layer). layers: in draw order (key_order),
  [(layer key, [(cell index, float32 triangle strip)])]. Each cell's lines of one key are joined by degenerate
  triangles into one strip, so a cell costs one draw call per key. Plain arrays only, so the result crosses the process
  boundary; the renderer adds its draw-call pointers."""
  pieces: dict[tuple[int, int], dict[int, list]] = {}
  for road_class, line, *info in lines:
    fill_key, edge_key, scale, edge = line_keys(road_class, *info)
    dense = densify(np.asarray(line, dtype=np.float64), MAP_CELL / 2)
    # The ribbon is built on the whole line and then cut, so pieces meet edge to edge on curves.
    half = widths.get(road_class, 4.0) * scale / 2
    left, right = ribbon(dense, half)
    if edge_key is None and info and info[0] & (OPEN_START | OPEN_END):
      dense, left, right = _with_tips(dense, left, right, info[0])
    edge_left, edge_right = ribbon(dense, half + edge) if edge_key is not None else (None, None)
    for lo, hi in cuts(dense, MAP_CELL):
      cell = tuple(np.floor(dense[lo:hi].mean(axis=0) / MAP_CELL).astype(int).tolist())
      pieces.setdefault(cell, {}).setdefault(fill_key, []).append((dense[lo:hi], left[lo:hi], right[lo:hi]))
      if edge_key is not None:
        pieces[cell].setdefault(edge_key, []).append((dense[lo:hi], edge_left[lo:hi], edge_right[lo:hi]))
  cells = sorted(pieces)
  centres = (np.array(cells, dtype=np.float64).reshape(-1, 2) + 0.5) * MAP_CELL
  widest = (max(widths.values()) if widths else 4.0) + 2 * MAP_DECK_EDGE
  radii = np.array([max(float(np.abs(np.concatenate([p[0] for ps in pieces[c].values() for p in ps]) - centre).max()) * math.sqrt(2), 1.0)
                    for c, centre in zip(cells, centres, strict=True)]) + widest
  layers = []
  # Ground fills join at crossings. Each bridge deck and its shadow are drawn above them.
  keys = {c for _, c_lines in pieces.items() for c in c_lines}
  for road_class in sorted(keys, key=key_order):
    layer = []
    for i, cell in enumerate(cells):
      group = pieces[cell].get(road_class)
      if not group:
        continue
      strips = [bem.strip_points(left, right) for _, left, right in group]
      joined = [strips[0]]
      for strip in strips[1:]:
        joined += [joined[-1][-1:], strip[:1], strip]  # zero-area triangles bridge to the next piece
      layer.append((i, np.ascontiguousarray(np.concatenate(joined), dtype=np.float32)))
    layers.append((road_class, layer))
  return centres, radii, layers


# ---- the route ----------------------------------------------------------------------------------

def resample(line: np.ndarray, step: float) -> np.ndarray:
  """The polyline as points evenly `step` apart along it, ends kept."""
  line = np.asarray(line, dtype=np.float64)
  along = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))
  if along[-1] <= step:
    return line.copy()
  s = np.append(np.arange(0.0, along[-1], step), along[-1])
  if s[-1] - s[-2] < step * 0.25:
    s = np.delete(s, -2)
  return np.column_stack((np.interp(s, along, line[:, 0]), np.interp(s, along, line[:, 1])))


def _gaussian(values: np.ndarray, sigma: float, ends: str) -> np.ndarray:
  """Gaussian smoothing along rows (evenly spaced samples). ends='edge' holds the end values; 'line' extends the
  line straight past its ends (point reflection), so straight ends stay put and the ends never move."""
  if sigma <= 0 or len(values) < 3:
    return values
  half = max(1, min(int(math.ceil(3 * sigma)), len(values) - 1))
  kernel = np.exp(-0.5 * (np.arange(-half, half + 1) / sigma) ** 2)
  kernel /= kernel.sum()
  if ends == 'line':
    head = 2 * values[:1] - values[half:0:-1]
    tail = 2 * values[-1:] - values[-2:-half - 2:-1]
  else:
    head = np.repeat(values[:1], half, axis=0)
    tail = np.repeat(values[-1:], half, axis=0)
  padded = np.concatenate((head, values, tail))
  out = np.empty_like(values)
  for c in range(values.shape[1]):
    out[:, c] = np.convolve(padded[:, c], kernel, mode='valid')
  return out


def match_route(lines, parts, step: float | None = None, oneway=None) -> list:
  """Each route line moved onto the map road it follows (within ROUTE_SNAP_M, heading within ROUTE_SNAP_COS).

  `oneway` (per part, a bool per segment) marks one-way roads: the route snaps onto one only in its direction, so it
  never lands on the opposite carriageway of a divided road.

  `step` is the line's point spacing when evenly spaced: the shift is then eased by distance, gaps with no road keep
  their neighbours' shift for a while, and it changes no faster than ROUTE_SHIFT_SIGMA_M, so the line doesn't jog
  where the nearest road segment changes."""
  if not parts:
    return lines
  segs = np.concatenate(parts)
  one = np.concatenate(oneway) if oneway is not None and len(oneway) == len(parts) else np.zeros(len(segs), bool)
  if len(one) != len(segs):
    one = np.zeros(len(segs), bool)
  seg_lo, seg_hi = segs.min(axis=1), segs.max(axis=1)
  out = []
  for line in lines:
    if len(line) < 2:
      out.append(line)
      continue
    d = np.gradient(line, axis=0)
    d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-6)[:, None]
    offset = np.zeros_like(line)
    ok = np.zeros(len(line), dtype=bool)
    for lo in range(0, len(line), 16):  # short runs, each against only the segments boxed around it
      p, pd = line[lo:lo + 16], d[lo:lo + 16]
      inside = np.all((seg_hi > p.min(axis=0) - ROUTE_SNAP_M) & (seg_lo < p.max(axis=0) + ROUTE_SNAP_M), axis=1)
      if not inside.any():
        continue
      a, b = segs[inside, 0], segs[inside, 1]
      ab = b - a
      length2 = np.maximum((ab ** 2).sum(axis=1), 1e-9)
      unit = ab / np.sqrt(length2)[:, None]
      t = np.clip(((p[:, None, :] - a[None]) * ab[None]).sum(axis=2) / length2[None], 0.0, 1.0)
      foot = a[None] + t[..., None] * ab[None]
      dist = np.hypot(*(foot - p[:, None, :]).transpose(2, 0, 1))
      cosd = pd @ unit.T
      # a road the other way (a cross street, or a one-way road against the route) is never picked
      dist[np.where(one[inside][None, :], cosd, np.abs(cosd)) < ROUTE_SNAP_COS] = np.inf
      best = dist.argmin(axis=1)
      rows = np.arange(len(p))
      near = dist[rows, best]
      # Two roads both plausible (parallel roads, a frontage road): leave the route where it is, as nav apps do.
      tie = (dist <= near[:, None] + ROUTE_SNAP_AMBIGUOUS[0]) & \
            (np.hypot(*(foot - foot[rows, best][:, None, :]).transpose(2, 0, 1)) > ROUTE_SNAP_AMBIGUOUS[1])
      hit = (near < ROUTE_SNAP_M) & ~tie.any(axis=1)
      ok[lo:lo + 16] = hit
      offset[lo:lo + 16][hit] = foot[rows[hit], best[hit]] - p[hit]
    if not ok.any():
      out.append(line)
      continue
    if step is None:
      kernel = np.ones(9) / 9
      for c in (0, 1):
        offset[:, c] = np.convolve(np.pad(offset[:, c], 4, mode='edge'), kernel, mode='valid')
      out.append(line + offset)
      continue
    s = np.arange(len(line)) * step
    hits = np.flatnonzero(ok)
    if len(hits) < len(line):
      # Corners and junctions have no road heading the route's way: carry the shift across them, not back to zero.
      for c in (0, 1):
        offset[:, c] = np.interp(s, s[hits], offset[hits, c])
    # A straight navigation leg gets one lateral correction across parallel streets and lane splits.
    heading = np.unwrap(np.arctan2(d[:, 1], d[:, 0]))
    start = 0
    while start < len(line):
      end = start + 1
      while end < len(line) and abs(heading[end] - heading[start]) < math.radians(4):
        end += 1
      if (end - start) * step >= 40 and ok[start:end].any():
        normal = np.array((-d[start, 1], d[start, 0]))
        shifts = offset[start:end] @ normal
        offset[start:end] = np.median(shifts[ok[start:end]]) * normal
      start = end
    if len(hits) < len(line):
      near = s[hits]
      at = np.searchsorted(near, s)
      gap = np.minimum(np.abs(s - near[np.clip(at - 1, 0, len(hits) - 1)]), np.abs(s - near[np.clip(at, 0, len(hits) - 1)]))
      offset *= np.clip(1.0 - (gap - ROUTE_SNAP_HOLD_M) / ROUTE_SNAP_EASE_M, 0.0, 1.0)[:, None]
    out.append(line + _gaussian(offset, ROUTE_SHIFT_SIGMA_M / step, 'edge'))
  return out


def route_pieces(lines, parts, step: float, oneway=None) -> list:
  """[(points, dash mask)] of the route lines, evenly resampled, snapped onto the map's roads and smoothed."""
  dense = [resample(line, step) for line in lines if len(line) >= 2]
  pieces = []
  for points in match_route(dense, parts, step, oneway):
    points = _gaussian(points, ROUTE_SMOOTH_SIGMA_M / step, 'line')
    along = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    pieces.append((points, (along % ROUTE_DASH[0]) < ROUTE_DASH[1]))
  return pieces


def route_traffic(line, places, count: int, step: float, traffic) -> list:
  """[(first row, last row, level)] of a route line's rows (resample) end to end, by how the route drives: places, where
  the line's points are along the whole route; traffic, ((where it ends there, level), ...)."""
  along = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))
  middle = np.interp((np.arange(count - 1) + 0.5) * step, along, places)
  which = np.minimum(np.searchsorted([end for end, _ in traffic], middle), len(traffic) - 1)
  levels = np.array([level for _, level in traffic])[which]
  ends = np.append(np.flatnonzero(np.diff(levels)) + 1, count - 1).tolist()
  return [(first, last, int(levels[first])) for first, last in zip([0, *ends], ends, strict=False)]


def route_offset_at_car(lines) -> float | None:
  """Sideways meters (car frame, right positive) of the route where it passes the car heading the car's way, or None.

  `lines` are car-frame (x forward, y right) polylines; the nearest crossing of x = 0 within ROUTE_LOCK_Y and
  ROUTE_LOCK_ANGLE counts."""
  found = []
  for line in lines:
    if len(line) < 2:
      continue
    p0, p1 = line[:-1], line[1:]
    dx, dy = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1]
    cross = (p0[:, 0] <= 0.0) & (p1[:, 0] > 0.0)
    if not cross.any():
      continue
    t = -p0[cross, 0] / dx[cross]
    y = p0[cross, 1] + t * dy[cross]
    ok = (np.abs(y) < ROUTE_LOCK_Y) & (np.abs(np.arctan2(dy[cross], dx[cross])) < ROUTE_LOCK_ANGLE)
    found += y[ok].tolist()
  if not found:
    return None
  best = min(found, key=abs)
  if any(abs(y) <= abs(best) + ROUTE_SNAP_AMBIGUOUS[0] and abs(y - best) > ROUTE_SNAP_AMBIGUOUS[1] for y in found):
    return None  # the route passes on both sides (a hairpin, a loop): no single lane to put it in
  return float(best)


def shift_near_car(line: np.ndarray, offset: float) -> np.ndarray:
  """The car-frame route moved `offset` meters left (so a route at y = offset runs through the car), in full up to
  ROUTE_LOCK_HOLD ahead and eased out by ROUTE_LOCK_FADE."""
  delta = np.diff(line, axis=0)
  along = np.r_[0., np.cumsum(np.linalg.norm(delta, axis=1))]
  closest = int(np.argmin(np.hypot(line[:, 0], line[:, 1])))
  u = np.clip((np.abs(along - along[closest]) - ROUTE_LOCK_HOLD) / (ROUTE_LOCK_FADE - ROUTE_LOCK_HOLD), 0., 1.)
  tangent = np.gradient(line, axis=0)
  tangent /= np.maximum(np.linalg.norm(tangent, axis=1), 1e-6)[:, None]
  normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
  return line - normal * (offset * (1. - u * u * (3. - 2. * u)))[:, None]


def maneuver_point(lines, distance):
  """Locate a maneuver by distance along the route from the car's nearest forward segment."""
  best = ROUTE_LOCK_Y ** 2
  point = None
  for line in lines:
    delta = np.diff(line, axis=0)
    length = np.linalg.norm(delta, axis=1)
    if not len(length):
      continue
    t = np.clip(-np.sum(line[:-1] * delta, axis=1) / np.maximum(length ** 2, 1e-9), 0., 1.)
    feet = line[:-1] + delta * t[:, None]
    d2 = np.where(delta[:, 0] > 0.35 * length, np.sum(feet ** 2, axis=1), np.inf)
    i = int(d2.argmin())
    if d2[i] >= best:
      continue
    along = np.r_[0., np.cumsum(length)]
    target = along[i] + t[i] * length[i] + distance
    best = d2[i]
    point = np.array([np.interp(target, along, coord) for coord in line.T]) if target <= along[-1] else None
  return point


# ---- the helper process -------------------------------------------------------------------------

JOBS = {'map_cells': map_cells_data, 'round_roads': round_roads, 'route_pieces': route_pieces}


def _read_exact(fd: int, n: int) -> bytes:
  out = bytearray()
  while len(out) < n:
    chunk = os.read(fd, n - len(out))
    if not chunk:
      raise EOFError
    out += chunk
  return bytes(out)


def _write_all(fd: int, data: bytes) -> None:
  view = memoryview(data)
  while view:
    view = view[os.write(fd, view):]


def _send(fd: int, obj) -> None:
  body = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
  _write_all(fd, _HEAD.pack(len(body)) + body)


def _receive(fd: int):
  return pickle.loads(_read_exact(fd, _HEAD.unpack(_read_exact(fd, _HEAD.size))[0]))


def serve(rfd: int = 0, wfd: int = 1) -> None:
  while True:
    # Wait between cached geometry updates until the next request or parent EOF.
    try:
      name, args = _receive(rfd)
    except EOFError:
      return
    try:
      reply = (True, JOBS[name](*args))
    except Exception as error:
      reply = (False, f"{type(error).__name__}: {error}")
    _send(wfd, reply)


class GeometryHelper:
  """The helper process, started on first use and again after it exits. call() blocks only the calling thread, and
  waits on a pipe, so the render thread keeps the interpreter while the helper works."""

  def __init__(self, command: list[str] | None = None):
    self.command = command or [sys.executable, "-m", __name__]
    self._lock = threading.Lock()
    self._process: subprocess.Popen | None = None

  def call(self, name: str, *args):
    with self._lock:
      for attempt in range(2):
        process = self._process
        if process is None or process.poll() is not None:
          process = self._process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                     close_fds=True)
        try:
          _send(process.stdin.fileno(), (name, args))
          ok, value = _receive(process.stdout.fileno())
        except (OSError, EOFError):
          self._stop()
          if attempt:
            raise
          continue  # the helper exited while handling this call: retry with a new one
        if not ok:
          raise RuntimeError(value)
        return value

  def _stop(self) -> None:
    process, self._process = self._process, None
    if process is not None:
      for pipe in (process.stdin, process.stdout):
        try:
          pipe.close()
        except OSError:
          pass
      if process.poll() is None:
        process.kill()
      process.wait()

  def close(self) -> None:
    with self._lock:
      self._stop()


_helper: GeometryHelper | None = None
_helper_lock = threading.Lock()


def helper() -> GeometryHelper:
  global _helper
  with _helper_lock:
    if _helper is None:
      _helper = GeometryHelper()
    return _helper


def run(name: str, *args):
  """JOBS[name](*args) in the helper process; here, on the calling thread, if the helper can't run it."""
  try:
    return helper().call(name, *args)
  except Exception:
    return JOBS[name](*args)


class LatestJob:
  """Runs the newest submitted job on a background thread; older ones still waiting are dropped."""

  def __init__(self, name: str):
    self._stop = threading.Event()
    self._cond = threading.Condition()
    self._pending = None          # (key, fn)
    self._done: tuple | None = None   # (key, result)
    self._thread = threading.Thread(target=self._run, name=name, daemon=True)
    self._thread.start()

  def submit(self, key, fn) -> None:
    with self._cond:
      if self._stop.is_set() or (self._pending is not None and self._pending[0] == key) or (self._done is not None and self._done[0] == key):
        return
      self._pending = key, fn
      self._cond.notify()

  def close(self) -> None:
    with self._cond:
      self._stop.set()
      self._pending = self._done = None
      self._cond.notify()
    self._thread.join(timeout=0.1)

  def take(self, key):
    """The finished result for `key`, or None."""
    with self._cond:
      return self._done[1] if self._done is not None and self._done[0] == key else None

  def _run(self) -> None:
    while True:
      with self._cond:
        while self._pending is None:
          if self._stop.is_set():
            return
          self._cond.wait()
        job = self._pending
      try:
        result = job[1]()
      except Exception:
        result = None
      with self._cond:
        if self._pending is job:
          self._pending = None
          if result is not None:
            self._done = job[0], result
      del job, result


if __name__ == "__main__":
  try:
    os.nice(HELPER_NICE)  # background work: never ahead of the renderer or the driving processes
  except OSError:
    pass
  serve()
