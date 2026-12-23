"""GATT operations admitted by the existing Bluetooth owner, including its AA lease."""
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.bluetooth.owner import ADAPTER, DEVICE, BluetoothOwner, BluetoothRejected, BluetoothUnavailable
from openpilot.starpilot.uniden.locks import normalize_lock
from openpilot.starpilot.uniden.policy import apply
from openpilot.starpilot.uniden.protocol import ALERT_UUID, WRITE_UUID, GATT, alert_key, model_for_name, parse_alerts, normalize_rules

STALE_S = 5
SNAPSHOT_S = 5.  # s: the detector's characteristic paths are re-found in a full BlueZ snapshot at least this often
RESYNC_S = 1.    # s: with notifications on, the alert characteristic is still read this often, in case one was missed
NOTIFY_LOG_S = 60.
SUBSCRIBE_RETRY_S = 10.  # s between attempts when the detector refuses notifications


class DetectorState:
  """Per-detector exchange memory shared by both displays; replaced when the detector changes or goes unused."""

  def __init__(self, address, now):
    self.address, self.used_at = address, now
    self.retry_at = 0.
    self.seen = None
    self.auto_mute = (None, 0.)
    self.timed_mute = False
    self.unmute = (None, 0, 0.)
    self.gatt = None  # (BlueZ bus name, adapter path, device path, {uuid: characteristic path}, found at)
    self.subscription = None  # (client, characteristic path, client's handle) while the alert notifications are on
    self.latest = None        # the newest alert value, sent by the detector or read
    self.read_at = 0.
    self.subscribe_retry_at = 0.
    self.pushes_seen = False  # until the detector has sent one, every exchange still reads
    self.counts = {'pushed': 0, 'read': 0, 'unparsed': 0, 'missed': 0, 'since': now}


def unsubscribe(state):
  if state.subscription is not None:
    client, _, subscription = state.subscription
    state.subscription, state.latest, state.pushes_seen = None, None, False
    try:
      client.unsubscribe(subscription)
    except (BluetoothRejected, BluetoothUnavailable, OSError):
      pass


def forget(state):
  """The detector disconnected or moved: find its characteristics again, and subscribe again if asked."""
  state.gatt = None
  unsubscribe(state)


def notified_alerts(client, state, path, model):
  """The newest alerts the detector sent, or None when a read is due: no subscription or value yet, the last read is
  RESYNC_S old, or the value does not parse (a notification split across packets, say)."""
  if state.subscription is None or state.subscription[0] is not client or state.subscription[1] != path:
    unsubscribe(state)
    if time.monotonic() < state.subscribe_retry_at:
      return None
    try:
      state.subscription = (client, path, client.subscribe(path))
    except (BluetoothRejected, BluetoothUnavailable, OSError):
      state.subscribe_retry_at = time.monotonic() + SUBSCRIBE_RETRY_S
      return None
  try:
    values = client.pushed(state.subscription[2])
  except (BluetoothRejected, BluetoothUnavailable, OSError):
    unsubscribe(state)
    return None
  if values:
    state.latest, state.pushes_seen = values[-1], True
    state.counts['pushed'] += len(values)
  if not state.pushes_seen or state.latest is None or time.monotonic() - state.read_at >= RESYNC_S:
    return None
  try:
    return parse_alerts(state.latest, model)
  except ValueError:
    state.counts['unparsed'] += 1
    return None


def detector_state(owner, address):
  now, state = time.monotonic(), getattr(owner, 'uniden', None)
  if state is None or state.address != address or now - state.used_at > STALE_S:
    if state is not None:
      unsubscribe(state)
    state = owner.uniden = DetectorState(address, now)
  state.used_at = now
  return state


