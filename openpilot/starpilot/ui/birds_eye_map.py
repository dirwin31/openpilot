"""The road network under the 3D drive render: StarPilot's road-line tiles, placed by GPS.

Each tile's lines are built once, in meters north and east of its corner, and placed every frame by a pose, so the
map glides with the car without being rebuilt. Tiles come from disk only; navtilesd downloads them.
"""

from dataclasses import dataclass, field as dataclass_field
import math
from pathlib import Path
import threading
import time

import numpy as np

from openpilot.starpilot.navigation.road_tiles import BRIDGE, DATA_ZOOM, EXTENT, LINK, MAJOR, MINOR, MOTORWAY, ONEWAY, \
  STREET, STREET_LINK, lat_lon, meters_per_tile, tiles_in_radius, world_xy

try:  # to_car and road_at in one native pass each, bit-identical on the comma
  from openpilot.starpilot.ui.native._ribbon import road_at as _native_road_at, to_car as _native_to_car
except ImportError:
  _native_road_at = _native_to_car = None

RADIUS_M = 400.0          # tiles touching this radius around the car are loaded
NEAR_M = 300.0            # tiles this close to the car are drawn
MAX_DEAD_RECKON_S = 1.5
FEED_PERIOD_S = 0.1       # GPS is read at 10 Hz; frames between reads dead-reckon from the last fix
KEYS_PERIOD_S = 0.5
BLEND_TAU_S = 0.25        # a new fix's disagreement with the shown position eases out this fast instead of jumping
BLEND_MAX_M = 15.0        # a bigger disagreement is a real relocation: shown at once
MIN_BEARING_SPEED = 1.5   # m/s: slower than this the GPS bearing is noise, so the last good one is kept
BEARING_TAU_S = 0.55      # the heading eases to the GPS bearing with this time constant ...
BEARING_FAST_TAU_S = 0.18  # ... or this one when they are over 15 degrees apart
BEARING_TRUST_DEG = 2.0   # with the car's own yaw rate, a bearing less accurate than this is followed more slowly
BEARING_START_DEG = 10.0  # a heading first taken from a worse bearing than this is replaced by the first better one
BEARING_LOST_S = 2.0      # so is one held through a GPS gap this long ...
BEARING_WRONG_DEG = 45.0  # ... or this far from the GPS, such as one taken while backing up
TILE_CACHE = 12           # decoded tiles kept: the ring around the car plus a few just left behind
WIDTHS = {MOTORWAY: 3.6, MAJOR: 3.6, STREET: 3.6, LINK: 3.6, MINOR: 3.0}  # m: one lane; the model's lane lines draw the others
ALIGN_X = 12.0            # m ahead: where the map's road is matched to the model's
ALIGN_MAX_Y = 12.0
ALIGN_MAX_ANGLE = math.radians(25.0)
ROUTE_REACH_M = 1500.0    # the route this far around the car is drawn
ROUTE_REBUILD_M = 600.0   # rebuilt once the car is this far from where it was last cut
BUILDING_DRAW_M = 400.0   # building tiles touching this radius around the car are drawn
BUILDING_WALL = (52, 58, 67)     # muted, so the road, path and cars stay the brightest things on screen
BUILDING_ROOF = (77, 85, 96)
BUILDING_LIGHT = (-0.5, -0.6, 0.62)  # (north, east, up) toward the light: walls facing it are brighter


