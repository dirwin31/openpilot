"""Copied to /run before activation; intentionally has no checkout imports.

An older checkout removes VERSION. Its existing phone_profile.release() restarts
bluealsa, so this retained launcher removes the v5 override and execs stock v4.
A reboot also removes /run overrides. Neither path modifies /usr or v4 state.
"""
from pathlib import Path
import os
import subprocess
import sys


def select(bundle: Path, legacy: Path, override: Path, reload):
  marker = bundle / 'VERSION'
  if marker.exists():
    if marker.read_text().strip() != '5.0.0':
      raise RuntimeError('Unsupported bundled BlueALSA version')
    binary = bundle / 'bin' / 'bluealsad'
    if not binary.is_file():
      raise RuntimeError('Incomplete BlueALSA 5 bundle')
    # Keep the existing scheduling policy; no new real-time priority over driving.
    return [str(binary), '-p', 'a2dp-source', '-p', 'a2dp-sink', '-c', 'SBC', '-c', 'LDAC']
  override.unlink(missing_ok=True)
  (legacy.parent.parent / 'starpilot-bluealsa-launch.py').unlink(missing_ok=True)
  reload()
  argv = ['/usr/bin/bluealsa', '-p', 'a2dp-source']
  if legacy.exists():
    argv += ['-p', 'a2dp-sink']
  return argv


# AGNOS starts every system service in /dev/cpusets/background: cores 0-1, which the driving processes keep ~90%
# busy, at 64 CPU shares against the app's 1024. There BlueALSA's decode thread waited ~4x as long as it ran.
# The app's own group (the cpuset root, as /usr/comma/run_in_app_group.sh uses) has every core and full shares.
# No affinity on top: set while openpilot has cores offline, the kernel keeps only the online ones for good.
APP_GROUP = Path('/dev/cpusets/cgroup.procs')


def leave_background(group: Path = APP_GROUP) -> bool:
  """Move this process (and so the daemon it execs) out of the background cpuset. Best effort: BlueALSA starts
  where it is if the group can't be joined. Scheduling policy and priority are left alone."""
  try:
    group.write_text(f'{os.getpid()}\n')
  except OSError:
    return False
  return True


if __name__ == '__main__':
  argv = select(*(Path(p) for p in sys.argv[1:]),
                reload=lambda: subprocess.run(['/usr/bin/systemctl', 'daemon-reload'], check=True, timeout=15))
  if argv[0] != '/usr/bin/bluealsa':
    Path('/data/starpilot/bluealsa5/lib').mkdir(mode=0o700, parents=True, exist_ok=True)
  leave_background()
  os.execv(argv[0], argv)
