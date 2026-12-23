import gzip
import math

import numpy as np
import pytest

from openpilot.starpilot.navigation.road_tiles import (
  BRIDGE, DATA_ZOOM, EXTENT, LINK, MAJOR, MINOR, MOTORWAY, ONEWAY, STREET, STREET_LINK, TUNNEL, VERSION, TileFormatError, TileKey,
  corridor_tiles, decode_mvt_road_lines, decode_mvt_roads, decode_road_tile, encode_road_tile, lat_lon, meters_per_tile,
  tile_version, tiles_in_radius, world_xy,
)


# A minimal Mapbox Vector Tile writer, enough to exercise the reader.
def _varint(value):
  out = bytearray()
  while True:
    byte = value & 0x7F
    value >>= 7
    out.append(byte | (0x80 if value else 0))
    if not value:
      return bytes(out)


def _field(number, wire, payload):
  if wire == 0:
    return _varint(number << 3) + _varint(payload)
  return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def _zigzag(value):
  return (value << 1) ^ (value >> 31)


def _geometry(lines):
  commands, x, y = [], 0, 0
  for line in lines:
    commands.append(1 | 1 << 3)
    commands += [_zigzag(line[0][0] - x), _zigzag(line[0][1] - y)]
    x, y = line[0]
    commands.append(2 | (len(line) - 1) << 3)
    for px, py in line[1:]:
      commands += [_zigzag(px - x), _zigzag(py - y)]
      x, y = px, py
  return b"".join(_varint(value) for value in commands)


def mvt(features, layer="road", extent=EXTENT, extra_layer=True):
  """features: (class, kind, lines)."""
  classes = sorted({feature[0] for feature in features})
  body = _field(15, 0, 2) + _field(1, 2, layer.encode())
  for cls, kind, lines in features:
    feature = _field(2, 2, _varint(0) + _varint(classes.index(cls))) + _field(3, 0, kind) + _field(4, 2, _geometry(lines))
    body += _field(2, 2, feature)
  body += _field(3, 2, b"class")
  for cls in classes:
    body += _field(4, 2, _field(1, 2, cls.encode()))
  body += _field(5, 0, extent)
  tile = b""
  if extra_layer:
    water = _field(1, 2, b"water") + _field(2, 2, _field(3, 0, 3) + _field(4, 2, _geometry([[(0, 0), (10, 0), (10, 10)]])))
    tile += _field(3, 2, water)
  return tile + _field(3, 2, body)


def test_decoder_keeps_drawable_road_classes_only():
  data = mvt([("motorway", 2, [[(0, 0), (100, 50), (200, 50)]]),
              ("primary", 2, [[(10, 10), (20, 20)], [(30, 30), (40, 41)]]),
              ("street", 2, [[(-64, 5), (4160, 5)]]),
              ("motorway_link", 2, [[(1, 1), (2, 2)]]),
              ("service", 2, [[(5, 5), (6, 6)]]),
              ("path", 2, [[(7, 7), (8, 8)]]),
              ("major_rail", 2, [[(9, 9), (10, 10)]]),
              ("traffic_signals", 1, [[(1, 1), (1, 1)]])])
  roads = decode_mvt_roads(data)
  assert set(roads) == {MOTORWAY, MAJOR, STREET, LINK, MINOR}
  assert roads[MOTORWAY][0].tolist() == [[0, 0], [100, 50], [200, 50]]
  assert len(roads[MAJOR]) == 2 and roads[MAJOR][1].tolist() == [[30, 30], [40, 41]]
  assert roads[STREET][0].tolist() == [[-64, 5], [4160, 5]], "buffered coordinates past the tile edge survive"


def test_decoder_accepts_gzip_and_scales_other_extents():
  roads = decode_mvt_roads(gzip.compress(mvt([("trunk", 2, [[(0, 0), (512, 256)]])], extent=512)))
  assert roads[MOTORWAY][0].tolist() == [[0, 0], [4096, 2048]]


def test_decoder_rejects_truncated_tiles():
  data = mvt([("primary", 2, [[(0, 0), (100, 100)]])])
  with pytest.raises(TileFormatError):
    decode_mvt_roads(data[:-7])


def test_compact_tile_round_trip_is_smaller_and_exact():
  rng = np.random.default_rng(3)
  roads = {cls: [np.cumsum(rng.integers(-40, 40, size=(rng.integers(2, 30), 2)), axis=0) + 2048 for _ in range(60)]
           for cls in (MOTORWAY, STREET, MINOR)}
  raw = encode_road_tile(roads)
  tile = decode_road_tile(TileKey(14, 1, 2), raw)
  assert set(tile.lines) == set(roads)
  for cls, lines in roads.items():
    points, offsets = tile.lines[cls]
    assert len(offsets) == len(lines) + 1
    for index, line in enumerate(lines):
      assert points[offsets[index]:offsets[index + 1]].tolist() == line.tolist()
  assert len(raw) < sum(line.size * 4 for lines in roads.values() for line in lines)


