"""Collect the usage-report settings snapshot in a short-lived child process.

collect_settings loads the settings owners and their UI dependencies, about
27 MB that would otherwise stay in the always-running usage_stats process.
Reports are sent parked, so the child only runs while parked.
"""

import base64
import json
import os
import sys
from collections.abc import Callable

from openpilot.starpilot.galaxy.isolated_analysis import IsolatedCancelled, IsolatedFailed, die_with_parent, run

WORKER = (sys.executable, '-m', 'openpilot.starpilot.analytics.isolated_settings')
TIMEOUT_SECONDS = 90.0
MAX_REQUEST_BYTES = 1_000_000


def collect_settings_isolated(cp, *, permitted: Callable[[], bool], timeout: float = TIMEOUT_SECONDS, worker=WORKER, **kwargs) -> dict:
  """Same result as collect_settings(Params(), cp); the child reads the same Params store."""
  request = {'car_params': base64.b64encode(cp.to_bytes()).decode() if cp is not None else None}
  try:
    result = run(request, permitted=permitted, timeout=timeout, worker=worker, **kwargs)
  except IsolatedCancelled:
    raise RuntimeError('Settings snapshot cancelled') from None
  except IsolatedFailed as error:
    raise RuntimeError(f'Settings snapshot failed: {error.kind}: {error}') from None
  if not isinstance(result, dict):
    raise RuntimeError('Settings snapshot is invalid')
  return result


def _collect(request: dict) -> dict:
  from openpilot.common.params import Params
  from openpilot.starpilot.analytics.settings import collect_settings
  raw = request.get('car_params')
  if raw is None:
    return collect_settings(Params(), None)
  from opendbc.car.structs import car
  with car.CarParams.from_bytes(base64.b64decode(raw)) as reader:
    return collect_settings(Params(), reader.as_builder())


def main() -> int:
  parent = os.getppid()
  die_with_parent()
  if parent == 1:
    return 1
  try:
    os.nice(10)
  except OSError:
    pass
  try:
    request = json.loads(sys.stdin.buffer.read(MAX_REQUEST_BYTES))
    if not isinstance(request, dict):
      raise ValueError('Invalid settings request')
    reply = {'result': _collect(request)}
  except Exception as error:
    reply = {'error': type(error).__name__, 'message': str(error)[:200]}
  sys.stdout.buffer.write(json.dumps(reply, separators=(',', ':')).encode())
  sys.stdout.buffer.flush()
  return 0


if __name__ == '__main__':
  sys.exit(main())
