"""Road-line map tiles for the Android Auto map overlay.

The overlay draws roads as lines over the camera, so it needs road geometry,
not a picture of a map. Mapbox Vector Tiles carry that geometry; this module
keeps only the ``road`` layer and stores it in a small compact file per tile.
One stored zoom serves every display zoom (vectors scale without blurring),
and there is no light/dark pair: colors are chosen when drawing.

Pure functions only: no network, GPU or process state. ``navtilesd`` owns the
downloads and the renderer reads the files this module writes.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field as dataclass_field

import numpy as np

DATA_ZOOM = 14
EXTENT = 4096
MVT_URL = "https://api.mapbox.com/v4/mapbox.mapbox-streets-v8/{z}/{x}/{y}.vector.pbf"
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
MAX_STORED_BYTES = 2 * 1024 * 1024

# Draw order is the reverse of importance, so major roads end up on top.
MOTORWAY, MAJOR, STREET, LINK, MINOR = range(5)
CLASS_NAMES = ("motorway", "major", "street", "link", "minor")
_CLASS_OF = {
  "motorway": MOTORWAY, "trunk": MOTORWAY,
  "primary": MAJOR, "secondary": MAJOR,
  "tertiary": STREET, "street": STREET, "street_limited": STREET,
  "motorway_link": LINK, "trunk_link": LINK, "primary_link": LINK, "secondary_link": LINK, "tertiary_link": LINK,
  "service": MINOR, "track": MINOR,
}

# Mapbox's own link classes: motorway and trunk links are ramps, the others are turn and slip lanes at street corners,
# drawn as streets (flag STREET_LINK) so they don't show as ramp-styled stubs at ordinary intersections.
_STREET_LINKS = {"primary_link", "secondary_link", "tertiary_link"}

MAGIC = b"SPRT"
# Version 2 adds, per line, a flags byte (BRIDGE and TUNNEL from the vector tile's ``structure``, ONEWAY from
# ``oneway``, STREET_LINK for a turn lane), the ``layer`` stacking order (int8) and an index into the tile's
# street names (``name``, else ``ref``). Version 1 files still decode, with no flags, layers or names.
# The per-line data follows trung791997's honda-hu-dash-map road tiles (versions 2, 3 and 5 there).
VERSION = 2
OLDEST_VERSION = 1
BRIDGE, TUNNEL, ONEWAY, STREET_LINK = 1, 2, 4, 8  # line flags
_STRUCTURE_FLAG = {"bridge": BRIDGE, "tunnel": TUNNEL}
LAYER_LIMIT = 15
MAX_NAME_BYTES = 64
MAX_NAMES = 65535
_HEADER = struct.Struct("<4sBB")
_CLASS_HEADER = struct.Struct("<BII")
_LINE_INFO = np.dtype([("flags", "u1"), ("layer", "i1"), ("name", "<u2")])  # version 2, per line
_COORD_LIMIT = 32767


class TileFormatError(ValueError):
  pass


@dataclass(frozen=True, slots=True, order=True)
class TileKey:
  z: int
  x: int
  y: int

  def path(self) -> str:
    return f"{self.z}/{self.x}/{self.y}.rt"


# ---------------------------------------------------------------- web mercator

def world_xy(latitude: float, longitude: float, zoom: int = DATA_ZOOM) -> tuple[float, float]:
  """Web Mercator position in tile units at ``zoom`` (tile x, tile y as floats)."""
  latitude = max(-85.05112878, min(85.05112878, latitude))
  n = float(1 << zoom)
  x = (longitude + 180.0) / 360.0 * n
  sin_lat = math.sin(math.radians(latitude))
  y = (0.5 - math.log((1.0 + sin_lat) / (1.0 - sin_lat)) / (4.0 * math.pi)) * n
  return x, y


def lat_lon(x: float, y: float, zoom: int = DATA_ZOOM) -> tuple[float, float]:
  n = float(1 << zoom)
  longitude = x / n * 360.0 - 180.0
  latitude = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
  return latitude, longitude


def meters_per_tile(latitude: float, zoom: int = DATA_ZOOM) -> float:
  return 40075016.686 * math.cos(math.radians(latitude)) / (1 << zoom)


def tiles_in_radius(latitude: float, longitude: float, radius_m: float, zoom: int = DATA_ZOOM) -> list[TileKey]:
  """Tiles whose square touches a circle, nearest first."""
  cx, cy = world_xy(latitude, longitude, zoom)
  reach = radius_m / max(1.0, meters_per_tile(latitude, zoom))
  limit = (1 << zoom) - 1
  keys = []
  for ty in range(max(0, int(cy - reach)), min(limit, int(cy + reach)) + 1):
    for tx in range(int(math.floor(cx - reach)), int(math.floor(cx + reach)) + 1):
      nx, ny = min(max(cx, tx), tx + 1), min(max(cy, ty), ty + 1)
      if (nx - cx) ** 2 + (ny - cy) ** 2 <= reach * reach:
        keys.append((math.hypot(tx + 0.5 - cx, ty + 0.5 - cy), TileKey(zoom, tx % (1 << zoom), ty)))
  return [key for _, key in sorted(keys)]


def _segment_samples(start: tuple[float, float], end: tuple[float, float]):
  dx, dy = end[0] - start[0], end[1] - start[1]
  intervals = int(max(abs(dx), abs(dy)) * 2) + 1
  for i in range(1, intervals + 1):
    yield start[0] + dx * i / intervals, start[1] + dy * i / intervals


def corridor_tiles(points: Sequence[tuple[float, float]], radius_tiles: int = 1, zoom: int = DATA_ZOOM,
                   limit: int = 4000) -> list[TileKey]:
  """Tiles along a (latitude, longitude) polyline, in travel order."""
  seen: set[TileKey] = set()
  ordered: list[TileKey] = []
  previous = None
  last_center = None
  wrap = 1 << zoom
  for latitude, longitude in points:
    point = world_xy(latitude, longitude, zoom)
    samples = (point,) if previous is None else _segment_samples(previous, point)
    previous = point
    for sx, sy in samples:
      x, y = int(sx), int(sy)
      if (x, y) == last_center:
        continue
      last_center = (x, y)
      for dy in range(-radius_tiles, radius_tiles + 1):
        for dx in range(-radius_tiles, radius_tiles + 1):
          ty = y + dy
          if 0 <= ty < wrap:
            key = TileKey(zoom, (x + dx) % wrap, ty)
            if key not in seen:
              seen.add(key)
              ordered.append(key)
              if len(ordered) >= limit:
                return ordered
  return ordered


# ---------------------------------------------------------------- protobuf / MVT

def _varint(data: bytes, pos: int) -> tuple[int, int]:
  result = shift = 0
  while True:
    if pos >= len(data):
      raise TileFormatError("truncated varint")
    byte = data[pos]
    pos += 1
    result |= (byte & 0x7F) << shift
    if byte < 0x80:
      return result, pos
    shift += 7
    if shift > 63:
      raise TileFormatError("varint too long")


def _fields(data: bytes):
  """(field number, wire type, value) for each field; length-delimited values are memoryviews."""
  pos, end = 0, len(data)
  view = memoryview(data)
  while pos < end:
    tag, pos = _varint(data, pos)
    field, wire = tag >> 3, tag & 7
    if wire == 0:
      value, pos = _varint(data, pos)
    elif wire == 2:
      length, pos = _varint(data, pos)
      if pos + length > end:
        raise TileFormatError("truncated field")
      value, pos = view[pos:pos + length], pos + length
    elif wire == 1:
      value, pos = view[pos:pos + 8], pos + 8
    elif wire == 5:
      value, pos = view[pos:pos + 4], pos + 4
    else:
      raise TileFormatError("unsupported wire type")
    if pos > end:
      raise TileFormatError("truncated field")
    yield field, wire, value


def _packed(data) -> list[int]:
  data = bytes(data)
  values, pos = [], 0
  while pos < len(data):
    value, pos = _varint(data, pos)
    values.append(value)
  return values


def _lines(geometry: list[int]) -> list[list[tuple[int, int]]]:
  """LineString parts from MVT geometry commands (zigzag deltas)."""
  lines: list[list[tuple[int, int]]] = []
  current: list[tuple[int, int]] = []
  x = y = i = 0
  while i < len(geometry):
    command, count = geometry[i] & 7, geometry[i] >> 3
    i += 1
    if command == 7:
      continue
    if command not in (1, 2) or i + 2 * count > len(geometry):
      raise TileFormatError("bad geometry command")
    for _ in range(count):
      dx, dy = geometry[i], geometry[i + 1]
      i += 2
      x += (dx >> 1) ^ -(dx & 1)
      y += (dy >> 1) ^ -(dy & 1)
      if command == 1:
        if len(current) >= 2:
          lines.append(current)
        current = [(x, y)]
      else:
        current.append((x, y))
  if len(current) >= 2:
    lines.append(current)
  return lines


@dataclass
class MvtRoads:
  """The road layer as decode_mvt_road_lines reads it: per class, parallel lists of lines, flags, layers and names."""
  roads: dict[int, list[np.ndarray]]
  flags: dict[int, list[int]]
  layers: dict[int, list[int]]
  names: dict[int, list[str]]

  def encode(self) -> bytes:
    return encode_road_tile(self.roads, flags=self.flags, layers=self.layers, names=self.names)


def _tag_text(item) -> object:
  """A vector tile value: its string, bool or number (MVT value fields 1-7)."""
  text = None
  for vf, vw, value in _fields(bytes(item)):
    if vf == 1 and vw == 2:
      text = bytes(value).decode("utf-8", "replace")
    elif vf == 7 and vw == 0:
      text = bool(value)
    elif vf in (4, 5) and vw == 0:
      text = value - (1 << 64) if vf == 4 and value >= 1 << 63 else value
    elif vf == 6 and vw == 0:
      text = (value >> 1) ^ -(value & 1)
    elif vf in (2, 3) and vw in (1, 5):
      text = struct.unpack("<f" if vw == 5 else "<d", bytes(value))[0]
  return text


def _small_int(value, low: int, high: int) -> int:
  """An int tag value (or its string form) clipped to low..high; anything else 0."""
  if isinstance(value, bool) or value is None:
    return 0
  try:
    number = int(float(value))
  except (TypeError, ValueError, OverflowError):
    return 0
  return max(low, min(high, number))


def decode_mvt_roads(data: bytes) -> dict[int, list[np.ndarray]]:
  """Road lines by class from a Mapbox Streets vector tile, in 0..EXTENT tile units."""
  return decode_mvt_road_lines(data).roads


def decode_mvt_road_lines(data: bytes) -> MvtRoads:
  """Road lines by class from a Mapbox Streets vector tile, in 0..EXTENT tile units, with each line's flags
  (BRIDGE, TUNNEL, ONEWAY, STREET_LINK), layer (clipped to +-LAYER_LIMIT) and name (``name``, else ``ref``)."""
  if data[:2] == b"\x1f\x8b":
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
      data = inflater.decompress(data, 4 * MAX_DOWNLOAD_BYTES)
    except zlib.error as error:
      raise TileFormatError("corrupt gzip tile") from error
    if inflater.unconsumed_tail:
      raise TileFormatError("vector tile too large")
  out = MvtRoads({}, {}, {}, {})
  for field_number, wire, layer in _fields(data):
    if field_number != 3 or wire != 2:
      continue
    layer = bytes(layer)
    name, keys, values, features, extent = "", [], [], [], EXTENT
    for lf, lw, value in _fields(layer):
      if lf == 1 and lw == 2:
        name = bytes(value).decode("utf-8", "replace")
        if name != "road":
          break
      elif lf == 2 and lw == 2:
        features.append(value)
      elif lf == 3 and lw == 2:
        keys.append(bytes(value).decode("utf-8", "replace"))
      elif lf == 4 and lw == 2:
        values.append(_tag_text(value))
      elif lf == 5 and lw == 0:
        extent = value
    if name != "road" or extent <= 0:
      continue
    scale = EXTENT / extent
    index = {key: i for i, key in enumerate(keys)}
    class_key = index.get("class", -1)
    if class_key < 0:
      continue
    name_key, ref_key = index.get("name", -1), index.get("ref", -1)
    structure_key, oneway_key, layer_key = index.get("structure", -1), index.get("oneway", -1), index.get("layer", -1)
    for feature in features:
      tags, kind, geometry = [], 0, []
      for ff, fw, value in _fields(bytes(feature)):
        if ff == 2 and fw == 2:
          tags = _packed(value)
        elif ff == 3 and fw == 0:
          kind = value
        elif ff == 4 and fw == 2:
          geometry = _packed(value)
      if kind != 2:
        continue
      road_class, flags, road_layer, road_name, road_ref = None, 0, 0, "", ""
      for k in range(0, len(tags) - 1, 2):
        if tags[k + 1] >= len(values):
          continue
        value = values[tags[k + 1]]
        if tags[k] == class_key:
          class_name = value if isinstance(value, str) else ""
          road_class = _CLASS_OF.get(class_name)
          if class_name in _STREET_LINKS:
            flags |= STREET_LINK
        elif tags[k] == structure_key:
          flags |= _STRUCTURE_FLAG.get(value if isinstance(value, str) else "", 0)
        elif tags[k] == oneway_key:
          if value is True or value == "true":
            flags |= ONEWAY
        elif tags[k] == layer_key:
          road_layer = _small_int(value, -LAYER_LIMIT, LAYER_LIMIT)
        elif tags[k] == name_key:
          road_name = value.strip() if isinstance(value, str) else ""
        elif tags[k] == ref_key:
          road_ref = value.strip() if isinstance(value, str) else ""
      if road_class is None:
        continue
      for line in _lines(geometry):
        points = np.asarray(line, dtype=np.float64)
        if scale != 1.0:
          points *= scale
        out.roads.setdefault(road_class, []).append(points)
        out.flags.setdefault(road_class, []).append(flags)
        out.layers.setdefault(road_class, []).append(road_layer)
        out.names.setdefault(road_class, []).append(road_name or road_ref)
  return out


# ---------------------------------------------------------------- compact storage

def _clip_name(name: str) -> bytes:
  return name.encode("utf-8")[:MAX_NAME_BYTES].decode("utf-8", "ignore").encode("utf-8")


def encode_road_tile(roads: Mapping[int, Iterable[np.ndarray]], *, flags: Mapping[int, Sequence[int]] | None = None,
                     layers: Mapping[int, Sequence[int]] | None = None, names: Mapping[int, Sequence[str]] | None = None,
                     version: int = VERSION) -> bytes:
  """Delta-coded int16 polylines per class, zlib-compressed.

  Version 2 starts the body with the tile's distinct names (u16 count, then u8 length and UTF-8 bytes each) and gives
  every line, after the class's lengths, a flags byte, an int8 layer and a u16 index into the names (0 = unnamed).
  ``flags``, ``layers`` and ``names`` run parallel to ``roads[class]``; missing ones are 0 and unnamed."""
  if version not in (1, 2):
    raise ValueError("unsupported road tile version")
  table: dict[bytes, int] = {}
  body = bytearray()
  classes = 0
  for road_class in sorted(roads):
    entries = []
    class_flags, class_layers, class_names = (flags or {}).get(road_class), (layers or {}).get(road_class), (names or {}).get(road_class)
    for i, line in enumerate(roads[road_class]):
      line = np.clip(np.rint(line), -_COORD_LIMIT, _COORD_LIMIT).astype(np.int32)
      if len(line) < 2:
        continue
      name = _clip_name(class_names[i]) if class_names is not None and i < len(class_names) and class_names[i] else b""
      if name and name not in table and len(table) < MAX_NAMES:
        table[name] = len(table) + 1
      entries.append((line[:65535], int(class_flags[i]) & 0xFF if class_flags is not None and i < len(class_flags) else 0,
                      max(-LAYER_LIMIT, min(LAYER_LIMIT, int(class_layers[i]))) if class_layers is not None and i < len(class_layers) else 0,
                      table.get(name, 0)))
    if not entries:
      continue
    lengths = np.array([len(line) for line, *_ in entries], dtype=np.uint16)
    coords = np.concatenate([line for line, *_ in entries])
    deltas = coords.copy()
    deltas[1:] -= coords[:-1]
    body += _CLASS_HEADER.pack(road_class, len(entries), len(coords))
    body += lengths.tobytes()
    if version >= 2:
      info = np.zeros(len(entries), dtype=_LINE_INFO)
      info["flags"] = [e[1] for e in entries]
      info["layer"] = [e[2] for e in entries]
      info["name"] = [e[3] for e in entries]
      body += info.tobytes()
    body += np.clip(deltas, -65535, 65535).astype(np.int32).astype("<i4").tobytes()
    classes += 1
  if version >= 2:
    head = bytearray(struct.pack("<H", len(table)))
    for name in table:  # insertion order = index order
      head += struct.pack("<B", len(name)) + name
    body = head + body
  return _HEADER.pack(MAGIC, version, classes) + zlib.compress(bytes(body), 6)


def _empty_info() -> dict:
  return {}


@dataclass(frozen=True)
class RoadTile:
  key: TileKey
  # class -> (points float32 (N, 2) in tile units, line start offsets int32 (L + 1,))
  lines: dict[int, tuple[np.ndarray, np.ndarray]]
  # class -> per line uint8 flags (BRIDGE, TUNNEL, ONEWAY, STREET_LINK), int8 layer, str name; empty for version 1
  flags: dict[int, np.ndarray] = dataclass_field(default_factory=_empty_info)
  layers: dict[int, np.ndarray] = dataclass_field(default_factory=_empty_info)
  names: dict[int, tuple[str, ...]] = dataclass_field(default_factory=_empty_info)
  version: int = VERSION

  @property
  def empty(self) -> bool:
    return not self.lines


def tile_version(raw: bytes) -> int | None:
  """The format version of a stored road tile, or None when it isn't one."""
  if len(raw) < _HEADER.size:
    return None
  magic, version, _ = _HEADER.unpack_from(raw)
  return version if magic == MAGIC else None


