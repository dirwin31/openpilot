"""The road network under the 3D drive render: StarPilot's road-line tiles, placed by GPS.

Each tile's lines are built once, in metres north and east of its corner, and placed every frame by a pose, so the
map glides with the car without being rebuilt. Tiles come from disk only; navtilesd downloads them.
"""

from dataclasses import dataclass, field as dataclass_field
import math
from pathlib import Path
import threading
import time

import numpy as np

from openpilot.starpilot.navigation.road_tiles import DATA_ZOOM, EXTENT, LINK, MAJOR, MINOR, MOTORWAY, STREET, lat_lon, \
  meters_per_tile, tiles_in_radius, world_xy

RADIUS_M = 400.0          # tiles touching this radius around the car are loaded
NEAR_M = 300.0            # tiles this close to the car are drawn
MAX_DEAD_RECKON_S = 1.5
FEED_PERIOD_S = 0.1       # GPS is read at 10 Hz; frames between reads dead-reckon from the last fix
KEYS_PERIOD_S = 0.5
MIN_BEARING_SPEED = 1.5   # m/s: slower than this the GPS bearing is noise, so the last good one is kept
TILE_CACHE = 12           # decoded tiles kept: the ring around the car plus a few just left behind
WIDTHS = {MOTORWAY: 11.0, MAJOR: 8.0, STREET: 6.5, LINK: 5.0, MINOR: 4.0}  # m
ALIGN_X = 12.0            # m ahead: where the map's road is matched to the model's
ALIGN_MAX_Y = 12.0
ALIGN_MAX_ANGLE = math.radians(25.0)
ROUTE_REACH_M = 1500.0    # the route this far around the car is drawn
ROUTE_REBUILD_M = 600.0   # rebuilt once the car is this far from where it was last cut
RASTER_ROOTS = (Path('/data/media/0/navigation_tiles/offline/mapbox_dark-v11'),)  # offline map imagery, z/x/y.png
RASTER_ZOOM = 16          # ~1 m per pixel for a 512 px tile
RASTER_REACH = 1          # tiles each side of the car's tile (a z16 tile is ~490 m across here)
RASTER_TEXTURES = 16
BUILDING_DRAW_M = 400.0   # building tiles touching this radius around the car are drawn
BUILDING_WALL = (52, 58, 67)     # muted, so the road, path and cars stay the brightest things on screen
BUILDING_ROOF = (77, 85, 96)
BUILDING_LIGHT = (-0.5, -0.6, 0.62)  # (north, east, up) toward the light: walls facing it are brighter


@dataclass(eq=False)
class Anchor:
  x: float                # world tile units of the frame's origin (a tile's top-left corner)
  y: float
  meters: float           # metres per tile here
  lines: tuple            # (road class, (N, 2) metres north/east of the origin)
  segments: np.ndarray    # (M, 2, 2) every line's segments, for alignment
  drawn: object = None    # the renderer's draw data, built with the geometry off the render thread


def local_lines(tiles, ax: float, ay: float, meters: float, radius: float = math.inf) -> list:
  """(road class, (N, 2) north/east metres) for each tile line with a point within `radius` of the origin."""
  out = []
  for tile in tiles:
    for road_class, (points, offsets) in tile.lines.items():
      north = (ay - (tile.key.y + points[:, 1] / EXTENT)) * meters
      east = (tile.key.x + points[:, 0] / EXTENT - ax) * meters
      local = np.stack((north, east), axis=1)
      near = np.maximum(np.abs(north), np.abs(east)) < radius
      for lo, hi in zip(offsets[:-1], offsets[1:], strict=True):
        if hi - lo >= 2 and near[lo:hi].any():
          out.append((int(road_class), local[lo:hi]))
  return out


def tile_anchor(tile) -> Anchor:
  """One tile's lines in metres from its top-left corner."""
  latitude, _ = lat_lon(tile.key.x + 0.5, tile.key.y + 0.5, tile.key.z)
  meters = meters_per_tile(latitude, tile.key.z)
  lines = local_lines([tile], tile.key.x, tile.key.y, meters)
  return Anchor(float(tile.key.x), float(tile.key.y), meters, tuple(lines), segments_of(lines))


