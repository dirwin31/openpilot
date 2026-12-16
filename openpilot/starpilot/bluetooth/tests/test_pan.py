"""Fake-bus and routing tests for Bluetooth PANU hotspot owner."""
from __future__ import annotations

import subprocess

import pytest

from openpilot.starpilot.bluetooth.owner import BluetoothRejected, BluetoothUnavailable
from openpilot.starpilot.bluetooth.pan import (
  BACKOFF_SECONDS,
  GIVEN_UP_RETRY_S,
  HEALTH_FAIL_THRESHOLD,
  HEALTH_PROBE_INTERVAL_S,
  IAP2_UUID,
  NAP_UUID,
  NM_ACTIVE_STATE_ACTIVATED,
  NM_ACTIVE_STATE_ACTIVATING,
  NM_BT_CAPABILITY_NAP,
  NM_DEVICE_STATE_ACTIVATED,
  NM_DEVICE_STATE_FAILED,
  NM_DEVICE_STATE_IP_CONFIG,
  NM_METERED_YES,
  PAN_DNS_PRIORITY,
  PAN_ROUTE_METRIC,
  PROFILE_ID,
  BluetoothPanOwner,
  PanRoutePolicy,
  pan_interface_unhealthy,
  pan_profile_settings,
  pan_uplink_active,
  read_config,
)
from openpilot.starpilot.bluetooth.radio_preference import RadioPreference


PHONE_A = 'AA:BB:CC:DD:EE:01'
PHONE_B = 'AA:BB:CC:DD:EE:02'


class FakePanBus:
  def __init__(self) -> None:
    self.bluez_bus_owner = ':1.10'
    self.nm_bus_owner = ':1.20'
    self.adapter_path = '/org/bluez/hci0'
    self.adapter_powered = True
    self.devices: dict[str, dict] = {
      PHONE_A: {
        'path': '/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01',
        'address': PHONE_A,
        'name': 'Danny iPhone',
        'paired': True,
        'connected': True,
        'blocked': False,
        'uuids': (IAP2_UUID, NAP_UUID),
        'has_nap': True,
        'network_connected': False,
        'network_interface': '',
      },
      PHONE_B: {
        'path': '/org/bluez/hci0/dev_AA_BB_CC_DD_EE_02',
        'address': PHONE_B,
        'name': 'Backup iPhone',
        'paired': True,
        'connected': False,
        'blocked': False,
        'uuids': (IAP2_UUID, NAP_UUID),
        'has_nap': True,
        'network_connected': False,
        'network_interface': '',
      },
    }
    self.nm_devices: dict[str, dict] = {
      PHONE_A: {'path': '/org/freedesktop/NetworkManager/Devices/10', 'address': PHONE_A,
                'capabilities': NM_BT_CAPABILITY_NAP, 'has_nap': True, 'state': 30, 'ip_interface': ''},
      PHONE_B: {'path': '/org/freedesktop/NetworkManager/Devices/11', 'address': PHONE_B,
                'capabilities': NM_BT_CAPABILITY_NAP, 'has_nap': True, 'state': 30, 'ip_interface': ''},
    }
    self.connections: dict[str, dict] = {}
    self.active: dict | None = None
    self.activations: list[tuple[str, str]] = []
    self.deactivations: list[str] = []
    self.bluez_disconnects: list[str] = []
    self.activate_error: Exception | None = None
    self.on_activate = None
    self._seq = 0
    self.closed = False

  def close(self) -> None:
    self.closed = True

  def bluez_owner(self) -> str:
    return self.bluez_bus_owner

  def nm_owner(self) -> str:
    return self.nm_bus_owner

  def bluez_state(self) -> dict:
    if not self.bluez_bus_owner:
      raise BluetoothUnavailable('bluez down')
    return {
      'adapter_path': self.adapter_path,
      'adapter_address': '11:22:33:44:55:66',
      'powered': self.adapter_powered,
      'devices': {k: dict(v) for k, v in self.devices.items()},
    }

  def nm_connections(self) -> list[tuple[str, dict]]:
    return list(self.connections.items())

  def ensure_profile(self, profile_uuid: str, address: str) -> str:
    settings = pan_profile_settings(profile_uuid, address)
    # Match existing UUID or clean stale duplicates with PROFILE_ID
    existing = ''
    for path, data in list(self.connections.items()):
      conn = data.get('connection', {})
      if conn.get('uuid') == profile_uuid:
        existing = path
    unwrapped = {
      section: {k: v[1] for k, v in fields.items()}
      for section, fields in settings.items()
    }
    if existing:
      self.connections[existing] = unwrapped
      return existing
    self._seq += 1
    path = f'/org/freedesktop/NetworkManager/Settings/{self._seq}'
    self.connections[path] = unwrapped
    return path

  def delete_profile(self, profile_uuid: str) -> None:
    for path, data in list(self.connections.items()):
      conn = data.get('connection', {})
      if profile_uuid and conn.get('uuid') == profile_uuid:
        del self.connections[path]

  def nm_bt_device(self, address: str) -> dict | None:
    return dict(self.nm_devices[address]) if address in self.nm_devices else None

  def nm_active_connection(self, profile_uuid: str) -> dict | None:
    if self.active and self.active.get('uuid') == profile_uuid:
      return dict(self.active)
    return None

  def activate_profile(self, connection_path: str, device_path: str) -> str:
    if self.activate_error is not None:
      raise self.activate_error
    self.activations.append((connection_path, device_path))
    settings = self.connections[connection_path]
    prof_uuid = settings['connection']['uuid']
    dev_addr = next((addr for addr, dev in self.nm_devices.items() if dev['path'] == device_path), '')
    active_path = f'/org/freedesktop/NetworkManager/ActiveConnection/{len(self.activations)}'
    self.active = {
      'path': active_path,
      'uuid': prof_uuid,
      'address': dev_addr,
      'state': NM_ACTIVE_STATE_ACTIVATED,
      'ip_interface': 'bnep0',
      'device_state': NM_DEVICE_STATE_ACTIVATED,
      'device_reason': 0,
      'gateway': '172.20.10.1',
      'nameservers': ['172.20.10.1'],
      'default': True,
      'default6': False,
    }
    if self.on_activate is not None:
      self.on_activate(active_path)
    return active_path

  def deactivate_connection(self, active_path: str) -> None:
    self.deactivations.append(active_path)
    if self.active and self.active.get('path') == active_path:
      self.active = None


