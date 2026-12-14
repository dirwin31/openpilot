"""2022+ Civic camera object list (0x6CD5557 on the camera bus) as radar points.

Decoded from drives with the camera's stock ACC; distance and lateral were checked against the camera's ACC target
(0x1C9) and against road video. Byte 0 is group << 6 | slot << 2: slots 1-10 each hold one vehicle (2022 Civic drives
use 1-4) and are refreshed every 0.2 s (groups 0-3 are successive refreshes). Bytes 1-6, read as one big-endian 48-bit value:
  bits 47-43  camera track id, kept while the camera follows the same vehicle
  bits 42-24  flags (not decoded; no speed field was found in them)
  bits 23-12  distance: 0.0498 * raw - 13.85 m matches 0x1C9, which is ~1 m short of radard's camera - 1.52 m
  bits 11-0   lateral, signed, 0.11 m per unit, left positive (fit to the model's adjacent lane centres at 4-35 m)
The message has no speed, so vRel is the slope of each track's recent distances, and a vehicle is published only once
it has that slope (~0.4 s after the camera first lists it) rather than as if it moved with the car. Slot 1 is the camera's highest
priority vehicle (its ACC target when it has one); an idle slot reads 00 f0 80 ff c7 ff.
"""
from opendbc.car import structs

CAMERA_OBJECTS_ADDR = 0x6CD5557
CAMERA_BUS = 2
CAMERA_TRACK_ID_BASE = 1_000_000  # radard and the UI tell camera points from radar points by this offset
SLOTS = tuple(range(1, 11))
IDLE = bytes.fromhex("00f080ffc7ff")

DIST_SCALE, DIST_OFFSET = 0.0498, -13.85
LAT_SCALE = 0.11
MIN_D_REL = 0.5
STALE_NS = 500_000_000       # a slot not refreshed for this long is dropped
TRACK_JUMP_M = 8.0           # the same camera id this far from its last distance is a new vehicle
VREL_WINDOW_NS = 1_200_000_000
VREL_MIN_SPAN_NS = 350_000_000
VREL_LIMIT = 40.0


def decode(dat: bytes) -> tuple[int, int, float, float] | None:
  """(slot, camera id, dRel m, yRel m left-positive) of one frame, None for idle, other slots or short frames."""
  if len(dat) < 7:
    return None
  slot = (dat[0] >> 2) & 0xF
  if slot not in SLOTS or bytes(dat[1:7]) == IDLE:
    return None
  v = int.from_bytes(bytes(dat[1:7]), "big")
  lat = v & 0xFFF
  if lat >= 0x800:
    lat -= 0x1000
  return slot, v >> 43, ((v >> 12) & 0xFFF) * DIST_SCALE + DIST_OFFSET, lat * LAT_SCALE


class _Track:
  def __init__(self, track_id: int):
    self.track_id = track_id
    self.history: list[tuple[int, float]] = []

  def add(self, nanos: int, d_rel: float) -> None:
    self.history.append((nanos, d_rel))
    self.history = [(t, d) for t, d in self.history if nanos - t <= VREL_WINDOW_NS]

  def has_speed(self) -> bool:
    return len(self.history) >= 3 and self.history[-1][0] - self.history[0][0] >= VREL_MIN_SPAN_NS

  def v_rel(self) -> float:
    if not self.has_speed():
      return 0.0
    t0 = self.history[0][0]
    ts = [(t - t0) * 1e-9 for t, _ in self.history]
    ds = [d for _, d in self.history]
    mt, md = sum(ts) / len(ts), sum(ds) / len(ds)
    den = sum((t - mt) ** 2 for t in ts)
    slope = sum((t - mt) * (d - md) for t, d in zip(ts, ds, strict=True)) / den if den > 0 else 0.0
    return max(-VREL_LIMIT, min(VREL_LIMIT, slope))


class CameraObjects:
  """Keeps the camera's vehicle slots and returns them as RadarData points."""

  def __init__(self):
    self.slots: dict[int, tuple[int, int, float, float]] = {}  # slot -> (nanos, camera id, dRel, yRel)
    self.tracks: dict[int, _Track] = {}                       # camera id -> track
    self.next_track = 0

  def update(self, can_packets) -> None:
    for nanos, frames in can_packets:
      for address, dat, src in frames:
        if address != CAMERA_OBJECTS_ADDR or src != CAMERA_BUS:
          continue
        if len(dat) >= 1 and ((dat[0] >> 2) & 0xF) in SLOTS:
          decoded = decode(dat)
          slot = (dat[0] >> 2) & 0xF
          if decoded is None:
            self.slots.pop(slot, None)
          else:
            self._observe(nanos, *decoded)

  def _observe(self, nanos: int, slot: int, cam_id: int, d_rel: float, y_rel: float) -> None:
    for other, (_, other_id, _, _) in list(self.slots.items()):
      if other != slot and other_id == cam_id:
        self.slots.pop(other)  # the vehicle moved to this slot
    self.slots[slot] = (nanos, cam_id, d_rel, y_rel)
    track = self.tracks.get(cam_id)
    if track is None or (track.history and abs(track.history[-1][1] - d_rel) > TRACK_JUMP_M):
      track = self.tracks[cam_id] = _Track(CAMERA_TRACK_ID_BASE + self.next_track)
      self.next_track = (self.next_track + 1) % 1_000_000
    track.add(nanos, d_rel)

  def points(self, now_nanos: int) -> list[structs.RadarData.RadarPoint]:
    for slot, (nanos, _, _, _) in list(self.slots.items()):
      if now_nanos - nanos > STALE_NS:
        self.slots.pop(slot)
    live = {cam_id for _, cam_id, _, _ in self.slots.values()}
    for cam_id in list(self.tracks):
      if cam_id not in live:
        del self.tracks[cam_id]
    out = []
    for _, cam_id, d_rel, y_rel in sorted(self.slots.values(), key=lambda s: s[2]):
      if d_rel < MIN_D_REL or not self.tracks[cam_id].has_speed():
        continue
      pt = structs.RadarData.RadarPoint()
      pt.trackId = self.tracks[cam_id].track_id
      pt.dRel = d_rel
      pt.yRel = y_rel
      pt.vRel = self.tracks[cam_id].v_rel()
      out.append(pt)
    return out
