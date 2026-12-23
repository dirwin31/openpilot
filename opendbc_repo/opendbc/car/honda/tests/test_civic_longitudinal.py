from types import SimpleNamespace

import pytest

from opendbc.car.honda.civic_longitudinal import ROLL_ACCEL, TAPER_MAX, CivicLongitudinalPolicy, policy_for
from opendbc.car.honda.tests.test_parameter_profiles import factory
from opendbc.car.honda.values import CAR
from openpilot.selfdrive.controls.lib.longcontrol import LongControl

DT = 0.01
STOP_ACCEL = -3.5


def car_state(v, a=0., raw=None):
  return SimpleNamespace(vEgo=v, vEgoRaw=v if raw is None else raw, aEgo=a, brakePressed=False, gasPressed=False, standstill=v <= 0.,
                         canValid=True, canTimeout=False, cruiseState=SimpleNamespace(standstill=False, enabled=True, available=True))


def drive_to_stop(shaped=True, push=0., plan=lambda v: -.05 - .8 * v, flicker=False, seconds=8.):
  """The car follows a request 0.35 s late; push is braking it does not deliver."""
  control = LongControl(factory(CAR.HONDA_CIVIC_2022, True))
  assert isinstance(control.extension.vehicle_policy, CivicLongitudinalPolicy)
  if not shaped:
    control.extension.vehicle_policy = control.extension.vehicle_target = None
  v, a, distance, requests, stopped, final_accel = 2., -1.5, 0., [-1.5] * 10, None, 0.
  held = []
  for i in range(round(seconds / DT)):
    target = plan(v)
    raw = v if not flicker or v > .02 else (.04 if i % 7 == 0 else 0.)
    requests.append(control.update(True, car_state(v, a, raw), target, v < .3 and target < .1, (STOP_ACCEL, 2.)))
    if stopped is None:
      a += (requests[-11] + push - a) * DT / .25
      distance += v * DT
      v = max(0., v + a * DT)
      if v == 0.:
        stopped, final_accel, a = i, a, 0.
    else:
      held.append(requests[-1])
  assert stopped is not None
  return final_accel, distance, held


def test_only_the_2022_civic_with_openpilot_longitudinal():
  cp = factory(CAR.HONDA_CIVIC_2022, True)
  assert policy_for(cp) is not None
  cp.openpilotLongitudinalControl = False
  assert policy_for(cp) is None
  for candidate in (CAR.HONDA_CIVIC_BOSCH, CAR.HONDA_HRV_3G, CAR.ACURA_INTEGRA):
    assert policy_for(factory(candidate, True)) is None


@pytest.mark.parametrize("push", [-.15, 0., .15])
def test_stop_ends_softer_without_running_long_or_losing_the_hold(push):
  old_accel, old_distance, old_held = drive_to_stop(shaped=False, push=push)
  accel, distance, held = drive_to_stop(push=push)
  assert accel > old_accel
  assert distance - old_distance < .5
  assert all(new <= old for new, old in zip(held[50:], old_held[50:], strict=False))
  assert held[-1] == pytest.approx(STOP_ACCEL)


def test_brake_does_not_build_while_the_model_releases():
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  output = -.3
  for i in range(80):
    previous, output = output, policy.stopping_output(output - .003, -.1, True, car_state(.28 - .002 * i))
    assert output >= previous
  assert output == pytest.approx(ROLL_ACCEL)


@pytest.mark.parametrize("speeds", [[.25] * 200, [.2] * 20 + [.4] * 100])
def test_late_or_reversing_stop_adds_brake(speeds):
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  output = -.3
  for speed in speeds:
    output = policy.stopping_output(output - .003, -.05, True, car_state(speed))
  assert output < -.7


def test_plan_can_brake_harder_while_rolling():
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  output = -.3
  for _ in range(40):
    output = policy.stopping_output(output - .003, -1.2, True, car_state(.25))
  assert output == pytest.approx(-1.2)


def test_faster_stop_requests_keep_the_shared_ramp():
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  output = -.5
  for _ in range(50):
    output = policy.stopping_output(output - .003, -.05, True, car_state(3.))
  assert output == pytest.approx(-.65)


def test_at_rest_holds_through_speed_flicker():
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  output = 0.
  for i in range(400):
    ramp = output - .003 if output > STOP_ACCEL else output
    previous, output = output, policy.stopping_output(ramp, 0., True, car_state(0., raw=.08 if i % 30 == 29 else 0.))
    assert output <= previous
  assert output == pytest.approx(STOP_ACCEL, abs=.02)
  assert drive_to_stop(flicker=True)[2][-1] == pytest.approx(STOP_ACCEL)


def test_taper_is_bounded_and_leaves_hard_or_faster_braking_alone():
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  for target in (-3., -2., -1.6):
    assert policy.target(target, .8, False) == target
  assert policy.target(-1., 1.5, False) == -1.
  assert policy.target(.5, .8, False) == .5
  assert -1. < policy.target(-1., .8, False) <= -1. + TAPER_MAX


def test_reengaging_at_rest_starts_a_new_stop():
  policy = policy_for(factory(CAR.HONDA_CIVIC_2022, True))
  for _ in range(5):
    policy.stopping_output(-2., -.05, True, car_state(0.))
  assert policy.stopping_output(-.003, -.05, True, car_state(0.)) == pytest.approx(-.015)