def make_owner(tmp_path, *, bus=None, parked=None, clock=None, routes=None, tcp_ok=None, dns_ok=None,
               radio_on: bool = True, policy_cmds=None, logs=None, supported=True, order=('wifi', 'cellular', 'bluetooth')):
  bus = bus or FakePanBus()
  parked = parked or (lambda: True)
  now = [100.0]
  clock = clock or (lambda: now[0])
  pref_path = tmp_path / 'BluetoothEnabled'
  if radio_on:
    pref_path.write_bytes(b'1')
  else:
    pref_path.write_bytes(b'0')
  policy_calls = policy_cmds if policy_cmds is not None else []

  def fake_run(cmd, **kwargs):
    policy_calls.append(list(cmd))
    return subprocess.CompletedProcess(cmd, 0, '[]', '')

  policy = PanRoutePolicy(run=fake_run, owned_path=tmp_path / 'pan.policy')
  routes_fn = routes or list
  tcp_fn = tcp_ok or (lambda iface: iface == 'bnep0')
  dns_fn = dns_ok or (lambda iface, _ns: iface == 'bnep0')
  log_list = logs if logs is not None else []
  owner = BluetoothPanOwner(
    parked,
    root=tmp_path,
    status_path=tmp_path / 'status.json',
    radio_preference=RadioPreference(pref_path),
    bus_factory=lambda: bus,
    route_policy=policy,
    routes_reader=routes_fn,
    route_interface=lambda: "bnep0",
    probe_tcp_fn=tcp_fn,
    probe_dns_fn=dns_fn,
    clock=clock,
    log=lambda event, **fields: log_list.append((event, fields)),
    supported=lambda: supported,
    uplink_order=lambda: list(order),
  )
  return owner, bus, now, pref_path, policy_calls, log_list