@dataclass(eq=False)
class Anchor:
  x: float                # world tile units of the frame's origin (a tile's top-left corner)
  y: float
  meters: float           # meters per tile here
  lines: tuple            # (road class, (N, 2) meters north/east of the origin)
  segments: np.ndarray    # (M, 2, 2) every line's segments, for alignment
  drawn: object = None    # the renderer's draw data, built with the geometry off the render thread
  info: tuple = ()        # per line (road_tiles flags, layer), parallel to lines; empty for old tiles and the route
  oneway: np.ndarray | None = None  # (M,) bool: the segment is on a one-way road, drawn in its travel direction
  labels: object = None   # StreetLabels: where the tile's named streets can be labeled
  seg_class: np.ndarray | None = None  # (M,) int8: each segment's road class as drawn (turn lanes as streets)
  seg_level: np.ndarray | None = None  # (M,) int8: 1-3 for a segment on a bridge deck at that level, else 0
  line_start: np.ndarray | None = None  # (L + 1,): the first segment of each line
  places: tuple = ()      # of a cut route: where each point of its lines is in the whole one (2.5: halfway from its third to its fourth)

  def oneway_mask(self) -> np.ndarray:
    return self.oneway if self.oneway is not None and len(self.oneway) == len(self.segments) else np.zeros(len(self.segments), bool)

  def class_level(self) -> tuple[np.ndarray, np.ndarray]:
    """(class, deck level) per segment; -1 and 0 for anchors without them (old tiles' classes are still known)."""
    n = len(self.segments)
    cls = self.seg_class if self.seg_class is not None and len(self.seg_class) == n else np.full(n, -1, np.int8)
    level = self.seg_level if self.seg_level is not None and len(self.seg_level) == n else np.zeros(n, np.int8)
    return cls, level


def local_lines(tiles, ax: float, ay: float, meters: float, radius: float = math.inf, info: list | None = None,
                names: list | None = None) -> list:
  """(road class, (N, 2) north/east meters) for each tile line with a point within `radius` of the origin.

  With `info`, each line's (flags, layer) from the tile is appended to it, parallel to the result (0, 0 for tiles
  without them). A turn or slip lane (STREET_LINK) comes back as a STREET: only ramps keep the link style."""
  out = []
  for tile in tiles:
    for road_class, (points, offsets) in tile.lines.items():
      north = (ay - (tile.key.y + points[:, 1] / EXTENT)) * meters
      east = (tile.key.x + points[:, 0] / EXTENT - ax) * meters
      local = np.stack((north, east), axis=1)
      near = np.maximum(np.abs(north), np.abs(east)) < radius
      flags = getattr(tile, 'flags', {}).get(road_class)
      layers = getattr(tile, 'layers', {}).get(road_class)
      tile_names = getattr(tile, 'names', {}).get(road_class)
      for i, (lo, hi) in enumerate(zip(offsets[:-1], offsets[1:], strict=True)):
        if hi - lo >= 2 and near[lo:hi].any():
          line_flags = int(flags[i]) if flags is not None and i < len(flags) else 0
          shown = STREET if road_class == LINK and line_flags & STREET_LINK else int(road_class)
          out.append((shown, local[lo:hi]))
          if info is not None:
            info.append((line_flags, int(layers[i]) if layers is not None and i < len(layers) else 0))
          if names is not None:
            names.append(tile_names[i] if tile_names is not None and i < len(tile_names) else '')
  return out


@dataclass(eq=False)
class StreetLabels:
  """Points along a tile's named streets where a label can sit: north/east meters, the street's compass heading there
  (radians) and its name."""
  points: np.ndarray     # (K, 2)
  headings: np.ndarray   # (K,)
  names: tuple           # (K,) str


LABEL_CLASSES = (MOTORWAY, MAJOR, STREET)  # minor roads (alleys, driveways) and ramps are not labeled
LABEL_STEP_M = 40.0


