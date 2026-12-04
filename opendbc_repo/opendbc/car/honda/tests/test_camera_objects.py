import pytest

from opendbc.car import structs
from opendbc.car.honda.camera_objects import CAMERA_OBJECTS_ADDR, CAMERA_TRACK_ID_BASE, CameraObjects, decode
from opendbc.car.honda.radar_interface import RadarInterface
from opendbc.car.honda.values import CAR

# Two refreshes of slots 1 and 2 from a 2022 Civic highway drive: a pickup one lane right at ~12 m, a car at ~72 m
SLOT1 = (bytes.fromhex("44187000204fdf04"), bytes.fromhex("84187000208fdf2a"))
SLOT2 = (bytes.fromhex("488870006b8fdc18"), bytes.fromhex("888870006b4fdd35"))
IDLE_SLOT2 = bytes.fromhex("4800f080ffc7ff00")


def frames(nanos, *dats, src=2):
  return [(nanos, [(CAMERA_OBJECTS_ADDR, dat, src) for dat in dats if dat is not None])]


def test_decode_real_frames():
  slot, cam_id, d_rel, y_rel = decode(SLOT1[0])
  assert (slot, cam_id) == (1, 3)
  assert d_rel == pytest.approx(11.85, abs=0.01)
  assert y_rel == pytest.approx(-3.63)  # one lane right of the car
  slot, cam_id, d_rel, y_rel = decode(SLOT2[0])
  assert (slot, cam_id) == (2, 17)
  assert d_rel == pytest.approx(71.8, abs=0.05)
  assert decode(IDLE_SLOT2) is None


def test_tracks_keep_ids_and_drop_idle_slots():
  co = CameraObjects()
  for i in range(3):
    co.update(frames(i * 200_000_000, SLOT1[i % 2], SLOT2[i % 2]))
  pts = co.points(400_000_000)
  assert [p.dRel for p in pts] == sorted(p.dRel for p in pts)
  assert len({p.trackId for p in pts}) == 2 and all(p.trackId >= CAMERA_TRACK_ID_BASE for p in pts)
  co.update(frames(600_000_000, IDLE_SLOT2))
  assert len(co.points(600_000_000)) == 1


def test_a_new_vehicle_waits_for_its_closing_speed():
  co = CameraObjects()
  co.update(frames(0, SLOT1[0]))
  co.update(frames(200_000_000, SLOT1[1]))
  assert co.points(200_000_000) == []  # one 0.2 s step: no slope yet, not shown as moving with the car
  co.update(frames(400_000_000, SLOT1[0]))
  assert len(co.points(400_000_000)) == 1


def test_stale_slots_and_other_buses_are_ignored():
  co = CameraObjects()
  co.update(frames(0, SLOT1[0], src=0))
  assert co.points(0) == []
  for i in range(3):
    co.update(frames(i * 200_000_000, SLOT1[0]))
  assert len(co.points(500_000_000)) == 1
  assert co.points(1_000_000_000) == []


def test_closing_speed_from_distance_slope():
  co = CameraObjects()
  base = SLOT1[0]
  for i in range(6):
    raw = 0x204 - i * 4  # 0.2 m closer every 0.2 s: -1 m/s
    dat = bytearray(base)
    v = int.from_bytes(dat[1:7], "big") & ~(0xFFF << 12) | (raw << 12)
    dat[1:7] = v.to_bytes(6, "big")
    co.update(frames(i * 200_000_000, bytes(dat)))
  assert co.points(1_000_000_000)[0].vRel == pytest.approx(-0.996, abs=0.01)


def test_radarless_civic_publishes_camera_points_at_20hz():
  CP = structs.CarParams()
  CP.carFingerprint = CAR.HONDA_CIVIC_2022
  CP.radarUnavailable = True
  ri = RadarInterface(CP)
  out = [ri.update(frames(i * 10_000_000, SLOT1[0] if i % 20 == 0 else None)) for i in range(50)]
  published = [rr for rr in out if rr is not None]
  assert len(published) == 10
  assert len(published[-1].points) == 1 and not published[-1].errors.canError


def test_other_radarless_hondas_stay_empty():
  CP = structs.CarParams()
  CP.carFingerprint = CAR.HONDA_ACCORD_11G
  CP.radarUnavailable = True
  ri = RadarInterface(CP)
  out = [ri.update(frames(i * 10_000_000, SLOT1[0])) for i in range(10)]
  assert all(len(rr.points) == 0 for rr in out if rr is not None)