def test_profile_settings_match_nm_dbus_spec():
  prof_uuid = '11111111-2222-4333-8444-555555555555'
  settings = pan_profile_settings(prof_uuid, PHONE_A)
  assert settings['connection']['id'] == ('s', PROFILE_ID)
  assert settings['connection']['uuid'] == ('s', prof_uuid)
  assert settings['connection']['type'] == ('s', 'bluetooth')
  assert settings['connection']['autoconnect'] == ('b', False)
  assert settings['connection']['metered'] == ('i', NM_METERED_YES)
  assert settings['bluetooth']['type'] == ('s', 'panu')
  assert settings['bluetooth']['bdaddr'] == ('ay', bytes.fromhex(PHONE_A.replace(':', '')))
  assert settings['ipv4']['route-metric'] == ('x', PAN_ROUTE_METRIC)
  assert settings['ipv4']['dns-priority'] == ('i', PAN_DNS_PRIORITY)
  assert settings['ipv6']['route-metric'] == ('x', PAN_ROUTE_METRIC)


def test_disabled_by_default_preserves_unowned_profile(tmp_path):
  bus = FakePanBus()
  bus.connections['/org/nm/stray'] = {'connection': {'id': PROFILE_ID, 'uuid': '99999999-9999-4999-8999-999999999999'}}
  owner, _, _, _, _, _ = make_owner(tmp_path, bus=bus)
  snap = owner.reconcile_once()
  assert snap['enabled'] is False
  assert snap['state'] == 'disabled'
  assert "/org/nm/stray" in bus.connections
  assert bus.activations == []


def _reconcile_settled(owner: BluetoothPanOwner) -> dict:
  first = owner.reconcile_once()
  return owner.reconcile_once() if first['state'] == 'connecting' else first


def test_enable_reuses_uuid_activates_only_selected_and_disable_keeps_bond(tmp_path):
  logs = []
  owner, bus, now, _, _, _ = make_owner(tmp_path, logs=logs)
  snap = owner.enable(PHONE_A)
  assert snap['enabled'] is True
  assert snap['address'] == PHONE_A
  first_uuid = snap['profileUuid']
  assert first_uuid

  assert owner.reconcile_once()['state'] == 'connecting'
  state = owner.reconcile_once()
  assert state['state'] == 'active'
  assert state['carryingDefault'] is True
  assert state['internetOk'] is True
  assert state['interface'] == 'bnep0'
  assert len(bus.connections) == 1
  assert len(bus.activations) == 1
  assert PHONE_B not in str(bus.activations)
  assert pan_uplink_active(tmp_path / 'status.json', lambda: now[0]) is True

  # Re-enabling same peer reuses the exact same UUID and profile count stays 1
  snap2 = owner.enable(PHONE_A)
  assert snap2['profileUuid'] == first_uuid
  assert read_config(tmp_path)['profileUuid'] == first_uuid
  owner.reconcile_once()
  assert len(bus.connections) == 1

  # Disable deactivates ONLY NM connection and deletes profile; never calls BlueZ Disconnect
  off = owner.disable()
  assert off['enabled'] is False
  assert off['state'] == 'disabled'
  assert bus.active is None
  assert len(bus.deactivations) == 1
  assert bus.connections == {}
  assert bus.bluez_disconnects == []
  assert pan_uplink_active(tmp_path / 'status.json', lambda: now[0]) is False

  # Sanitized logs never contain full MAC or raw phone name
  serialized = repr(logs)
  assert PHONE_A not in serialized
  assert 'Danny iPhone' not in serialized


def test_park_gate_and_unpaired_validation(tmp_path):
  parked = [False]
  owner, bus, _, _, _, _ = make_owner(tmp_path, parked=lambda: parked[0])
  with pytest.raises(BluetoothRejected) as exc:
    owner.enable(PHONE_A)
  assert exc.value.code == 'park_required'

  parked[0] = True
  bus.devices[PHONE_B]['paired'] = False
  with pytest.raises(BluetoothRejected) as exc2:
    owner.enable(PHONE_B)
  assert exc2.value.code == 'not_paired'