def street_labels(lines, names) -> StreetLabels:
  """Label points every LABEL_STEP_M along each named street, built once per tile off the render thread, in one
  vectorized pass (a tile holds thousands of lines; a per-line loop held the GIL for tens of ms on the device)."""
  keep = [(line, name) for (road_class, line), name in zip(lines, names, strict=True)
          if name and road_class in LABEL_CLASSES and len(line) >= 2]
  if not keep:
    return StreetLabels(np.zeros((0, 2)), np.zeros(0), ())
  sizes = np.array([len(line) for line, _ in keep])
  pts = np.concatenate([np.asarray(line, dtype=np.float64) for line, _ in keep])
  ends = np.cumsum(sizes)
  last = np.zeros(len(pts), bool)
  last[ends - 1] = True
  starts = np.flatnonzero(~last)                    # every segment's first point
  delta = pts[starts + 1] - pts[starts]
  seg_len = np.hypot(delta[:, 0], delta[:, 1])
  seg_end = np.cumsum(seg_len)                      # distance along all segments joined end to end
  segs_per_line = sizes - 1
  first_seg = np.concatenate(([0], np.cumsum(segs_per_line)[:-1]))
  line_end = seg_end[first_seg + segs_per_line - 1]
  line_start = line_end - np.add.reduceat(seg_len, first_seg)
  count = np.where(line_end - line_start >= LABEL_STEP_M / 2,
                   np.floor((line_end - line_start - LABEL_STEP_M / 2) / LABEL_STEP_M).astype(int) + 1, 0)
  if not count.sum():
    return StreetLabels(np.zeros((0, 2)), np.zeros(0), ())
  owner = np.repeat(np.arange(len(keep)), count)
  k = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count)
  at = line_start[owner] + LABEL_STEP_M / 2 + LABEL_STEP_M * k
  seg = np.minimum(np.searchsorted(seg_end, at, side='right'), (first_seg + segs_per_line - 1)[owner])
  t = ((at - (seg_end[seg] - seg_len[seg])) / np.maximum(seg_len[seg], 1e-6))[:, None]
  points = pts[starts[seg]] + delta[seg] * t
  line_names = [name for _, name in keep]
  return StreetLabels(points, np.arctan2(delta[seg, 1], delta[seg, 0]), tuple(line_names[i] for i in owner.tolist()))


def tile_anchor(tile) -> Anchor:
  """One tile's lines in meters from its top-left corner, with their flags and the one-way segments."""
  latitude, _ = lat_lon(tile.key.x + 0.5, tile.key.y + 0.5, tile.key.z)
  meters = meters_per_tile(latitude, tile.key.z)
  info: list = []
  names: list = []
  lines = local_lines([tile], tile.key.x, tile.key.y, meters, info=info, names=names)
  per_line = [len(line) - 1 for _, line in lines]
  oneway = np.repeat(np.array([bool(flags & ONEWAY) for flags, _ in info], bool), per_line) if lines else np.zeros(0, bool)
  seg_class = np.repeat(np.array([c for c, _ in lines], np.int8), per_line) if lines else np.zeros(0, np.int8)
  levels = [min(max(layer, 1), 3) if flags & BRIDGE else 0 for flags, layer in info]
  seg_level = np.repeat(np.array(levels, np.int8), per_line) if lines else np.zeros(0, np.int8)
  return Anchor(float(tile.key.x), float(tile.key.y), meters, tuple(lines), segments_of(lines), info=tuple(info), oneway=oneway,
                labels=street_labels(lines, names), seg_class=seg_class, seg_level=seg_level, line_start=np.cumsum([0] + per_line))


def route_anchor(route, ax: float, ay: float, reach: float = ROUTE_REACH_M) -> Anchor:
  """The route's runs within `reach` of world tile point (ax, ay), in meters north and east of it."""
  points = np.asarray(route, dtype=np.float64).reshape(-1, 2)
  n = float(1 << DATA_ZOOM)
  sin_lat = np.sin(np.radians(np.clip(points[:, 0], -85.05112878, 85.05112878)))
  wx = (points[:, 1] + 180.0) / 360.0 * n
  wy = (0.5 - np.log((1.0 + sin_lat) / (1.0 - sin_lat)) / (4.0 * math.pi)) * n
  meters = meters_per_tile(lat_lon(ax, ay)[0])
  local = np.column_stack(((ay - wy) * meters, (wx - ax) * meters))
  # Clip segments, including long highway spans with both route points outside the local square.
  start = local[:-1]
  delta = np.diff(local, axis=0)
  safe = np.where(delta != 0, delta, 1.0)
  t0, t1 = (-reach - start) / safe, (reach - start) / safe
  lo = np.maximum(0.0, np.where(delta != 0, np.minimum(t0, t1), -np.inf).max(axis=1))
  hi = np.minimum(1.0, np.where(delta != 0, np.maximum(t0, t1), np.inf).min(axis=1))
  hits = np.flatnonzero((lo < hi) & np.all((delta != 0) | (np.abs(start) <= reach), axis=1))
  lines, places = [], []
  run, place = [], []
  for i in hits:
    first, last = start[i] + lo[i] * delta[i], start[i] + hi[i] * delta[i]
    if run and not np.allclose(run[-1], first, rtol=0, atol=1e-6):
      lines.append((LINK, np.asarray(run)))
      places.append(np.asarray(place))
      run, place = [], []
    if not run:
      run.append(first)
      place.append(i + lo[i])
    run.append(last)
    place.append(i + hi[i])
  if run:
    lines.append((LINK, np.asarray(run)))
    places.append(np.asarray(place))
  return Anchor(ax, ay, meters, tuple(lines), segments_of(lines), places=tuple(places))


