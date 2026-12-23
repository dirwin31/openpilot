from types import SimpleNamespace

from openpilot.starpilot.car.honda.open_road import OPEN_FRAMES, OpenRoadRelease, eligible, open_road


def _cp(fingerprint="HONDA_CIVIC_2022", long=True):
  return SimpleNamespace(brand="honda", carFingerprint=fingerprint, openpilotLongitudinalControl=long,
                         passive=False, dashcamOnly=False, notCar=False)


def test_only_the_2022_civic_with_openpilot_long():
  assert eligible(_cp())
  assert not eligible(_cp("HONDA_ACCORD"))
  assert not eligible(_cp(long=False))


def test_open_highway_releases_the_model():
  # 29 m/s (104 km/h): the model's path must reach 165 m to count as open
  assert open_road(29.0, 280.0, 0.04, False)
  assert not open_road(29.0, 150.0, 0.04, False)


def test_model_braking_stopping_or_low_speed_keeps_the_plan():
  assert not open_road(29.0, 280.0, -0.5, False)
  assert not open_road(29.0, 280.0, 0.0, True)
  assert not open_road(12.0, 280.0, 0.0, False)
  assert not open_road(29.0, None, 0.0, False)


def test_release_needs_a_quarter_second_and_drops_at_once():
  release = OpenRoadRelease()
  args = {"experimental": True, "blocked": False, "v_ego": 29.0, "path_end_m": 280.0, "model_accel": 0.04, "model_stop": False}
  assert not any(release.step(**args) for _ in range(OPEN_FRAMES - 1))
  assert release.step(**args)
  assert not release.step(**{**args, "path_end_m": 120.0})
  assert not release.step(**args)


def test_chill_or_blocked_never_releases():
  release = OpenRoadRelease()
  for _ in range(OPEN_FRAMES * 2):
    assert not release.step(experimental=False, blocked=False, v_ego=29.0, path_end_m=280.0, model_accel=0.0, model_stop=False)
    assert not release.step(experimental=True, blocked=True, v_ego=29.0, path_end_m=280.0, model_accel=0.0, model_stop=False)