def test_phone_switch_and_generation_guard_cancels_stale_activation(tmp_path):
  owner, bus, _, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)

  def supersede(_active_path):
    # Simulate user switching to PHONE_B while PHONE_A activation returns
    owner._generation += 1

  bus.on_activate = supersede
  owner.reconcile_once()
  assert bus.deactivations  # Stale activation was immediately deactivated


def test_switching_peers_and_forgetting_cleans_up_profile(tmp_path):
  owner, bus, _, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  assert bus.active['address'] == PHONE_A

  owner.enable(PHONE_B)
  assert bus.active is None
  state = _reconcile_settled(owner)
  assert state['address'] == PHONE_B
  assert state['state'] == 'active'
  assert bus.active['address'] == PHONE_B
  assert len(bus.connections) == 1

  # Forget peer cleans up everything
  owner.forget_peer(PHONE_B)
  assert owner.snapshot()['enabled'] is False
  assert bus.active is None
  assert bus.connections == {}


def test_unpairing_in_bluez_disables_and_deletes_profile(tmp_path):
  owner, bus, _, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  bus.devices[PHONE_A]['paired'] = False
  state = owner.reconcile_once()
  assert state['enabled'] is False
  assert state['state'] == 'disabled'
  assert bus.connections == {}


def test_radio_off_and_blocked_suppress_attempts_without_powering_radio(tmp_path):
  owner, bus, _, pref_path, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  pref_path.write_bytes(b'0')
  state = owner.reconcile_once()
  assert state['state'] == 'radio_off'
  assert bus.active is None
  assert pref_path.read_bytes() == b'0'  # Never turns radio back on

  # Radio returns -> resumes cleanly
  pref_path.write_bytes(b'1')
  state = _reconcile_settled(owner)
  assert state['state'] == 'active'

  # CarOnlyKeeper blocks phone -> pauses without unblocking
  bus.devices[PHONE_A]['blocked'] = True
  state = owner.reconcile_once()
  assert state['state'] == 'waiting_phone'
  assert bus.active is None


def test_nm_and_bluez_restart_reconcile_cleanly(tmp_path):
  owner, bus, _, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  bus.nm_bus_owner = ':1.99'
  bus.active = None
  state = _reconcile_settled(owner)
  assert state['state'] == 'active'
  assert len(bus.connections) == 1
  bus.bluez_bus_owner = ':1.88'
  state = _reconcile_settled(owner)
  assert state['state'] == 'active'


def test_route_preference_dead_primary_policy_and_hysteresis(tmp_path):
  routes = [[{'dst': 'default', 'dev': 'wlan0', 'metric': 600}]]
  healthy = {'wlan0': True, 'bnep0': True}
  dns_healthy = {'bnep0': True}
  policy_cmds = []
  owner, bus, now, _, _, _ = make_owner(
    tmp_path,
    routes=lambda: routes[0],
    tcp_ok=lambda iface: healthy.get(iface, False),
    dns_ok=lambda iface, _ns: dns_healthy.get(iface, False),
    policy_cmds=policy_cmds,
  )
  owner.enable(PHONE_A)
  # Working wlan0 ranked above the hotspot -> standby without ever linking to the iPhone
  s1 = _reconcile_settled(owner)
  assert s1['state'] == 'standby'
  assert s1['connected'] is False and s1['detail'] == 'Standing by; Wi-Fi is in use.'
  assert bus.activations == []
  assert not any('table' in cmd and '18083' in cmd and 'add' in cmd for cmd in policy_cmds)

  # Dead wlan0 default route remains -> one failed check is not enough to dial
  healthy['wlan0'] = False
  assert owner.reconcile_once()['state'] == 'standby'
  assert bus.activations == []
  # Confirmed dead -> dial, then the policy table 18083 overrides default without touching local routes
  assert owner.reconcile_once()['state'] == 'connecting'
  s2 = owner.reconcile_once()
  assert s2['state'] == 'active'
  assert s2['carryingDefault'] is True
  assert any('17990' in cmd and 'suppress_prefixlength' in cmd for cmd in policy_cmds)
  assert any('17991' in cmd and '18083' in cmd for cmd in policy_cmds)

  # Primary wlan0 recovers -> policy removed and the iPhone link dropped, back to standby
  healthy['wlan0'] = True
  s3 = owner.reconcile_once()
  assert s3['state'] == 'standby'
  assert s3['carryingDefault'] is False
  assert bus.active is None and len(bus.deactivations) == 1
  assert any('del' in cmd and '17991' in cmd for cmd in policy_cmds)

  # Primary dead again, PAN DNS fails -> hysteresis requires HEALTH_FAIL_THRESHOLD failures
  healthy['wlan0'] = False
  owner.reconcile_once()
  owner.reconcile_once()
  s4 = owner.reconcile_once()
  assert s4['state'] == 'active'
  now[0] += HEALTH_PROBE_INTERVAL_S + 1
  assert owner.reconcile_once()['state'] == 'active'  # Single probe blip shouldn't flap

  dns_healthy['bnep0'] = False
  for _ in range(HEALTH_FAIL_THRESHOLD):
    now[0] += HEALTH_PROBE_INTERVAL_S + 1
    s5 = owner.reconcile_once()
  assert s5['state'] == 'error'
  assert s5['errorCode'] == 'internet_unavailable'
  assert s5['carryingDefault'] is False
  assert pan_interface_unhealthy('bnep0', tmp_path / 'status.json', lambda: now[0]) is True