def segments_of(lines) -> np.ndarray:
  parts = [np.stack((line[:-1], line[1:]), axis=1) for _, line in lines]
  return np.concatenate(parts) if parts else np.empty((0, 2, 2))


def to_car(points, north: float, east: float, bearing: float, lateral: float = 0.0, turn: float = 0.0) -> np.ndarray:
  """North/east meters -> the car frame (x forward, y right), turned by `turn` and shifted `lateral` right."""
  if _native_to_car is not None:
    return _native_to_car(points, north, east, bearing, lateral, turn)
  m = pose_matrix(north, east, bearing, lateral, turn)
  p = np.asarray(points, dtype=np.float64)
  return p @ m[:2, :2].T + m[:2, 3]


def pose_matrix(north: float, east: float, bearing: float, lateral: float = 0.0, turn: float = 0.0) -> np.ndarray:
  """4x4 column-vector transform of to_car, for the GPU (z kept)."""
  theta = turn - bearing
  c, s = math.cos(theta), math.sin(theta)
  m = np.eye(4)
  m[:2, :2] = ((c, -s), (s, c))
  m[0, 3] = -(c * north - s * east)
  m[1, 3] = -(s * north + c * east) + lateral
  return m


def road_at(segments: np.ndarray, x: float = ALIGN_X, max_y: float = ALIGN_MAX_Y, max_angle: float = ALIGN_MAX_ANGLE,
            oneway: np.ndarray | None = None, index: bool = False):
  """(y, heading) where the nearest roughly forward map line crosses x ahead, from car-frame segments, or None.

  A one-way segment (`oneway`, parallel to segments) counts only when it runs the car's way, so the car is never
  matched to the other carriageway of a divided road (as trung791997's honda-hu-dash-map Lateral does). With index,
  (y, heading, segment index)."""
  if not len(segments):
    return None
  if _native_road_at is not None:
    road = _native_road_at(segments, x, max_y, max_angle, oneway)
    return road if index or road is None else road[:2]
  p0, p1 = segments[:, 0], segments[:, 1]
  dx, dy = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1]
  with np.errstate(divide='ignore', invalid='ignore'):
    t = (x - p0[:, 0]) / dx
    y = p0[:, 1] + t * dy
    angle = np.arctan(dy / dx)
  ok = (np.abs(dx) > 1e-6) & (t >= 0) & (t <= 1) & (np.abs(y) < max_y) & (np.abs(angle) < max_angle)
  if oneway is not None and len(oneway) == len(segments):
    ok &= ~oneway | (dx > 0)
  if not ok.any():
    return None
  i = np.flatnonzero(ok)[np.argmin(np.abs(y[ok]))]
  return (float(y[i]), float(angle[i]), int(i)) if index else (float(y[i]), float(angle[i]))