def test_empty_tile_and_corruption():
  key = TileKey(14, 0, 0)
  assert decode_road_tile(key, encode_road_tile({})).empty
  raw = encode_road_tile({MAJOR: [np.array([[0, 0], [5, 5]])]})
  for bad in (b"", b"XXXX" + raw[4:], raw[:-3], raw + b"\0"):
    with pytest.raises(TileFormatError):
      decode_road_tile(key, bad)


def test_mercator_round_trip_and_scale():
  x, y = world_xy(36.1147, -115.1728)
  assert int(x) == 2950 and int(y) == 6427  # z14 tile 2950/6427 covers the Las Vegas Strip
  latitude, longitude = lat_lon(x, y)
  assert math.isclose(latitude, 36.1147, abs_tol=1e-9) and math.isclose(longitude, -115.1728, abs_tol=1e-9)
  assert 1950 < meters_per_tile(36.1) < 2000


def test_radius_and_corridor_tiles():
  keys = tiles_in_radius(36.1147, -115.1728, 5000)
  center = TileKey(DATA_ZOOM, *map(int, world_xy(36.1147, -115.1728)))
  assert keys[0] == center and len(set(keys)) == len(keys)
  assert 15 <= len(keys) <= 40
  route = [(36.10, -115.17), (36.20, -115.17)]
  corridor = corridor_tiles(route, radius_tiles=0)
  assert corridor[0] == TileKey(DATA_ZOOM, *map(int, world_xy(*route[0])))
  assert corridor[-1] == TileKey(DATA_ZOOM, *map(int, world_xy(*route[-1])))
  assert len(corridor) == len(set(corridor)) >= 5


def _value(value):
  if isinstance(value, bool):
    return _field(7, 0, int(value))
  if isinstance(value, int):
    return _field(6, 0, _zigzag(value))
  return _field(1, 2, value.encode())


def tagged_mvt(features):
  """features: (tags dict, lines) road lines with any tags."""
  keys, values = [], []
  body = _field(15, 0, 2) + _field(1, 2, b"road")
  for tags, lines in features:
    packed = b""
    for key, value in tags.items():
      if key not in keys:
        keys.append(key)
      values.append(value)
      packed += _varint(keys.index(key)) + _varint(len(values) - 1)
    body += _field(2, 2, _field(2, 2, packed) + _field(3, 0, 2) + _field(4, 2, _geometry(lines)))
  for key in keys:
    body += _field(3, 2, key.encode())
  for value in values:
    body += _field(4, 2, _value(value))
  return _field(3, 2, body + _field(5, 0, EXTENT))


def test_decoder_keeps_each_lines_structure_oneway_layer_and_name():
  data = tagged_mvt([({"class": "motorway", "structure": "bridge", "oneway": "true", "layer": 2, "ref": "I 15"}, [[(0, 0), (100, 0)]]),
                     ({"class": "street", "structure": "tunnel", "name": "Main St"}, [[(0, 10), (100, 10)]]),
                     ({"class": "primary_link", "oneway": True}, [[(0, 20), (50, 20)]]),
                     ({"class": "motorway_link", "oneway": "true"}, [[(0, 30), (50, 30)]])])
  roads = decode_mvt_road_lines(data)
  assert roads.flags[MOTORWAY] == [BRIDGE | ONEWAY] and roads.layers[MOTORWAY] == [2] and roads.names[MOTORWAY] == ["I 15"]
  assert roads.flags[STREET] == [TUNNEL] and roads.names[STREET] == ["Main St"]
  assert sorted(roads.flags[LINK]) == [ONEWAY, ONEWAY | STREET_LINK], "a turn lane is marked; a ramp is not"
  assert decode_mvt_roads(data).keys() == roads.roads.keys()


def test_version_2_tile_round_trips_line_data_and_version_1_still_decodes():
  roads = {MOTORWAY: [np.array([[0, 0], [10, 0]]), np.array([[0, 5], [10, 5], [20, 5]])], STREET: [np.array([[1, 1], [2, 2]])]}
  raw = encode_road_tile(roads, flags={MOTORWAY: [BRIDGE | ONEWAY, 0]}, layers={MOTORWAY: [1, -2]}, names={MOTORWAY: ["I 15", "I 15"]})
  tile = decode_road_tile(TileKey(14, 1, 2), raw)
  assert tile_version(raw) == VERSION == tile.version == 2
  assert tile.flags[MOTORWAY].tolist() == [BRIDGE | ONEWAY, 0] and tile.layers[MOTORWAY].tolist() == [1, -2]
  assert tile.names[MOTORWAY] == ("I 15", "I 15") and tile.names[STREET] == ("",) and tile.flags[STREET].tolist() == [0]
  old = encode_road_tile(roads, version=1)
  assert tile_version(old) == 1
  legacy = decode_road_tile(TileKey(14, 1, 2), old)
  assert legacy.version == 1 and legacy.flags == {} and legacy.names == {}
  for cls in roads:
    assert legacy.lines[cls][0].tolist() == tile.lines[cls][0].tolist()
  assert tile_version(b"nope") is None
  for bad in (raw[:-3], raw + b"\0"):
    with pytest.raises(TileFormatError):
      decode_road_tile(TileKey(14, 1, 2), bad)