def route_anchor(route, ax: float, ay: float, reach: float = ROUTE_REACH_M) -> Anchor:
  """The route's runs within `reach` of world tile point (ax, ay), in metres north and east of it."""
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
  lines = []
  run = []
  for i in hits:
    first, last = start[i] + lo[i] * delta[i], start[i] + hi[i] * delta[i]
    if run and not np.allclose(run[-1], first, rtol=0, atol=1e-6):
      lines.append((LINK, np.asarray(run)))
      run = []
    if not run:
      run.append(first)
    run.append(last)
  if run:
    lines.append((LINK, np.asarray(run)))
  return Anchor(ax, ay, meters, tuple(lines), segments_of(lines))


def segments_of(lines) -> np.ndarray:
  parts = [np.stack((line[:-1], line[1:]), axis=1) for _, line in lines]
  return np.concatenate(parts) if parts else np.empty((0, 2, 2))


def to_car(points, north: float, east: float, bearing: float, lateral: float = 0.0, turn: float = 0.0) -> np.ndarray:
  """North/east metres -> the car frame (x forward, y right), turned by `turn` and shifted `lateral` right."""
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


def road_at(segments: np.ndarray, x: float = ALIGN_X, max_y: float = ALIGN_MAX_Y, max_angle: float = ALIGN_MAX_ANGLE):
  """(y, heading) where the nearest roughly forward map line crosses x ahead, from car-frame segments, or None."""
  if not len(segments):
    return None
  p0, p1 = segments[:, 0], segments[:, 1]
  dx, dy = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1]
  with np.errstate(divide='ignore', invalid='ignore'):
    t = (x - p0[:, 0]) / dx
    y = p0[:, 1] + t * dy
    angle = np.arctan(dy / dx)
  ok = (np.abs(dx) > 1e-6) & (t >= 0) & (t <= 1) & (np.abs(y) < max_y) & (np.abs(angle) < max_angle)
  if not ok.any():
    return None
  i = np.flatnonzero(ok)[np.argmin(np.abs(y[ok]))]
  return float(y[i]), float(angle[i])


