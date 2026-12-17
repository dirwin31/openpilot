from types import SimpleNamespace

from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD


def _state(*names):
  return SimpleNamespace(processes=[SimpleNamespace(name=name, shouldBeRunning=True, running=False) for name in names])


def _failures(fingerprint, *names):
  sd = SimpleNamespace(CP=SimpleNamespace(carFingerprint=fingerprint), sm={'managerState': _state(*names)})
  return SelfdriveD.manager_process_failures(sd)


def test_civic_phone_projection_restart_is_not_a_driving_failure():
  # Route 0000014e--dceede2097 (2026-12-16): projectiond exited as the phone dropped and paused Always On Lateral
  assert _failures('HONDA_CIVIC_2022', 'projectiond') == frozenset()
  assert _failures('HONDA_CIVIC_2022', 'projectiond', 'modeld') == frozenset({'modeld'})


def test_other_cars_still_count_phone_projection():
  assert _failures('HONDA_ACCORD', 'projectiond') == frozenset({'projectiond'})