def _ear_clip(points: np.ndarray) -> list[tuple[int, int, int]]:
  """Triangles (vertex indices) of a simple polygon given counter-clockwise (north/east plane, east as x)."""
  n = len(points)
  if n < 3:
    return []
  idx = list(range(n))
  out = []
  def cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
  guard = 0
  while len(idx) > 3 and guard < 4 * n:
    guard += 1
    clipped = False
    for k in range(len(idx)):
      i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
      a, b, c = points[i0], points[i1], points[i2]
      if cross(a, b, c) <= 1e-9:
        continue
      if any(cross(a, b, points[j]) >= 0 and cross(b, c, points[j]) >= 0 and cross(c, a, points[j]) >= 0
             for j in idx if j not in (i0, i1, i2)):
        continue
      out.append((i0, i1, i2))
      del idx[k]
      clipped = True
      break
    if not clipped:
      break
  if len(idx) == 3:
    out.append(tuple(idx))
  elif len(idx) > 3:  # not simple: fall back to a fan over what is left
    out += [(idx[0], idx[k], idx[k + 1]) for k in range(1, len(idx) - 1)]
  return out


@dataclass(eq=False)
class BuildingMesh:
  key: tuple                  # (z, x, y) of its z15 tile
  frame: Anchor               # the tile's frame: positions are meters north/east of its top-left corner
  positions: np.ndarray       # float32 (V, 3): north, east, up
  colors: np.ndarray          # uint8 (V, 4)
  gpu: object = None          # the renderer's uploaded buffers
  controls: np.ndarray = dataclass_field(default_factory=lambda: np.empty((0, 3), dtype=np.float32))
  # (C, 3): class (building_tiles.STOP_SIGN / TRAFFIC_SIGNALS / YIELD_SIGN), north, east in the frame of positions


def building_mesh(tile) -> BuildingMesh:
  """Walls and a flat roof for each footprint of a BuildingTile, shaded by a fixed light, as a triangle list."""
  scale = 2 ** (tile.key.z - DATA_ZOOM)
  frame_x, frame_y = tile.key.x / scale, tile.key.y / scale
  meters = meters_per_tile(lat_lon(frame_x + 0.5 / scale, frame_y + 0.5 / scale)[0])
  size = meters / scale
  light = np.asarray(BUILDING_LIGHT, dtype=np.float64)
  light /= np.linalg.norm(light)
  positions, colors = [], []
  roof_rgb = np.asarray(BUILDING_ROOF, dtype=np.float64)
  wall_rgb = np.asarray(BUILDING_WALL, dtype=np.float64)
  for b in range(len(tile.heights)):
    ring = tile.points[tile.offsets[b]:tile.offsets[b + 1]].astype(np.float64)
    if len(ring) >= 4 and np.allclose(ring[0], ring[-1]):
      ring = ring[:-1]
    if len(ring) < 3:
      continue
    ne = np.column_stack((-ring[:, 1] / EXTENT * size, ring[:, 0] / EXTENT * size))  # north, east
    # MVT exterior rings are clockwise with y down, so clockwise in (east, north) too: reverse for counter-clockwise.
    ne = ne[::-1]
    top, base = float(tile.heights[b]), float(tile.bases[b])
    nxt = np.roll(ne, -1, axis=0)
    edge = nxt - ne
    length = np.hypot(edge[:, 0], edge[:, 1])
    ok = length > 0.05
    # Outward normal of a counter-clockwise ring in (east, north): (dn, -de) in east/north, i.e. north = -de, east = dn.
    normal = np.column_stack((-edge[:, 1], edge[:, 0])) / np.maximum(length, 1e-9)[:, None]
    shade = 0.62 + 0.38 * np.clip(normal[:, 0] * light[0] + normal[:, 1] * light[1], 0.0, 1.0)
    for i in np.flatnonzero(ok):
      p0, p1 = ne[i], nxt[i]
      quad = [(*p0, base), (*p1, base), (*p1, top), (*p0, top)]
      positions += [quad[0], quad[1], quad[2], quad[0], quad[2], quad[3]]
      rgb = np.clip(wall_rgb * shade[i], 0, 255)
      colors += [(*rgb, 255)] * 6
    flat = np.column_stack((ne[:, 1], ne[:, 0]))  # (east, north): counter-clockwise for the ear clipper
    roof = np.clip(roof_rgb * (0.85 + 0.15 * light[2]), 0, 255)
    for i0, i1, i2 in _ear_clip(flat):
      positions += [(*ne[i0], top), (*ne[i1], top), (*ne[i2], top)]
      colors += [(*roof, 255)] * 3
  frame = Anchor(frame_x, frame_y, meters, (), np.empty((0, 2, 2)))
  points = getattr(tile, 'control_points', np.empty((0, 2)))
  controls = np.column_stack((getattr(tile, 'control_classes', np.empty(0)), -points[:, 1] / EXTENT * size,
                              points[:, 0] / EXTENT * size)).astype(np.float32).reshape(-1, 3)
  return BuildingMesh((tile.key.z, tile.key.x, tile.key.y), frame,
                      np.asarray(positions, dtype=np.float32).reshape(-1, 3), np.asarray(colors, dtype=np.uint8).reshape(-1, 4),
                      controls=controls)