@pytest.mark.parametrize('order, up, expected', [
  (['bluetooth', 'wifi', 'cellular'], {'wlan0', 'ppp0'}, 'active'),    # ranked first: used whenever the iPhone is there
  (['wifi', 'bluetooth', 'cellular'], {'ppp0'}, 'active'),             # above cellular, Wi-Fi absent
  (['wifi', 'bluetooth', 'cellular'], {'wlan0', 'ppp0'}, 'standby'),   # below working Wi-Fi
  (['wifi', 'cellular', 'bluetooth'], {'ppp0'}, 'standby'),            # last: cellular covers it
  (['bluetooth', 'wifi', 'cellular'], {'eth0'}, 'standby'),            # Ethernet always outranks the hotspot
])
def test_ranking_decides_when_the_hotspot_carries_traffic(tmp_path, order, up, expected):
  metrics = {'wlan0': 600, 'ppp0': 1000, 'eth0': 100}
  routes = [{'dst': 'default', 'dev': dev, 'metric': metrics[dev]} for dev in sorted(up)]
  policy_cmds = []
  owner, bus, *_ = make_owner(tmp_path, routes=lambda: routes, tcp_ok=lambda iface: iface in up or iface == 'bnep0',
                              policy_cmds=policy_cmds, order=order)
  owner.enable(PHONE_A)
  state = _reconcile_settled(owner)
  assert state['state'] == expected
  if expected == 'active':
    assert state['carryingDefault'] is True and len(bus.activations) == 1
    assert any('17991' in cmd and '18083' in cmd for cmd in policy_cmds)  # overrides the lower-ranked route
  else:
    assert bus.activations == []


