"""2022 Civic stop policy: release the brake with the model while rolling, then build the hold at rest."""
import math

import numpy as np

from opendbc.car import DT_CTRL
from opendbc.car.honda.parameter_profiles import longitudinal_eligible, stopping_decel_rate
from opendbc.car.honda.values import CAR

ROLL_SPEED = 0.5         # m/s, faster stop requests keep the shared ramp
ROLL_ACCEL = -0.25       # m/s^2, least brake while rolling
RELEASE_RATE = 1.0       # m/s^3
APPLY_RATE = 3.0         # m/s^3
ROLL_TIMEOUT = 1.0       # s
SPEED_RISE = 0.1         # m/s
LATE_RATE = 0.6          # m/s^3, for a late or reversing stop
REST_SPEED = 0.05        # m/s, the speed signal flickers below this at rest
REST_TIME = 0.2          # s
HOLD_RATE = 1.5          # m/s^3

TAPER_DELAY = 0.35       # s, matches longitudinalActuatorDelay
TAPER_SPEED = [1.0, 1.5]  # m/s
TAPER_TARGET = [-1.6, -1.2]  # m/s^2, no relief for harder braking
TAPER_MAX = 0.25         # m/s^2


class CivicLongitudinalPolicy:
  friction_variant = False
  kp = 0.0

  def __init__(self, cp):
    self.stopping_decel_rate = stopping_decel_rate(cp)
    self.output = None

  def reset(self):
    pass  # LongControl resets every stopping frame; a stop ends in target() or when the request is released

  def target(self, target, speed, should_stop):
    self.output = None
    if not (math.isfinite(target) and target < 0. and 0. <= speed < TAPER_SPEED[1]):
      return target
    arriving_speed = max(0., speed + target * TAPER_DELAY)
    relief = np.interp(speed, TAPER_SPEED, [TAPER_MAX, 0.]) * np.interp(target, TAPER_TARGET, [0., 1.])
    return float(max(target, min(ROLL_ACCEL - .6 * arriving_speed, target + relief)))

  def feedforward(self, target, speed, last_output):
    return target

  def prepare_pid(self, pid, target, error, speed, last_output, accel_limits, *, should_stop=False, has_lead=None):
    return False

  def shape_output(self, output, target, error, speed):
    return output

  def stopping_output(self, output, target, should_stop, cs):
    if self.output is None or output > self.output:
      self.output = output
      self.at_rest = max(cs.vEgo, cs.vEgoRaw) < REST_SPEED
      self.rest_time = self.roll_time = 0.
      self.slowest = cs.vEgo
      ramping = True
    else:
      ramping = output < self.output  # the shared ramp stops at stopAccel
    self.rest_time = self.rest_time + DT_CTRL if cs.vEgoRaw < REST_SPEED else 0.
    self.at_rest |= self.rest_time >= REST_TIME
    self.roll_time += DT_CTRL
    self.slowest = min(self.slowest, cs.vEgo)

    late = self.roll_time > ROLL_TIMEOUT or cs.vEgo > self.slowest + SPEED_RISE
    if self.at_rest or late:
      if ramping:
        output -= ((HOLD_RATE if self.at_rest else LATE_RATE) - self.stopping_decel_rate) * DT_CTRL
    elif cs.vEgo < ROLL_SPEED and not cs.brakePressed and math.isfinite(target):
      output = float(np.clip(min(target, ROLL_ACCEL), self.output - APPLY_RATE * DT_CTRL, self.output + RELEASE_RATE * DT_CTRL))
    self.output = output
    return output


def policy_for(cp):
  return CivicLongitudinalPolicy(cp) if cp.carFingerprint == CAR.HONDA_CIVIC_2022 and longitudinal_eligible(cp) else None
