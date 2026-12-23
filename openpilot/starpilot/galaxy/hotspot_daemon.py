"""Unprivileged manager process; a closed pipe revokes the root worker's lease."""
import json
import os
import select
import signal
import subprocess
import threading
import time

from openpilot.starpilot.galaxy.hotspot import HotspotSettings, STATUS_PATH, atomic_json, held_phones, paused
from openpilot.starpilot.galaxy.network_prefs import NetworkManagerCli, OWN_PROFILES, UUID, split_terse
from openpilot.starpilot.system.phone_projection import settings as projection_settings
from openpilot.starpilot.system.pipe_worker import spawn


REJOIN_EVERY_S = 30.0
REJOIN_ATTEMPTS = 20


def disconnect_home(cli):
  """Take the home network off wlan0 for the drive hotspot; returns the UUIDs taken down so rejoin_home can bring them back."""
  # Target the active connection itself. A StarPort takeover between lookup and
  # deactivation must never cause us to disconnect the whole wlan0 device.
  active = cli.call('-t', '-f', 'DEVICE,TYPE,UUID,NAME', 'connection', 'show', '--active')
  down = []
  for line in active.splitlines():
    fields = split_terse(line, 4)
    if len(fields) != 4:
      continue
    device, kind, uuid, name = fields
    if device == 'wlan0' and kind == '802-11-wireless' and UUID.fullmatch(uuid) and name not in OWN_PROFILES:
      mode = cli.call('-g', '802-11-wireless.mode', 'connection', 'show', 'uuid', uuid).strip()
      if mode == 'infrastructure':
        cli.call('connection', 'down', 'uuid', uuid)
        down.append(uuid)
  return down


def rejoin_home(cli, parked):
  """Bring back networks disconnect_home took down. NetworkManager blocks autoconnect on a connection the user
  deactivated, so without this the comma stays off home Wi-Fi until reboot. parked maps UUID -> attempts so far."""
  for uuid in list(parked):
    try:
      cli.call('connection', 'up', 'uuid', uuid, '--wait', '20', timeout=30)
    except OSError:
      parked[uuid] += 1
      if parked[uuid] >= REJOIN_ATTEMPTS:
        del parked[uuid]
    else:
      del parked[uuid]


def main():
  from openpilot.common.hardware import PC
  if PC or os.environ.get('OPENPILOT_PREFIX'):
    raise RuntimeError('Hotspot requires the primary comma instance')
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  params, cli = Params(), NetworkManagerCli()
  logged = None  # the hotspot's last logged (state, channel): which band it ran on during a drive, logged on change
  settings = HotspotSettings()
  stop = threading.Event()
  signal.signal(signal.SIGINT, lambda *_: stop.set())
  signal.signal(signal.SIGTERM, lambda *_: stop.set())
  child, revision, buffer, last_reply = None, None, b'', 0.0
  runtime = {'active': False, 'state': 'disabled', 'reason': ''}
  parked, next_rejoin = {}, 0.0
  try:
    while not stop.is_set():
      try:
        config = settings.read()
        revision = settings.revision(config)
        drive_hotspot = projection_settings.load().hotspot_override(params)
        if drive_hotspot and not config['password']:
          config = settings.provision(config)
          revision = settings.revision(config)
        if drive_hotspot:
          try:
            parked.update(dict.fromkeys(disconnect_home(cli), 0))
          except OSError:
            pass  # An association may already have ended. Retry without stopping the hotspot.
        hotspot_enabled = config['enabled'] if drive_hotspot is None else drive_hotspot
        if not hotspot_enabled:
          if child is not None:
            child.stdin.close()
            child.wait(timeout=20)
            child.stdout.close()
            child = None
          runtime = {'active': False, 'state': 'disabled', 'reason': ''}
        if not drive_hotspot and parked and time.monotonic() >= next_rejoin:
          next_rejoin = time.monotonic() + REJOIN_EVERY_S
          rejoin_home(cli, parked)
        if hotspot_enabled:
          if child is None:
            child = spawn('starpilot-galaxy-hotspot', 'openpilot.starpilot.galaxy.hotspot_worker')
            buffer = b''
            last_reply = time.monotonic()
            runtime = {'active': False, 'state': 'starting', 'reason': 'Starting hotspot service.'}
          if child.poll() is not None:
            raise RuntimeError('Worker exited')
          standing_down = not drive_hotspot and paused()
          child.stdin.write(json.dumps({**config, 'enabled': not standing_down, 'deny': held_phones()}).encode() + b'\n')
          child.stdin.flush()
          stdout = child.stdout
          if stdout is None:
            raise RuntimeError('Worker output pipe unavailable')
          if select.select([stdout], [], [], 1)[0]:
            data = os.read(stdout.fileno(), 4097)
            if not data:
              raise RuntimeError('Worker disconnected')
            buffer += data
            if len(buffer) > 4096:
              raise ValueError('Oversized status')
            while b'\n' in buffer:
              line, buffer = buffer.split(b'\n', 1)
              runtime = json.loads(line)
              if drive_hotspot and runtime.get('revision') == settings.revision({**config, 'enabled': True}):
                runtime['revision'] = revision
              last_reply = time.monotonic()
          if standing_down:
            runtime = {'active': False, 'state': 'waiting', 'reason': 'Paused while the comma joins Wi-Fi.', 'revision': revision}
          elif runtime.get('state') == 'disabled':
            runtime = {'active': False, 'state': 'starting', 'reason': 'Starting hotspot service.', 'revision': revision}
          if time.monotonic() - last_reply > 20:
            raise RuntimeError('Worker unresponsive')
        atomic_json(STATUS_PATH, {**runtime, 'revision': runtime.get('revision', revision), 'updated': time.monotonic()})
        if (runtime.get('state'), runtime.get('channel')) != logged:
          logged = (runtime.get('state'), runtime.get('channel'))
          cloudlog.info(f"galaxy hotspot {logged[0]} channel={logged[1]} reason={runtime.get('reason', '')!r}")
      except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if child is not None:
          if not child.stdin.closed:
            child.stdin.close()
          try:
            child.wait(timeout=20)
          except subprocess.TimeoutExpired:
            # Lease expiry is enforced independently inside the privileged worker.
            pass
          child.stdout.close()
          child = None
        atomic_json(STATUS_PATH, {'active': False, 'state': 'error', 'reason': 'Hotspot service unavailable.',
                                 'revision': revision, 'updated': time.monotonic()})
        stop.wait(15)
      stop.wait(2)
  finally:
    if child is not None and not child.stdin.closed:
      child.stdin.close()
    atomic_json(STATUS_PATH, {'active': False, 'state': 'disabled', 'reason': 'Hotspot service stopped.',
                             'revision': revision, 'updated': time.monotonic()})


if __name__ == '__main__':
  main()