def test_an_attempt_the_iphone_drops_backs_off_instead_of_redialing(tmp_path):
  logs = []
  parked = [True]
  owner, bus, now, *_ = make_owner(tmp_path, logs=logs, parked=lambda: parked[0])
  # NetworkManager fails and forgets the attempt before the next pass, as when Allow Others to Join is off.
  bus.on_activate = lambda _path: setattr(bus, 'active', None)
  owner.enable(PHONE_A)
  assert owner.reconcile_once()['state'] == 'connecting'
  dropped = owner.reconcile_once()
  assert dropped['state'] == 'error' and dropped['errorCode'] == 'hotspot_unavailable' and dropped['retrying'] is True
  assert 'Allow Others to Join' in dropped['detail']
  for _ in range(5):
    owner.reconcile_once()
  assert len(bus.activations) == 1

  gaps = []
  for delay in BACKOFF_SECONDS[:-1]:
    now[0] += delay - 0.5
    owner.reconcile_once()
    attempts = len(bus.activations)
    now[0] += 1.0
    owner.reconcile_once()
    owner.reconcile_once()
    gaps.append(len(bus.activations) - attempts)
  assert gaps == [1] * (len(BACKOFF_SECONDS) - 1)
  assert sum(event == 'bt_pan_attempt_dropped' for event, _ in logs) == 1  # logged once per streak, not per retry

  # One last try after the longest wait, then the iPhone is left alone: every try flashes its hotspot indicator.
  now[0] += BACKOFF_SECONDS[-1] + 1
  owner.reconcile_once()
  owner.reconcile_once()
  assert len(bus.activations) == len(BACKOFF_SECONDS) + 1
  given_up = owner.reconcile_once()
  assert given_up['state'] == 'error' and given_up['retrying'] is False and 'within the hour' in given_up['detail']
  tries = len(BACKOFF_SECONDS) + 1
  now[0] += GIVEN_UP_RETRY_S - 1
  owner.reconcile_once()
  assert len(bus.activations) == tries

  # Overnight: one quiet try an hour, each refusal going straight back to waiting, and no Retry needed.
  for _ in range(3):
    now[0] += 2
    owner.reconcile_once()
    owner.reconcile_once()
    tries += 1
    assert len(bus.activations) == tries
    assert owner.reconcile_once()['retrying'] is False
    now[0] += GIVEN_UP_RETRY_S / 2
    owner.reconcile_once()
    assert len(bus.activations) == tries
    now[0] += GIVEN_UP_RETRY_S / 2 - 2

  # A new drive, the iPhone reconnecting over Bluetooth, and Retry each earn a fresh try at once.
  now[0] += 60
  parked[0] = False
  owner.reconcile_once()
  assert len(bus.activations) == tries + 1
  bus.devices[PHONE_A]['connected'] = False
  owner.reconcile_once()
  bus.devices[PHONE_A]['connected'] = True
  owner.reconcile_once()
  assert len(bus.activations) == tries + 2
  owner.retry()
  owner.reconcile_once()
  assert len(bus.activations) == tries + 3

  # Once the phone accepts, the next refusal starts from the shortest wait again.
  bus.on_activate = None
  owner.retry()
  assert _reconcile_settled(owner)['state'] == 'active'
  assert owner._failed_attempts == 0



def test_actionable_failures_backoff_and_manual_retry(tmp_path):
  owner, bus, now, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)

  # Missing NAP capability -> hotspot_unavailable with bounded exponential backoff
  bus.devices[PHONE_A]['has_nap'] = False
  bus.nm_devices[PHONE_A]['has_nap'] = False
  s1 = owner.reconcile_once()
  assert s1['state'] == 'error'
  assert s1['errorCode'] == 'hotspot_unavailable'
  assert s1['retrying'] is True

  # Before backoff expires, no new activation attempt
  bus.devices[PHONE_A]['has_nap'] = True
  bus.nm_devices[PHONE_A]['has_nap'] = True
  s2 = owner.reconcile_once()
  assert s2['retrying'] is True
  assert bus.activations == []

  # Manual retry clears backoff immediately
  owner.retry()
  s3 = _reconcile_settled(owner)
  assert s3['state'] == 'active'
  assert len(bus.activations) == 1

  # Stuck in IP_CONFIG past activation timeout -> address_failed
  owner.disable()
  owner.enable(PHONE_A)
  bus.active = {
    'path': '/org/freedesktop/NetworkManager/ActiveConnection/9',
    'uuid': owner.snapshot()['profileUuid'],
    'address': PHONE_A,
    'state': NM_ACTIVE_STATE_ACTIVATING,
    'ip_interface': '',
    'device_state': NM_DEVICE_STATE_IP_CONFIG,
    'device_reason': 0,
    'gateway': '',
    'nameservers': [],
    'default': False,
    'default6': False,
  }
  assert owner.reconcile_once()['state'] == 'connecting'
  now[0] += 35.0
  s4 = owner.reconcile_once()
  assert s4['state'] == 'error'
  assert s4['errorCode'] == 'address_failed'

  # DeviceState FAILED -> mapped cleanly
  now[0] += BACKOFF_SECONDS[0] + 1
  bus.active = {
    'path': '/org/freedesktop/NetworkManager/ActiveConnection/10',
    'uuid': owner.snapshot()['profileUuid'],
    'address': PHONE_A,
    'state': NM_ACTIVE_STATE_ACTIVATING,
    'ip_interface': '',
    'device_state': NM_DEVICE_STATE_FAILED,
    'device_reason': 5,
    'gateway': '',
    'nameservers': [],
    'default': False,
    'default6': False,
  }
  s5 = owner.reconcile_once()
  assert s5['errorCode'] == 'address_failed'


