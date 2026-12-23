"""2022 Civic: on an open road in Experimental mode, the cruise target and the MPC own acceleration.

At highway speed the driving model asks for very little acceleration (route data: about 0.05 m/s^2 with 2.4 m/s still to
gain, where the driver accelerates at 0.25-0.35 m/s^2), and Experimental takes the lowest candidate, so the car
crawls up to its set speed. sunnypilot's Dynamic Experimental Control (radarless rule, as MVL Boston runs it on Hondas)
keeps the model out of the plan unless its 10 s path falls short of the distance the car should cover, i.e. the model
sees a reason to slow. This applies that rule to the 2022 Civic only. The model keeps the plan whenever it brakes,
stops, or the road ahead is short; leads stay with the MPC either way.
"""
import numpy as np

SLOW_DOWN_BP = [0., 10., 20., 30., 40., 50., 55., 60.]  # km/h
SLOW_DOWN_DIST = [32., 46., 64., 86., 108., 130., 145., 165.]  # m the model's 10 s path must reach
MIN_SPEED = 15.0  # m/s; below this the model's acceleration matches the driver's
MODEL_BRAKE = -0.3  # m/s^2; a model asking for this much braking keeps the plan
OPEN_FRAMES = 5  # 0.25 s of open road before the model gives up the plan


def eligible(cp) -> bool:
  return bool(cp.brand == "honda" and cp.carFingerprint == "HONDA_CIVIC_2022" and cp.openpilotLongitudinalControl and
              not cp.passive and not cp.dashcamOnly and not cp.notCar)


def open_road(v_ego: float, path_end_m: float | None, model_accel: float, model_stop: bool) -> bool:
  if path_end_m is None or v_ego < MIN_SPEED or model_stop or model_accel < MODEL_BRAKE:
    return False
  return bool(path_end_m >= np.interp(v_ego * 3.6, SLOW_DOWN_BP, SLOW_DOWN_DIST))


class OpenRoadRelease:
  def __init__(self):
    self.frames = 0

  def step(self, *, experimental: bool, blocked: bool, v_ego: float, path_end_m: float | None, model_accel: float,
           model_stop: bool) -> bool:
    """True while the model should stay out of the Experimental plan."""
    if experimental and not blocked and open_road(v_ego, path_end_m, model_accel, model_stop):
      self.frames = min(self.frames + 1, OPEN_FRAMES)
    else:
      self.frames = 0
    return self.frames >= OPEN_FRAMES