def decode_road_tile(key: TileKey, raw: bytes) -> RoadTile:
  if len(raw) < _HEADER.size or len(raw) > MAX_STORED_BYTES:
    raise TileFormatError("bad road tile size")
  magic, version, classes = _HEADER.unpack_from(raw)
  if magic != MAGIC or not OLDEST_VERSION <= version <= VERSION or classes > len(CLASS_NAMES):
    raise TileFormatError("not a road tile")
  inflater = zlib.decompressobj()
  try:
    body = inflater.decompress(raw[_HEADER.size:], 32 * MAX_STORED_BYTES)
  except zlib.error as error:
    raise TileFormatError("corrupt road tile") from error
  if not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
    raise TileFormatError("truncated, oversized or padded road tile")
  pos, lines, flags, layers, names = 0, {}, {}, {}, {}
  table = [""]
  if version >= 2:
    if len(body) < 2:
      raise TileFormatError("truncated road tile")
    (count,), pos = struct.unpack_from("<H", body), 2
    for _ in range(count):
      if pos >= len(body) or pos + 1 + body[pos] > len(body):
        raise TileFormatError("truncated road tile names")
      size = body[pos]
      table.append(bytes(body[pos + 1:pos + 1 + size]).decode("utf-8", "replace"))
      pos += 1 + size
  for _ in range(classes):
    if pos + _CLASS_HEADER.size > len(body):
      raise TileFormatError("truncated road tile")
    road_class, count, total = _CLASS_HEADER.unpack_from(body, pos)
    pos += _CLASS_HEADER.size
    need = count * 2 + total * 8 + (count * _LINE_INFO.itemsize if version >= 2 else 0)
    if road_class >= len(CLASS_NAMES) or road_class in lines or pos + need > len(body):
      raise TileFormatError("bad road tile class")
    lengths = np.frombuffer(body, dtype="<u2", count=count, offset=pos).astype(np.int32)
    pos += count * 2
    if version >= 2:
      info = np.frombuffer(body, dtype=_LINE_INFO, count=count, offset=pos)
      pos += count * _LINE_INFO.itemsize
      if count and int(info["name"].max()) >= len(table):
        raise TileFormatError("bad road tile name")
      flags[road_class] = info["flags"].copy()
      layers[road_class] = info["layer"].copy()
      names[road_class] = tuple(table[i] for i in info["name"].tolist())
    deltas = np.frombuffer(body, dtype="<i4", count=total * 2, offset=pos).reshape(total, 2)
    pos += total * 8
    if int(lengths.sum()) != total or (count and int(lengths.min()) < 2):
      raise TileFormatError("bad road tile lengths")
    offsets = np.zeros(count + 1, dtype=np.int32)
    np.cumsum(lengths, out=offsets[1:])
    lines[road_class] = (np.cumsum(deltas, axis=0).astype(np.float32), offsets)
  if pos != len(body):
    raise TileFormatError("trailing road tile data")
  return RoadTile(key, lines, flags, layers, names, version)