def test_reboot_recovery_with_persisted_config(tmp_path):
  bus = FakePanBus()
  owner1, _, _, _, _, _ = make_owner(tmp_path, bus=bus)
  owner1.enable(PHONE_A)
  saved_uuid = owner1.snapshot()['profileUuid']
  owner1.close()

  # Simulate reboot into new owner instance with same storage root
  bus2 = FakePanBus()
  owner2, _, _, _, _, _ = make_owner(tmp_path, bus=bus2)
  assert owner2.snapshot()['enabled'] is True
  assert owner2.snapshot()['profileUuid'] == saved_uuid
  state = _reconcile_settled(owner2)
  assert state['state'] == 'active'
  assert len(bus2.connections) == 1
  owner2.close()


def test_missing_phone_recovers_without_losing_selection(tmp_path):
  owner, bus, *_ = make_owner(tmp_path)
  selected = owner.enable(PHONE_A)
  phone = bus.devices.pop(PHONE_A)
  assert owner.reconcile_once()['state'] == 'waiting_phone'
  bus.devices[PHONE_A] = phone
  assert _reconcile_settled(owner)['profileUuid'] == selected['profileUuid']
  assert bus.active['address'] == PHONE_A


def test_paired_android_cannot_enable_iphone_hotspot(tmp_path):
  owner, bus, *_ = make_owner(tmp_path)
  bus.devices[PHONE_A]['uuids'] = (NAP_UUID,)
  with pytest.raises(BluetoothRejected) as error:
    owner.enable(PHONE_A)
  assert error.value.code == 'not_iphone'
  assert not owner.snapshot()['enabled']


def test_handoff_waits_for_kernel_route(tmp_path):
  owner, _, *_ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  owner.route_interface = lambda: 'spuplink0'
  assert not _reconcile_settled(owner)['carryingDefault']
  owner.route_interface = lambda: 'bnep0'
  assert owner.reconcile_once()['carryingDefault']


def test_disable_while_activation_is_blocked(tmp_path):
  from concurrent.futures import ThreadPoolExecutor
  from threading import Event

  owner, bus, *_ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  started, finish = Event(), Event()

  def wait_for_disable(_path):
    started.set()
    assert finish.wait(5)

  bus.on_activate = wait_for_disable
  with ThreadPoolExecutor(max_workers=2) as pool:
    pending = pool.submit(owner.reconcile_once)
    assert started.wait(2)
    try:
      assert not pool.submit(owner.disable).result(timeout=2)['enabled']
      assert owner.snapshot()['state'] == 'disabled'
    finally:
      finish.set()
    assert not pending.result(timeout=2)['enabled']
  owner.reconcile_once()
  assert bus.active is None
  assert not bus.connections


def test_fifo_status_is_ignored(tmp_path):
  import os
  status = tmp_path / 'status.json'
  os.mkfifo(status)
  assert not pan_uplink_active(status)


def test_nm_profiles_with_same_display_name_are_independent(monkeypatch):
  from openpilot.starpilot.bluetooth.pan import PanBus

  owned = '11111111-2222-4333-8444-555555555555'
  foreign = '99999999-9999-4999-8999-999999999999'
  bus = PanBus()
  monkeypatch.setattr(bus, 'nm_connections', lambda: [
    ('/foreign', {'connection': {'id': PROFILE_ID, 'uuid': foreign}}),
    ('/owned', {'connection': {'id': PROFILE_ID, 'uuid': owned}}),
  ])
  calls = []
  monkeypatch.setattr(bus, '_call', lambda service, path, iface, method, *args, **kwargs: calls.append((path, method)))
  bus.ensure_profile(owned, PHONE_A)
  bus.delete_profile('')
  bus.delete_profile(owned)
  assert calls == [('/owned', 'Update'), ('/owned', 'Save'), ('/owned', 'Delete')]


