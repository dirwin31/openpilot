from opendbc.car.honda.carstate import CIVIC_EPS_OVERRIDE_HOLD_FRAMES, civic_eps_override


def test_driver_override_acknowledgment_is_not_a_fault():
  # Route 0000014e--dceede2097 (2026-12-16): a firm turn of the wheel at 3,056 torque made the EPS report NO_TORQUE_ALERT_1,
  # which read as a temporary fault and dropped Always On Lateral for about a second
  override, hold = civic_eps_override("NO_TORQUE_ALERT_1", True, 0)
  assert override and hold == CIVIC_EPS_OVERRIDE_HOLD_FRAMES


def test_acknowledgment_is_held_briefly_after_the_driver_eases_off():
  hold = CIVIC_EPS_OVERRIDE_HOLD_FRAMES
  for _ in range(CIVIC_EPS_OVERRIDE_HOLD_FRAMES - 1):
    override, hold = civic_eps_override("NO_TORQUE_ALERT_1", False, hold)
    assert override
  override, hold = civic_eps_override("NO_TORQUE_ALERT_1", False, hold)
  assert not override and hold == 0


def test_alert_without_the_driver_steering_stays_a_fault():
  assert civic_eps_override("NO_TORQUE_ALERT_1", False, 0) == (False, 0)


def test_other_statuses_are_never_an_override():
  for status in ("NORMAL", "TMP_FAULT", "FAULT_1", "NO_TORQUE_ALERT_2", "LOW_SPEED_LOCKOUT"):
    assert not civic_eps_override(status, True, 0)[0]