class RasterGround:
  """Offline map imagery for the ground: PNG tiles decoded on a worker thread, uploaded a few per frame."""

  def __init__(self, root: Path | None = None, uploads_per_frame: int = 2):
    roots = (root,) if root is not None else RASTER_ROOTS
    self.root = next((r for r in roots if (r / str(RASTER_ZOOM)).is_dir()), None)
    self.uploads_per_frame = uploads_per_frame
    self._lock = threading.Condition()
    self._wanted: tuple = ()
    self._decoded: dict = {}
    self._missing: set = set()
    self.textures: dict = {}
    self._stopped = False
    self._thread = None
    if self.root is not None:
      self._thread = threading.Thread(target=self._run, name='birds-eye-raster', daemon=True)
      self._thread.start()

  @property
  def available(self) -> bool:
    return self.root is not None

  def keys_around(self, wx: float, wy: float) -> tuple:
    """(x, y) z16 tiles around a world point given in DATA_ZOOM tile units."""
    scale = 2 ** (RASTER_ZOOM - DATA_ZOOM)
    cx, cy = int(math.floor(wx * scale)), int(math.floor(wy * scale))
    return tuple((cx + dx, cy + dy) for dy in range(-RASTER_REACH, RASTER_REACH + 1) for dx in range(-RASTER_REACH, RASTER_REACH + 1))

  def want(self, keys: tuple) -> None:
    with self._lock:
      if keys != self._wanted:
        self._wanted = keys
        self._lock.notify()

  def _run(self) -> None:
    from openpilot.starpilot.ui.onroad_google_map import decode_png
    while True:
      with self._lock:
        while not self._stopped and not (todo := [k for k in self._wanted if k not in self.textures and k not in self._decoded
                                                   and k not in self._missing]):
          self._lock.wait()
        if self._stopped:
          return
      key = todo[0]
      path = self.root / str(RASTER_ZOOM) / str(key[0]) / f'{key[1]}.png'
      try:
        decoded = decode_png(path.read_bytes())
      except OSError:
        decoded = None
      with self._lock:
        if decoded is None:
          self._missing.add(key)
        else:
          self._decoded[key] = decoded

  def upload(self) -> None:
    """Render thread: a few decoded tiles become mipmapped textures; tiles far from the car are dropped."""
    from openpilot.starpilot.ui.raylib import rl
    with self._lock:
      ready = list(self._decoded.items())[:self.uploads_per_frame]
      for key, _ in ready:
        del self._decoded[key]
      wanted = set(self._wanted)
    for key, (width, height, pixels) in ready:
      texture = rl.load_texture_from_image(rl.Image(None, width, height, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8))
      if not texture.id:
        continue
      rl.update_texture(texture, pixels)
      rl.gen_texture_mipmaps(texture)
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
      rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)
      self.textures[key] = texture
    if len(self.textures) > RASTER_TEXTURES:
      for key in [k for k in self.textures if k not in wanted][:len(self.textures) - RASTER_TEXTURES]:
        rl.unload_texture(self.textures.pop(key))

  def close(self) -> None:
    with self._lock:
      self._stopped = True
      self._lock.notify()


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
  frame: Anchor               # the tile's frame: positions are metres north/east of its top-left corner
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
    self.decorate = None
    self.geometry: dict = {}
    self._bearing: float | None = None
    self._fix = None
    self._read_at = -math.inf
    self._keys: tuple = ()
    self._keys_at = -math.inf
    self._building = False
    self._car: tuple | None = None   # (world x, world y, metres ahead north, metres ahead east, bearing) this frame
    self._route: tuple = ((), None)  # (route, its Anchor)
    self.raster: RasterGround | None = None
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

  def update(self):
    """[(anchor, (north, east, bearing))] for the built tiles near the car, or None without a usable fix."""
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
      self._car = None
      return None
    speed = fix.speed if math.isfinite(fix.speed) else 0.0
    if fix.bearing is not None and math.isfinite(fix.bearing) and (speed >= MIN_BEARING_SPEED or self._bearing is None):
      self._bearing = math.radians(fix.bearing)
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
    self._car = (wx, wy, ahead * math.cos(b), ahead * math.sin(b), b)
    placed = []
    for anchor in list(self.geometry.values()):
      north = (anchor.y - wy) * anchor.meters + ahead * math.cos(b)
      east = (wx - anchor.x) * anchor.meters + ahead * math.sin(b)
      # Distance from the car to the tile's square: north in [-meters, 0], east in [0, meters].
      gap = math.hypot(max(north, 0.0, -anchor.meters - north), max(-east, 0.0, east - anchor.meters))
      if gap < NEAR_M:
        placed.append((anchor, (north, east, b)))
    return placed

  def _build(self, tiles) -> None:
    try:
      for tile in tiles:
        anchor = tile_anchor(tile)
        if self.decorate is not None:
          anchor.drawn = self.decorate(anchor)
        self.geometry[tile.key] = anchor
    finally:
      self._building = False

  def road_name(self) -> str:
    """The name of the road mapd has the car on (MapFeed.road_name), '' when unknown."""
    name = getattr(self._feed, 'road_name', None)
    return str(name()) if name is not None else ''

  def lanes(self) -> int:
    """mapd's lane count in the car's direction (MapFeed.lanes), 0 when unknown."""
    lanes = getattr(self._feed, 'lanes', None)
    return int(lanes()) if lanes is not None else 0

  def ground(self) -> list:
    """[(texture, (north, east, bearing), size m)] of the map imagery around the car, each in its tile's frame."""
    if self._car is None:
      return []
    if self.raster is None:
      self.raster = RasterGround()
    raster = self.raster
    if not raster.available:
      return []
    keys = raster.keys_around(self._car[0], self._car[1])
    raster.want(keys)
    raster.upload()
    scale = 2 ** (RASTER_ZOOM - DATA_ZOOM)
    meters = meters_per_tile(lat_lon(self._car[0], self._car[1])[0])
    out = []
    for key in keys:
      texture = raster.textures.get(key)
      if texture is not None:
        frame = Anchor(key[0] / scale, key[1] / scale, meters, (), np.empty((0, 2, 2)))
        out.append((texture, self.place(frame), meters / scale))
    return out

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
    if self.raster is not None:
      self.raster.close()
    if self.building_reader is not None:
      self.building_reader.close()


def new_underlay():
  """A MapUnderlay, or None where map tiles cannot be read."""
  try:
    return MapUnderlay()
  except Exception:
    return None
