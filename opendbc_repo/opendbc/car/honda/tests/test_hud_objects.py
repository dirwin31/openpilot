import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car.honda import hud_objects
from opendbc.car.honda.camera_objects import CAMERA_OBJECTS_ADDR, decode

DBC = 'honda_bosch_radarless_generated'
# 2022 Civic camera slots 1 and 2: a pickup one lane right at ~12 m and a car at ~72 m
FRAMES = (bytes.fromhex("44187000204fdf04"), bytes.fromhex("488870006b8fdc18"))
IDLE = bytes.fromhex("00f080ffc7ff")


def test_dbc_decodes_the_camera_objects_like_the_radar_tracks():
  cp = CANParser(DBC, [("HUD_OBJECTS", 0)], 2)
  cp.update([(0, [(CAMERA_OBJECTS_ADDR, dat, 2) for dat in FRAMES])])
  vl = cp.vl_all["HUD_OBJECTS"]
  for i, dat in enumerate(FRAMES):
    decoded = decode(dat)
    assert decoded is not None
    _, cam_id, d_rel, y_rel = decoded
    assert vl["OBJECT_ID"][i] == cam_id
    assert vl["LONG_DIST"][i] == pytest.approx(d_rel, abs=1e-6)
    assert vl["LAT_DIST"][i] == pytest.approx(y_rel, abs=1e-6)


def test_inactive_slot_packs_the_cameras_idle_bytes():
  packer = CANPacker(DBC)
  for mux in (1, 17, 58):
    _, dat, _ = hud_objects.create_hud_object(packer, 0, mux, None)
    assert dat[1:7] == IDLE


@pytest.mark.parametrize("d_rel, y_rel", [(1000.0, 1000.0), (-50.0, -1000.0), (hud_objects.LONG_DIST_MAX_M, 0.0)])
def test_an_active_vehicle_never_packs_the_empty_sentinel(d_rel, y_rel):
  packer = CANPacker(DBC)
  track = {"d_rel": d_rel, "y_rel": y_rel, "object_id": 5, "is_lead_car": 1, "car_type": 7, "rotation": 0}
  _, dat, _ = hud_objects.create_hud_object(packer, 0, 1, track)
  v = int.from_bytes(dat[1:7], "big")
  assert (v >> 14) & 0x3FF < hud_objects.EMPTY_LONG_RAW
  assert v & 0xFFF != hud_objects.EMPTY_LAT_RAW


def test_the_dash_lead_is_placed_from_the_front_bumper():
  packer = CANPacker(DBC)
  author = hud_objects.HudObjectAuthor()
  lead = hud_objects.ModelLead(True, 30.0, 0.0, 0.0)
  _, dat, _ = author.create(packer, 0, lead, None, 1, 1.0)
  raw = (int.from_bytes(dat[1:7], "big") >> 14) & 0x3FF
  assert raw * hud_objects.LONG_DIST_SCALE + hud_objects.LONG_DIST_OFFSET == pytest.approx(30.0 - hud_objects.CAMERA_TO_FRONT_M, abs=0.1)