class BuildingReader:
  """Building tiles from disk around the car, decoded and meshed on a worker thread."""

  def __init__(self, root: Path | None = None):
    if root is None:
      from openpilot.starpilot.navigation.building_tiles import buildings_root
      root = buildings_root()
    self.root = root
    self._lock = threading.Condition()
    self._wanted: tuple = ()
    self._tried: dict = {}           # key -> file mtime (or -1 missing) when last read
    self.meshes: dict = {}
    self._stopped = False
    self._thread = threading.Thread(target=self._run, name='birds-eye-buildings', daemon=True)
    self._thread.start()

  def want(self, keys: tuple) -> None:
    with self._lock:
      if keys != self._wanted:
        self._wanted = keys
        self._lock.notify()

  def _run(self) -> None:
    from openpilot.starpilot.navigation.building_tiles import decode_building_tile, tile_path
    from openpilot.starpilot.navigation.road_tiles import TileKey
    while True:
      with self._lock:
        self._lock.wait(timeout=2.0)  # files arrive from navtilesd: look again every couple of seconds
        if self._stopped:
          return
        wanted = self._wanted
      for key in wanted:
        path = tile_path(self.root, TileKey(*key))
        try:
          mtime = path.stat().st_mtime
        except OSError:
          mtime = -1.0
        if self._tried.get(key) == mtime:
          continue
        self._tried[key] = mtime
        if mtime < 0:
          continue
        try:
          mesh = building_mesh(decode_building_tile(TileKey(*key), path.read_bytes(), controls_only=True))
        except Exception:
          continue
        with self._lock:
          self.meshes[key] = mesh
      with self._lock:
        self._tried = {key: stamp for key, stamp in self._tried.items() if key in self._wanted}
        for key in [k for k in self.meshes if k not in self._wanted]:
          self.meshes.pop(key)

  def snapshot(self) -> list:
    with self._lock:
      return list(self.meshes.values())

  def close(self) -> None:
    with self._lock:
      self._stopped = True
      self._lock.notify()