def exchange(owner, address, model, session, *, mute=None, auto_mute=False, frequency_rules=None, situation=None, notify=False):
  rules = normalize_rules([] if frequency_rules is None else frequency_rules)
  situation = {**(situation or {})}
  situation['locks'] = [normalize_lock(lock) for lock in situation.get('locks', [])]
  if type(auto_mute) is not bool or type(notify) is not bool:
    raise ValueError('Invalid detector setting')
  if model not in ('R4', 'R8'):
    raise ValueError('Unsupported detector model')
  if not owner.lock.acquire(blocking=False):
    raise BluetoothRejected('Bluetooth is busy', code='busy')
  admitted = False
  try:
    lease = getattr(owner, 'phone_lease', None)
    def validate():
      if not owner.session_valid(session):
        raise BluetoothRejected('Session expired', code='session_expired')
      if BluetoothOwner._admission_busy(owner):
        raise BluetoothRejected('Finish Bluetooth discovery or pairing first', code='busy')
      if lease is not None and (owner.phone_lease is not lease or lease.released or lease.session is not None or
                               lease.enabled is None or not lease.enabled() or lease.selected_receiver is None or
                               lease.selected_receiver().upper() != lease.receiver or address == lease.receiver):
        raise BluetoothRejected('Android Auto Bluetooth owner changed', code='busy')
    validate()
    if lease is None:
      owner._admission_enter()
      admitted = True
    client = owner._client()
    state = detector_state(owner, address)
    # The detector polls at 10 Hz from each display. A full BlueZ snapshot (every paired device's services) is taken
    # only to find the detector's characteristics; between snapshots the adapter and the detector are checked with
    # their own properties, answered by the same BlueZ (bus name), at the same paths.
    cached, objects, gatt = state.gatt, None, None
    if cached is not None and time.monotonic() - cached[4] < SNAPSHOT_S:
      try:
        sender, adapter, path, paths, _ = cached
        props, adapter_sender = client.properties(adapter, ADAPTER)
        device_props, device_sender = client.properties(path, DEVICE)
        if adapter_sender == device_sender == sender:
          gatt = cached
      except (BluetoothRejected, BluetoothUnavailable, OSError):
        pass
    if gatt is None:
      state.gatt = None  # re-found below; a subscription on the same characteristic is kept
      objects = client._objects()
      adapter, props, sender = client.adapter_identity(objects)
    if props.get('Powered') is not True:
      raise BluetoothRejected('Turn on Bluetooth to connect the detector', code='radio_off')
    if props.get('Discovering') is True:
      raise BluetoothRejected('Finish Bluetooth discovery before connecting the detector', code='busy')
    if lease is not None and (adapter, sender) != (lease.adapter_path, lease.bluez_sender):
      raise BluetoothRejected('Android Auto adapter changed', code='changed')
    if objects is not None:
      device = next(((p, i[DEVICE]) for p, i in objects.items() if DEVICE in i and
                     i[DEVICE].get('Address', '').upper() == address and p.startswith(adapter + '/')), None)
      if device is None:
        raise BluetoothRejected('Pair the selected detector first', code='detector_pairing_required')
      path, props = device
    else:
      props = device_props
    if props.get('Address', '').upper() != address:
      forget(state)
      raise BluetoothRejected('Detector connection changed', code='changed')
    if props.get('Paired') is not True or props.get('Blocked') is True or model_for_name(props.get('Name')) != model:
      raise BluetoothRejected('Choose a paired detector with the matching model', code='detector_pairing_required')
    if props.get('Connected') is not True:
      forget(state)
      if mute is not None:
        raise BluetoothRejected('Detector disconnected; mute was not sent', code='changed')
      if time.monotonic() < state.retry_at:
        raise BluetoothRejected('Reconnecting to detector', code='reconnecting')
      state.retry_at = time.monotonic() + 15
      validate()
      try:
        client._call(path, DEVICE, 'Connect', timeout=3.0)
      except (BluetoothRejected, OSError) as error:
        if str(error) in ('org.bluez.Error.NotAuthorized', 'org.bluez.Error.AuthenticationFailed'):
          raise BluetoothRejected('Pair the detector again in Bluetooth settings', code='detector_pairing_required') from error
        raise BluetoothRejected('Reconnecting to detector', code='reconnecting') from error
      raise BluetoothRejected('Reconnecting to detector', code='reconnecting')
    if props.get('ServicesResolved') is not True:
      forget(state)
      raise BluetoothRejected('Reconnecting to detector', code='reconnecting')
    if objects is not None:
      paths = {p[GATT].get('UUID', '').lower(): name for name, p in objects.items() if name.startswith(path + '/') and GATT in p}
      if ALERT_UUID not in paths:
        raise BluetoothRejected('Detector alert characteristic is unavailable', code='changed')
      state.gatt = (sender, adapter, path, paths, time.monotonic())
    alerts = None
    if notify:
      alerts = notified_alerts(client, state, paths[ALERT_UUID], model)
    else:
      unsubscribe(state)
    if alerts is None:
      try:
        value = client._call(paths[ALERT_UUID], GATT, 'ReadValue', 'a{sv}', ({},), timeout=2.0)[0]
        alerts = parse_alerts(value, model)
      except Exception:
        forget(state)  # a characteristic that moved: the next read takes a full snapshot
        raise
      state.read_at, state.counts['read'] = time.monotonic(), state.counts['read'] + 1
      if state.subscription is not None:
        if state.pushes_seen and state.latest is not None and bytes(state.latest) != bytes(value):
          state.counts['missed'] += 1  # the detector changed without sending it
        state.latest = value
    if notify and time.monotonic() - state.counts['since'] >= NOTIFY_LOG_S:
      cloudlog.event('uniden_notify', subscribed=state.subscription is not None, **{k: v for k, v in state.counts.items() if k != 'since'})
      state.counts = {'pushed': 0, 'read': 0, 'unparsed': 0, 'missed': 0, 'since': time.monotonic()}
    observed_at = time.monotonic()
    def write(command):
      try:
        client._call(paths[WRITE_UUID], GATT, 'WriteValue', 'aya{sv}', (command, {'type': ('s', 'command')}), timeout=2.0)
      except Exception:
        forget(state)
        raise
      state.latest = None  # the next exchange reads the mute's result instead of an older sent value
    validate()
    try:
      current_props, current_sender = client.properties(adapter, ADAPTER)
      current, device_sender = client.properties(path, DEVICE)
    except (BluetoothRejected, BluetoothUnavailable, OSError):
      forget(state)
      raise BluetoothRejected('Bluetooth adapter changed', code='changed') from None
    if current_sender != sender or device_sender != sender or current_props.get('Powered') is not True:
      forget(state)
      raise BluetoothRejected('Bluetooth adapter changed', code='changed')
    if current.get('Paired') is not True or current.get('Connected') is not True:
      forget(state)
      raise BluetoothRejected('Detector connection changed', code='changed')
    state.seen = apply(alerts, rules, situation, state.seen, observed_at)
    automatic = bool(alerts) and all((auto_mute and a['filtered']) or a['quiet'] or a['timed'] for a in alerts)
    if not alerts:
      state.timed_mute = False
    # Retry an unacknowledged write at most twice per second, across both displays.
    key = (address, alert_key(alerts))
    last_key, last_at = state.auto_mute
    if not automatic:
      state.auto_mute = (None, 0.)
    automatic = automatic and (key != last_key or observed_at - last_at >= .5)
    command = ''
    if mute is not None:
      at = mute.get('observed_at')
      if type(at) not in (float, int) or not 0 <= time.monotonic() - at < 3 or not alerts or alert_key(alerts) != mute.get('alerts'):
        raise BluetoothRejected('Alert changed; tap the current alert', code='changed')
      if WRITE_UUID not in paths:
        raise BluetoothRejected('Detector mute characteristic is unavailable', code='changed')
    if mute is not None or (automatic and WRITE_UUID in paths):
      if not all(a['muted'] for a in alerts):
        validate()
        write(b'BTreqMUTE:1')
        if mute is None:
          state.auto_mute = (key, observed_at)
          if any(a['timed'] for a in alerts):
            state.timed_mute = True
        command = 'sent_unconfirmed'
    if state.unmute[0] == key and not any(a['muted'] for a in alerts):
      state.timed_mute = False
    if (situation.get('timed') and mute is None and not command and WRITE_UUID in paths and state.timed_mute and
        any(a['breakthrough'] and a['muted'] and a['mute_mode'] == 'manual' for a in alerts)):
      # Undoes only a timer's mute, capped per alert set.
      last_key, attempts, last_at = state.unmute
      attempts = attempts if last_key == key else 0
      if attempts < 3 and (last_key != key or observed_at - last_at >= 1):
        validate()
        write(b'BTreqMUTE:0')
        state.unmute = (key, attempts + 1, observed_at)
        command = 'unmute_sent_unconfirmed'
    return {'connected': True, 'address': address, 'model': model, 'alerts': alerts,
            'observed_at': observed_at, 'can_mute': WRITE_UUID in paths, 'command': command}
  finally:
    if admitted:
      owner._admission_leave()
    owner.lock.release()
