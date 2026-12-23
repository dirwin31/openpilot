from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car.honda import hud_objects, lane_path
from openpilot.starpilot.car.honda.cluster import CAMERA_BUS, CAMERA_STALE_STEPS, CivicCluster

ADDR = 0x6CD5557
DBC = 'honda_bosch_radarless_generated'
# 2022 Civic camera slots 1 and 2 (MUX 17 and 18): a pickup one lane right at ~12 m and a car at ~72 m
SLOT1 = bytes.fromhex("44187000204fdf04")
SLOT2 = bytes.fromhex("488870006b8fdc18")


def make_cluster():
  with patch('openpilot.starpilot.car.honda.cluster.messaging.sub_sock', return_value=SimpleNamespace(receive=lambda non_blocking=False: None)):
    return CivicCluster(DBC)


def can(*dats, src=CAMERA_BUS):
  return [(0, [(ADDR, dat, src) for dat in dats])]


def no_lead():
  return hud_objects.ModelLead(False, 0.0, 0.0, 0.0)


def test_forwarded_camera_vehicles_keep_their_bytes():
  cluster = make_cluster()
  cluster.observe(can(SLOT1, SLOT2))
  tracks = cluster.camera_tracks()
  assert [t.object_id for t in tracks if t.valid] == [3, 17]
  for mux, frame in ((17, SLOT1), (18, SLOT2)):
    _, dat, bus = cluster.author.create(cluster.packer, 0, no_lead(), tracks, mux, 1.0)
    assert bus == 0 and dat[:7] == frame[:7]


def test_other_buses_and_stale_vehicles_are_not_forwarded():
  cluster = make_cluster()
  cluster.observe(can(SLOT1, src=0))
  assert cluster.camera_tracks() is None
  cluster.observe(can(SLOT1))
  for _ in range(CAMERA_STALE_STEPS):
    cluster.observe([])
  assert cluster.camera_tracks() is not None
  cluster.observe([])
  assert cluster.camera_tracks() is None
  _, dat, _ = cluster.author.create(cluster.packer, 0, no_lead(), cluster.camera_tracks(), 17, 1.0)
  assert dat[1:7] == bytes.fromhex("00f080ffc7ff")  # the camera's idle slot


def test_a_lead_right_of_the_car_packs_right_like_the_camera_vehicles():
  model = SimpleNamespace(leadsV3=[SimpleNamespace(prob=0.9, x=[30.0], y=[2.0], v=[20.0])])  # leadsV3 y is +right
  lead = hud_objects.lead_from_model(model, 20.0)
  assert lead.yRel == -2.0
  cluster = make_cluster()
  _, dat, _ = cluster.author.create(cluster.packer, 0, lead, None, 1, 1.0)
  lat = int.from_bytes(dat[1:7], "big") & 0xFFF
  assert lat >= 0x800  # negative LAT_DIST: right of the car, as the camera's pickup one lane right in SLOT1
  assert hud_objects.lead_rotation(lead.yRel) > 0  # rotates right


def test_update_sends_the_camera_vehicles_to_the_dash():
  cluster = make_cluster()
  cluster.observe(can(SLOT1))
  cs = SimpleNamespace(canValid=True, canTimeout=False, vEgo=20.0, steerFaultPermanent=False, accFaulted=False, steerFaultTemporary=False)
  cc = SimpleNamespace(latActive=False, longActive=False, hudControl=SimpleNamespace(leadVisible=False))
  frames = cluster.update(cs, cc, 1_000_000_000)
  hud = [dat for addr, dat, _ in frames if addr == ADDR]
  assert len(hud) == 1 and hud[0][0] >> 2 == lane_path.MUX_CYCLE[0]
  assert hud[0][1:7] == SLOT1[1:7]  # the dash's slot 1 carries the camera's slot 1 whatever bank the MUX cycle is on