class MapUnderlay:
  """The tiles near the car, each with its pose; its tile reader and GPS feed start on first use.

  Each tile's geometry (and the renderer's draw data, via `decorate`) is built once, on the tile reader's thread,
  so driving never rebuilds anything on the render thread."""

  def __init__(self, reader=None, feed=None, clock=time.monotonic):
    self._reader, self._feed, self.clock = reader, feed, clock
    self.shape = None      # RoadTile -> the tile with its roads rounded, before anything is built from it
    self.decorate = None
    self.geometry: dict = {}
    self._bearing_at = -math.inf
    self._bearing: float | None = None
    self._bearing_sure = False   # whether the heading has started from a bearing worth holding on to
    self._fix = None
    self._read_at = -math.inf
    self._keys: tuple = ()
    self._keys_at = -math.inf
    self._building = False
    self._car: tuple | None = None   # (world x, world y, meters ahead north, meters ahead east, bearing) this frame
    self._blend_key: tuple | None = None   # the fix the correction below was taken against
    self._blend: tuple = (0.0, 0.0, 0.0)  # (meters north, meters east, when): shown minus that fix's own position
    self._blend_from: tuple | None = None  # (world x, world y, speed, course, fix time) to dead-reckon that fix to now
    self._route: tuple = ((), None)  # (route, its Anchor)
    self.building_reader: BuildingReader | None = None

  def place(self, anchor):
    """(north, east, bearing) of the car in an anchor's frame this frame, or None before a fix."""
    if self._car is None:
      return None
    wx, wy, ahead_north, ahead_east, b = self._car
    return (anchor.y - wy) * anchor.meters + ahead_north, (wx - anchor.x) * anchor.meters + ahead_east, b

  def route(self, route):
    """(anchor, pose) of the route near the car, cut once and re-cut as the car moves on, or None."""
    if not route or self._car is None:
      return None
    held, anchor = self._route
    pose = self.place(anchor) if anchor is not None and held is route else None
    if pose is None or math.hypot(pose[0], pose[1]) > ROUTE_REBUILD_M:
      anchor = route_anchor(route, self._car[0], self._car[1])
      self._route = route, anchor
      pose = self.place(anchor)
    return (anchor, pose) if anchor.lines else None

  def _turn(self, fix, speed: float, yaw_rate: float | None, now: float) -> None:
    """Advance the heading to now. The GPS bearing wanders by several degrees as the car slows to a stop, so with a
    yaw rate the car's own turning carries the heading and the GPS only corrects it, by how accurate it says it is."""
    dt = max(0.0, now - self._bearing_at)
    self._bearing_at = now
    if self._bearing is not None:
      self._bearing_sure = self._bearing_sure and dt <= BEARING_LOST_S
      if yaw_rate is not None:
        self._bearing += yaw_rate * min(dt, 0.5)
    if fix.bearing is None or not math.isfinite(fix.bearing):
      return
    target, accuracy = math.radians(fix.bearing), getattr(fix, 'bearing_accuracy', None)
    moving = speed >= MIN_BEARING_SPEED
    good = moving and (accuracy is None or accuracy <= BEARING_START_DEG)
    if moving and accuracy is not None and self._bearing is not None:
      off = abs(math.degrees(math.remainder(target - self._bearing, math.tau)))
      self._bearing_sure = self._bearing_sure and off <= max(BEARING_WRONG_DEG, 3.0 * accuracy)
    if self._bearing is None or (good and not self._bearing_sure):
      self._bearing, self._bearing_sure = target, good
    elif moving:
      delta = math.remainder(target - self._bearing, math.tau)
      if yaw_rate is None or accuracy is None or not self._bearing_sure:
        tau = BEARING_FAST_TAU_S if abs(delta) > math.radians(15) else BEARING_TAU_S
      else:
        tau = BEARING_TAU_S * max(1.0, accuracy / BEARING_TRUST_DEG) ** 2
      self._bearing += delta * -math.expm1(-dt / tau)

  def update(self, yaw_rate: float | None = None):
    """[(anchor, (north, east, bearing))] for the built tiles near the car, or None without a usable fix.

    yaw_rate is the car's own, in rad/s and right-positive (0 while stopped), None when unknown."""
    if self._reader is None:
      from openpilot.starpilot.ui.onroad_map import TileReader
      self._reader = TileReader(cache=TILE_CACHE)
    if self._feed is None:
      from openpilot.starpilot.ui.onroad_map import MapFeed
      self._feed = MapFeed()
    now = self.clock()
    if now - self._read_at >= FEED_PERIOD_S:
      self._read_at, self._fix = now, self._feed.read().fix
    fix = self._fix
    if fix is None:
      self._car = self._blend_key = self._blend_from = None
      return None
    speed = fix.speed if math.isfinite(fix.speed) else 0.0
    self._turn(fix, speed, yaw_rate, now)
    if self._bearing is None:
      self._car = None
      return None
    reader = self._reader
    if now - self._keys_at >= KEYS_PERIOD_S:
      self._keys_at, self._keys = now, tuple(tiles_in_radius(fix.latitude, fix.longitude, RADIUS_M))
      reader.want(self._keys)
      self.geometry = {key: anchor for key, anchor in self.geometry.items() if key in self._keys}
      missing = [tile for key, tile in reader.snapshot(self._keys).items() if key not in self.geometry]
      if missing and not self._building:
        self._building = True
        reader.submit(lambda: self._build(missing))
    b = self._bearing
    ahead = speed * min(max(now - fix.monotonic, 0.0), MAX_DEAD_RECKON_S)
    wx, wy = world_xy(fix.latitude, fix.longitude)
    course = math.radians(fix.bearing) if fix.bearing is not None and math.isfinite(fix.bearing) and speed >= MIN_BEARING_SPEED else b
    dn, de = ahead * math.cos(course), ahead * math.sin(course)
    key = (fix.latitude, fix.longitude, fix.monotonic)
    if key != self._blend_key:
      # Ease from where the previous fix would show the car now to where this one does, rather than jumping.
      cn = ce = 0.0
      if self._blend_from is not None:
        pwx, pwy, pspeed, pcourse, pat = self._blend_from
        pahead = pspeed * min(max(now - pat, 0.0), MAX_DEAD_RECKON_S)
        bn, be, since = self._blend
        pkeep = math.exp(-max(0.0, now - since) / BLEND_TAU_S)
        m = meters_per_tile(fix.latitude)
        cn = (wy - pwy) * m + pahead * math.cos(pcourse) + bn * pkeep - dn
        ce = (pwx - wx) * m + pahead * math.sin(pcourse) + be * pkeep - de
        if not math.hypot(cn, ce) <= BLEND_MAX_M:
          cn = ce = 0.0
      self._blend_key, self._blend = key, (cn, ce, now)
      self._blend_from = (wx, wy, speed, course, fix.monotonic)
    cn, ce, since = self._blend
    if cn or ce:
      keep = math.exp(-max(0.0, now - since) / BLEND_TAU_S)
      dn, de = dn + cn * keep, de + ce * keep
    self._car = (wx, wy, dn, de, b)
    placed = []
    for anchor in list(self.geometry.values()):
      north = (anchor.y - wy) * anchor.meters + dn
      east = (wx - anchor.x) * anchor.meters + de
      # Distance from the car to the tile's square: north in [-meters, 0], east in [0, meters].
      gap = math.hypot(max(north, 0.0, -anchor.meters - north), max(-east, 0.0, east - anchor.meters))
      if gap < NEAR_M:
        placed.append((anchor, (north, east, b)))
    return placed

  def _build(self, tiles) -> None:
    try:
      for tile in tiles:
        anchor = tile_anchor(tile if self.shape is None else self.shape(tile))
        if self.decorate is not None:
          anchor.drawn = self.decorate(anchor)
        self.geometry[tile.key] = anchor
    finally:
      self._building = False

  def road_name(self) -> str:
    """The name of the road mapd has the car on (MapFeed.road_name), '' when unknown."""
    name = getattr(self._feed, 'road_name', None)
    return str(name()) if name is not None else ''

  def split(self) -> tuple[float, int, int] | None:
    """The next place the road parts in two and how it shares out its lanes (MapFeed.split), None when unknown."""
    split = getattr(self._feed, 'split', None)
    return split() if split is not None else None

  def lanes(self) -> int:
    """mapd's lane count in the car's direction (MapFeed.lanes), 0 when unknown."""
    lanes = getattr(self._feed, 'lanes', None)
    return int(lanes()) if lanes is not None else 0

  def buildings(self) -> list:
    """[(BuildingMesh, (north, east, bearing))] for the building tiles around the car."""
    if self._car is None:
      return []
    if self.building_reader is None:
      self.building_reader = BuildingReader()
    from openpilot.starpilot.navigation.building_tiles import wanted_tiles
    latitude, longitude = lat_lon(self._car[0], self._car[1])
    keys = tuple((k.z, k.x, k.y) for k in wanted_tiles(latitude, longitude, BUILDING_DRAW_M))
    self.building_reader.want(keys)
    return [(mesh, self.place(mesh.frame)) for mesh in self.building_reader.snapshot()]

  def close(self) -> None:
    if self._reader is not None:
      self._reader.close()
    if self.building_reader is not None:
      self.building_reader.close()


def new_underlay():
  """A MapUnderlay, or None where map tiles cannot be read."""
  try:
    return MapUnderlay()
  except Exception:
    return None