def test_external_forget_reaches_running_owner(tmp_path):
  from openpilot.starpilot.bluetooth.pan import forget_saved_peer
  owner, bus, *_ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  forget_saved_peer(PHONE_A, tmp_path)
  assert not owner.reconcile_once()['enabled']
  assert not bus.connections
  assert not read_config(tmp_path)['profileUuid']


@pytest.mark.parametrize('enabled,delay', [(False, None), (True, HEALTH_PROBE_INTERVAL_S)])
def test_stable_worker_waits_for_probe_interval_or_user_action(tmp_path, enabled, delay):
  from unittest.mock import Mock

  owner, bus, *_ = make_owner(tmp_path)
  if enabled:
    owner.enable(PHONE_A)
    _reconcile_settled(owner)
  bus.bluez_owner = Mock(wraps=bus.bluez_owner)
  owner._wake.wait = Mock(side_effect=lambda timeout: owner._stop.set())
  owner._run()
  owner._wake.wait.assert_called_once_with(delay)
  assert bus.bluez_owner.call_count == int(enabled)


def test_failing_reconcile_logs_once_until_it_recovers(tmp_path):
  from unittest.mock import Mock
  owner, _bus, *_, logs = make_owner(tmp_path)
  passes = iter([OSError('bus'), OSError('bus'), OSError('bus'), None, OSError('bus')])

  def reconcile():
    error = next(passes)
    if error is not None:
      raise error
    return {'connected': False}
  owner.reconcile_once = reconcile
  waits = []
  owner._wake.wait = Mock(side_effect=lambda timeout: waits.append(timeout) or len(waits) == 5 and owner._stop.set())
  owner._run()
  assert [fields for event, fields in logs if event == 'bt_pan_reconcile_error'] == [{'error': 'OSError'}] * 2


def test_ipv6_fallback_tracks_phone_gateway_and_preserves_local_routes(tmp_path):
  rows = ['[{"gateway":"fe80::1","metric":200}]']
  commands = []

  def run(cmd, **kwargs):
    commands.append(cmd)
    return subprocess.CompletedProcess(cmd, 0, rows[0], '')

  policy = PanRoutePolicy(run, tmp_path / 'policy')
  policy.apply('bnep0', '', override_ipv4=False)
  assert any('fe80::1' in cmd and 'bnep0' in cmd for cmd in commands)
  assert any('-6' in cmd and 'add' in cmd and 'suppress_prefixlength' in cmd for cmd in commands)
  assert not any('add' in cmd and '-6' not in cmd for cmd in commands)
  rows[0] = '[]'
  policy.apply('bnep0', '', override_ipv4=False)
  assert not policy.active_interface
  assert any('-6' in cmd and 'flush' in cmd for cmd in commands)


def test_a_kernel_without_bnep_says_so_instead_of_blaming_the_iphone(tmp_path):
  from openpilot.starpilot.bluetooth.pan import bnep_supported
  assert bnep_supported(tmp_path / 'bnep') is False
  (tmp_path / 'bnep').write_text('')
  assert bnep_supported(tmp_path / 'bnep') is True
  owner, bus, *_ = make_owner(tmp_path, supported=False)
  assert owner.snapshot()['supported'] is False
  with pytest.raises(BluetoothRejected) as error:
    owner.enable(PHONE_A)
  assert error.value.code == 'unsupported'
  # A hotspot turned on before the kernel lost support reports it rather than "Allow Others to Join".
  owner._save_config({'version': 1, 'enabled': True, 'address': PHONE_A, 'profileUuid': '11111111-2222-4333-8444-555555555555'})
  state = owner.reconcile_once()
  assert (state['state'], state['errorCode']) == ('error', 'unsupported')
