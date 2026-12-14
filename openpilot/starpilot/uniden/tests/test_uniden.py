import threading
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from openpilot.starpilot.bluetooth.owner import ADAPTER, DEVICE, BluetoothOwner, BluetoothRejected, BluetoothUnavailable
from openpilot.starpilot.system.starport.bluetooth_bridge import SharedBluetoothOwner
from openpilot.starpilot.uniden.protocol import ALERT_UUID, WRITE_UUID, GATT, DEFAULT_CONFIG, alert_key, normalize_config, parse_alerts
from openpilot.starpilot.uniden import transport
from openpilot.starpilot.uniden.transport import exchange
from openpilot.starpilot.uniden.service import DetectorService
from openpilot.starpilot.uniden.feed import DetectorFeed

ADDRESS = 'AA:BB:CC:DD:EE:FF'
ADAPTER_PATH = '/org/bluez/hci0'
PATH = ADAPTER_PATH + '/dev_AA_BB_CC_DD_EE_FF'
PACKET = b'1,00,KA,3,33,33.7850,R,1&1,00,K,4,45,24.1500,F,2&0&0'
CONFIG = {'enabled': True, 'address': ADDRESS, 'model': 'R8',
          'auto_mute': False, 'hide_filtered': False, 'frequency_rules': []}


def bluez(client, objects, bus=None):
  """BlueZ as the transport sees it: the whole tree, one object's properties, and the bus name that answered."""
  bus = bus if bus is not None else [':1.5']
  def properties(path, interface):
    try:
      return dict(objects[path][interface]), bus[0]
    except KeyError:
      raise BluetoothUnavailable('Bluetooth service could not be reached') from None
  client._objects.side_effect = lambda: objects
  client.adapter_identity.side_effect = lambda given=None: (ADAPTER_PATH, (objects if given is None else given)[ADAPTER_PATH][ADAPTER], bus[0])
  client.properties.side_effect = properties
  return bus


@pytest.fixture
def setup(tmp_path):
  objects = {ADAPTER_PATH: {ADAPTER: {'Powered': True}}, PATH: {DEVICE: {
    'Name': 'R8W@12', 'Address': ADDRESS, 'Paired': True, 'Connected': True, 'ServicesResolved': True}},
    PATH + '/service/alert': {GATT: {'UUID': ALERT_UUID}}, PATH + '/service/write': {GATT: {'UUID': WRITE_UUID}}}
  client = Mock()
  bluez(client, objects)
  client._call.return_value = (PACKET,)
  owner = SharedBluetoothOwner(lambda: False, session_valid=lambda s: s == ('live',),
                               bluez_factory=lambda: client, lock_path=tmp_path / 'owner.lock')
  return owner, client, objects


def test_packets_and_r4():
  alerts = parse_alerts(PACKET)
  assert alerts[0]['band'] == 'K' and alerts[0]['muted']
  assert alerts[1]['frequency'] == 33.785 and alerts[1]['direction'] == 'rear'
  assert all(a['direction'] == '' for a in parse_alerts(PACKET, 'R4'))
  assert parse_alerts(b'0&0&0&0') == []
  assert parse_alerts(b'1,00,LASER,8,0,5,F,1')[0]['frequency'] is None


def test_photo_radar_has_no_frequency_and_unknown_mute_keeps_alert():
  assert parse_alerts(b'1,00,MRCD,4,0,3,F,1')[0]['frequency'] is None
  assert parse_alerts(b'1,00,MRCT,4,0,x,F,1')[0]['frequency'] is None
  alert = parse_alerts(b'1,00,KA,3,0,33.785,F,8')[0]
  assert alert['band'] == 'KA' and alert['frequency'] == 33.785 and not alert['muted']


@pytest.mark.parametrize('packet', [b'', b'1,00,KA,9,0,33,F,1', b'1,00,KA,3,0,nan,F,1', b'1,00,K,3',
                                    b'0&broken', b'\xff'])
def test_bad_snapshots_rejected(packet):
  with pytest.raises(ValueError):
    parse_alerts(packet)


def test_read_and_mute_onroad(setup):
  owner, client, _ = setup
  state = exchange(owner, ADDRESS, 'R8', ('live',))
  assert owner.admission_file is None and state['connected']
  result = exchange(owner, ADDRESS, 'R8', ('live',), mute={'observed_at': state['observed_at'], 'alerts': alert_key(state['alerts'])})
  assert result['command'] == 'sent_unconfirmed'
  assert not result['alerts'][1]['muted']  # Never fabricate acknowledgment.
  assert client._call.call_args.args[2:] == ('WriteValue', 'aya{sv}', (b'BTreqMUTE:1', {'type': ('s', 'command')}))


def test_every_read_checks_the_adapter_and_detector_before_and_after_but_one_snapshot_finds_the_paths(setup):
  owner, client, _ = setup
  for _ in range(3):
    assert exchange(owner, ADDRESS, 'R8', ('live',))['connected']
  # The detector polls at 10 Hz from each display; BlueZ's whole tree is fetched only to find the characteristics.
  assert client._objects.call_count == 1
  checked = [c.args for c in client.properties.call_args_list]
  assert checked == [(ADAPTER_PATH, ADAPTER), (PATH, DEVICE)] * 5  # after the first read, then before and after each
  assert [c.args[2] for c in client._call.call_args_list] == ['ReadValue'] * 3


def test_a_characteristic_that_moved_is_found_again_in_a_new_snapshot(setup):
  owner, client, _ = setup
  exchange(owner, ADDRESS, 'R8', ('live',))
  client._call.side_effect = [BluetoothUnavailable('Bluetooth service could not be reached'), (PACKET,)]
  with pytest.raises(BluetoothUnavailable):
    exchange(owner, ADDRESS, 'R8', ('live',))
  assert exchange(owner, ADDRESS, 'R8', ('live',))['connected']
  assert client._objects.call_count == 2


def test_a_restarted_bluez_or_old_snapshot_takes_a_new_snapshot(setup, monkeypatch):
  owner, client, objects = setup
  bus = bluez(client, objects)
  exchange(owner, ADDRESS, 'R8', ('live',))
  bus[0] = ':1.9'  # bluetoothd restarted: its paths may be reused by other objects
  assert exchange(owner, ADDRESS, 'R8', ('live',))['connected']
  assert client._objects.call_count == 2
  monkeypatch.setattr(transport, 'SNAPSHOT_S', 0.0)
  exchange(owner, ADDRESS, 'R8', ('live',))
  assert client._objects.call_count == 3


def test_a_detector_that_disconnects_between_reads_or_during_one_is_never_written(setup):
  owner, client, objects = setup
  exchange(owner, ADDRESS, 'R8', ('live',))
  def read(*args, **kwargs):
    objects[PATH][DEVICE]['Connected'] = False
    return (PACKET,)
  client._call.side_effect = read
  with pytest.raises(BluetoothRejected, match='connection changed'):
    exchange(owner, ADDRESS, 'R8', ('live',), mute={'observed_at': time.monotonic(), 'alerts': alert_key(parse_alerts(PACKET))})
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', ('live',))
  assert not any(c.args[2] == 'WriteValue' for c in client._call.call_args_list)
  assert owner.uniden.gatt is None


@pytest.mark.parametrize('change', ['unpaired', 'wrong_model', 'unresolved', 'missing_characteristic', 'discovering', 'pairing', 'expired'])
def test_invalid_device_never_writes(setup, change):
  owner, client, objects = setup
  session = ('live',)
  if change == 'unpaired':
    objects[PATH][DEVICE]['Paired'] = False
  if change == 'wrong_model':
    objects[PATH][DEVICE]['Name'] = 'Phone'
  if change == 'unresolved':
    objects[PATH][DEVICE]['ServicesResolved'] = False
  if change == 'missing_characteristic':
    del objects[PATH + '/service/alert']
  if change == 'discovering':
    objects[ADAPTER_PATH][ADAPTER]['Discovering'] = True
  if change == 'pairing':
    owner.pairing = NS(done=threading.Event())
  if change == 'expired':
    session = ('old',)
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', session, mute={'observed_at': time.monotonic(), 'alerts': alert_key(parse_alerts(PACKET))})
  assert not any(c.args[2] == 'WriteValue' for c in client._call.call_args_list)


def test_cross_process_pairing_lock_is_respected(setup):
  owner, client, _ = setup
  other = BluetoothOwner(lambda: True, admission_lock=owner.admission_lock)
  other._admission_enter()
  try:
    with pytest.raises(BluetoothRejected):
      exchange(owner, ADDRESS, 'R8', ('live',))
    client._call.assert_not_called()
  finally:
    other._admission_leave()


def lease():
  return NS(session=None, released=False, enabled=lambda: True, selected_receiver=lambda: '11:22:33:44:55:66',
            receiver='11:22:33:44:55:66', adapter_path=ADAPTER_PATH, bluez_sender=':1.5')


def test_aa_lease_permits_only_bonded_detector_io_without_radio_mutation(setup):
  owner, client, _ = setup
  owner.phone_lease = lease()
  owner._admission_enter = Mock(side_effect=AssertionError('must reuse lease'))
  assert exchange(owner, ADDRESS, 'R8', ('live',))['connected']
  assert all(c.args[2] == 'ReadValue' for c in client._call.call_args_list)
  client.operation.assert_not_called()


@pytest.mark.parametrize('change', ['pairing', 'released', 'receiver', 'adapter', 'revoked_during_read'])
def test_aa_lease_changes_reject(setup, change):
  owner, client, _ = setup
  owner.phone_lease = lease()
  if change == 'pairing':
    owner.phone_lease.session = ('live',)
  if change == 'released':
    owner.phone_lease.released = True
  if change == 'receiver':
    owner.phone_lease.receiver = ADDRESS
  if change == 'adapter':
    owner.phone_lease.bluez_sender = ':1.6'
  if change == 'revoked_during_read':
    def read(*args, **kwargs):
      owner.phone_lease.released = True
      return (PACKET,)
    client._call.side_effect = read
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', ('live',), mute={'observed_at': time.monotonic(), 'alerts': alert_key(parse_alerts(PACKET))})
  assert not any(c.args[2] == 'WriteValue' for c in client._call.call_args_list)


@pytest.mark.parametrize('age,key', [(4, None), (-1, None), (0, [] )])
def test_mute_expiry_and_changed_alert(setup, age, key):
  owner, client, _ = setup
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', ('live',), mute={'observed_at': time.monotonic() - age,
             'alerts': alert_key(parse_alerts(PACKET)) if key is None else key})
  assert not any(c.args[2] == 'WriteValue' for c in client._call.call_args_list)


def test_reconnect_bounded_and_never_replays_mute(setup):
  owner, client, objects = setup
  objects[PATH][DEVICE]['Connected'] = False
  for _ in range(2):
    with pytest.raises(BluetoothRejected):
      exchange(owner, ADDRESS, 'R8', ('live',))
  assert sum(c.args[2] == 'Connect' for c in client._call.call_args_list) == 1
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', ('live',), mute={})
  assert sum(c.args[2] == 'Connect' for c in client._call.call_args_list) == 1


def test_service_defaults_configure_authority_and_selected_device():
  params = Mock()
  params.get.return_value = None
  service = DetectorService(params, lambda: False)
  transport = Mock()
  assert service.request({'operation': 'status'}, transport)['config'] == normalize_config(DEFAULT_CONFIG)
  transport.assert_not_called()
  with pytest.raises(BluetoothRejected):
    service.request({'operation': 'configure', 'config': CONFIG}, transport)
  params.put.assert_not_called()
  params.get.return_value = CONFIG
  with pytest.raises(BluetoothRejected):
    service.request({'operation': 'mute', 'address': 'old', 'alerts': [], 'observed_at': 0}, transport)
  transport.side_effect = BluetoothRejected('Pairing busy')
  result = service.request({'operation': 'status'}, transport)
  assert result['config'] == normalize_config({**DEFAULT_CONFIG, **CONFIG}) and not result['connected'] and result['alerts'] == []


def test_status_reads_close_together_share_one_detector_read():
  now = [100.]
  params = Mock()
  params.get.return_value = CONFIG
  service = DetectorService(params, lambda: False, store=Mock(active=list, candidates=[], locks=[]), clock=lambda: now[0])
  transport = Mock(return_value={'connected': False, 'alerts': []})
  first = service.request({'operation': 'status'}, transport)
  now[0] += .05
  assert service.request({'operation': 'status'}, transport) == first and transport.call_count == 1
  with pytest.raises(BluetoothRejected):
    service.request({'operation': 'status'}, transport, valid=lambda: False)
  now[0] += .05
  service.request({'operation': 'status'}, transport)
  assert transport.call_count == 2, 'an older read is not reused'
  service.request({'operation': 'mute', 'address': ADDRESS, 'alerts': [], 'observed_at': now[0]}, transport)
  service.request({'operation': 'status'}, transport)
  assert transport.call_count == 4, 'a mute always reaches the detector and the next status reads again'
  params.get.return_value = {**CONFIG, 'auto_mute': True}
  service.request({'operation': 'status'}, transport)
  assert transport.call_count == 5, 'a changed setting reads again'
  transport.side_effect = OSError('gone')
  now[0] += 1
  service.request({'operation': 'status'}, transport)
  transport.side_effect = None
  service.request({'operation': 'status'}, transport)
  assert transport.call_count == 7, 'a failed read is not shared'


def test_feed_stale_and_hidden_and_failed_mute_not_replayed():
  now = [10.]
  state = {'config': CONFIG, 'connected': True, 'address': ADDRESS, 'observed_at': 10., 'alerts': parse_alerts(PACKET), 'can_mute': True}
  call = Mock(return_value=(200, state))
  feed = DetectorFeed(call, clock=lambda: now[0])
  feed.enabled, feed.requested_at = True, 10.
  feed.poll()
  feed.mute(feed.snapshot())
  call.return_value = (503, {'error': 'Lost connection'})
  feed.poll()
  assert call.call_args.args[2]['operation'] == 'mute' and feed.snapshot()['alerts'], 'one failed read does not blink the alerts'
  now[0] = 10.8
  feed.poll()
  assert call.call_args.args[2]['operation'] == 'status' and feed.snapshot()['alerts'] == [], 'a lasting failure clears them'
  now[0] = 10
  feed.state = state
  now[0] = 14
  assert not feed.snapshot()['connected']
  call.reset_mock()
  feed.poll()
  call.assert_not_called()


def test_daemon_requires_proof_but_mute_does_not_require_park():
  from unittest.mock import patch
  from openpilot.starpilot.system.starport import daemon
  host = Mock()
  host.uniden_exchange.return_value = {'connected': True}
  verifier = Mock()
  verifier.valid.return_value = True
  request = {'command': 'uniden', 'source': 'proof', 'address': ADDRESS, 'model': 'R8', 'mute': None}
  with patch('openpilot.common.params.Params') as params:
    params.return_value.get_bool.return_value = True
    assert daemon.handle(host, request, verifier, parked=lambda: False)['handled']
    host.bind_source_session.assert_not_called()
    verifier.valid.return_value = False
    with pytest.raises(RuntimeError):
      daemon.handle(host, request, verifier)
    assert host.uniden_exchange.call_count == 1


def test_expired_session_cannot_save_detector_configuration():
  params = Mock()
  service = DetectorService(params, lambda: True)
  with pytest.raises(BluetoothRejected):
    service.request({'operation': 'configure', 'config': CONFIG}, Mock(), valid=lambda: False)
  params.put.assert_not_called()


def test_older_detector_configuration_gains_defaults_and_drops_display_settings():
  from openpilot.starpilot.uniden.protocol import normalize_config
  old = {'enabled': True, 'address': ADDRESS, 'model': 'R8'}
  assert normalize_config(old) == normalize_config({**DEFAULT_CONFIG, **CONFIG})
  for value in (100, -1, True, 'false'):
    config = normalize_config({**CONFIG, 'transparency': value, 'hide_when_no_alert': value})
    assert 'transparency' not in config and 'hide_when_no_alert' not in config, 'display settings live in the layout'


RULE = {'enabled': True, 'label': 'Head unit', 'band': 'KA', 'frequency': 34.313, 'tolerance_mhz': 0}


def test_auto_mute_in_first_exchange_and_bounded_retry(setup):
  owner, client, _ = setup
  client._call.return_value = (b'1,00,KA,3,0,34.313,F,1',)
  result = exchange(owner, ADDRESS, 'R8', ('live',), auto_mute=True, frequency_rules=[RULE])
  assert result['alerts'][0]['filtered'] and not result['alerts'][0]['muted']
  assert result['command'] == 'sent_unconfirmed'
  assert [c.args[2] for c in client._call.call_args_list] == ['ReadValue', 'WriteValue']
  exchange(owner, ADDRESS, 'R8', ('live',), auto_mute=True, frequency_rules=[RULE])
  assert sum(c.args[2] == 'WriteValue' for c in client._call.call_args_list) == 1
  owner.uniden.auto_mute = (owner.uniden.auto_mute[0], time.monotonic() - 1)
  exchange(owner, ADDRESS, 'R8', ('live',), auto_mute=True, frequency_rules=[RULE])
  assert sum(c.args[2] == 'WriteValue' for c in client._call.call_args_list) == 2


@pytest.mark.parametrize('packet', [b'0', b'1,00,KA,3,0,34.314,F,1', b'1,00,KA,3,0,34.313,F,2',
  b'1,00,KA,3,0,34.313,F,1&1,00,KA,3,0,34.7,R,1',
  b'1,00,KA,3,0,34.313,F,1&1,00,LASER,8,0,5,F,1'])
def test_auto_mute_preserves_unmatched_or_already_muted_signals(setup, packet):
  owner, client, _ = setup
  client._call.return_value = (packet,)
  exchange(owner, ADDRESS, 'R8', ('live',), auto_mute=True, frequency_rules=[RULE])
  assert not any(c.args[2] == 'WriteValue' for c in client._call.call_args_list)


def test_matching_does_not_require_auto_mute_and_absent_write_supported(setup):
  owner, client, objects = setup
  client._call.return_value = (b'1,00,KA,3,0,34.313,F,1',)
  result = exchange(owner, ADDRESS, 'R8', ('live',), frequency_rules=[RULE])
  assert result['alerts'][0]['filtered'] and not result['command']
  # A detector whose services change has BlueZ resolve them again, which a read sees before it finds the new ones.
  del objects[PATH + '/service/write']
  objects[PATH][DEVICE]['ServicesResolved'] = False
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', ('live',), auto_mute=True, frequency_rules=[RULE])
  objects[PATH][DEVICE]['ServicesResolved'] = True
  result = exchange(owner, ADDRESS, 'R8', ('live',), auto_mute=True, frequency_rules=[RULE])
  assert not result['can_mute'] and not result['command']
  assert not any(c.args[2] == 'WriteValue' for c in client._call.call_args_list)


def test_rule_tolerance_band_and_enabled():
  from openpilot.starpilot.uniden.protocol import matches_rule
  rule = {**RULE, 'tolerance_mhz': 2}
  assert matches_rule({'band': 'KA', 'frequency': 34.315}, [rule])
  assert not matches_rule({'band': 'KA', 'frequency': 34.316}, [rule])
  assert not matches_rule({'band': 'K', 'frequency': 34.313}, [rule])
  assert not matches_rule({'band': 'KA', 'frequency': 34.313}, [{**rule, 'enabled': False}])


@pytest.mark.parametrize('change', [{'frequency': float('nan')}, {'frequency': True}, {'frequency': 24.15},
  {'tolerance_mhz': -1}, {'tolerance_mhz': 11}, {'tolerance_mhz': float('inf')}, {'band': 'LASER'},
  {'band': []}, {'enabled': 1}, {'label': 'x' * 61}])
def test_invalid_frequency_rule_rejected(change):
  from openpilot.starpilot.uniden.protocol import normalize_config
  with pytest.raises(ValueError):
    normalize_config({**CONFIG, 'frequency_rules': [{**RULE, **change}]})


def test_legacy_config_gains_independent_rule_lists():
  from openpilot.starpilot.uniden.protocol import normalize_config
  legacy = {key: value for key, value in CONFIG.items() if key not in ('auto_mute', 'hide_filtered', 'frequency_rules')}
  first, second = normalize_config(legacy), normalize_config(legacy)
  first['frequency_rules'].append(RULE)
  assert second['frequency_rules'] == [] and not second['auto_mute']


def test_failed_connect_and_retry_delay_have_same_status(setup):
  owner, client, objects = setup
  objects[PATH][DEVICE]['Connected'] = False
  client._call.side_effect = BluetoothRejected('org.bluez.Error.Failed')
  params = Mock()
  params.get.return_value = CONFIG
  service = DetectorService(params, lambda: True)
  results = [service.request({'operation': 'status'}, lambda config, mute, situation=None: exchange(owner, ADDRESS, 'R8', ('live',))) for _ in range(2)]
  assert all(result['connection_state'] == 'reconnecting' for result in results)
  assert results[0]['error'] == results[1]['error'] == 'Reconnecting to detector'
  assert not any(result['connected'] or result['alerts'] for result in results)
  assert sum(call.args[2] == 'Connect' for call in client._call.call_args_list) == 1


@pytest.mark.parametrize('error,expected', [
  (BluetoothRejected('org.bluez.Error.Failed'), 'reconnecting'),
  (BluetoothRejected('org.bluez.Error.NotAuthorized'), 'detector_pairing_required'),
  (BluetoothRejected('off', code='radio_off'), 'radio_off'),
  (BluetoothRejected('pairing', code='busy'), 'busy'),
  (ValueError('Unsupported alert packet'), 'unavailable'),
])
def test_connection_errors_are_friendly_and_keep_alerts_unavailable(error, expected):
  params = Mock()
  params.get.return_value = CONFIG
  result = DetectorService(params, lambda: True).request({'operation': 'status'}, Mock(side_effect=error))
  assert result['connection_state'] == expected
  assert 'org.bluez' not in result['error']
  assert not result['connected'] and result['alerts'] == []


def bands(result):
  return [(a['band'], a['frequency']) for a in result['alerts']]


def test_notifications_replace_the_ten_hertz_read_and_a_read_still_runs_each_second(setup, monkeypatch):
  owner, client, _ = setup
  pushed = []
  client.subscribe.return_value = 'subscription'
  client.pushed.side_effect = lambda subscription: [pushed.pop(0)] if pushed else []
  clock = [100.0]
  monkeypatch.setattr(transport.time, 'monotonic', lambda: clock[0])
  first = exchange(owner, ADDRESS, 'R8', ('live',), notify=True)  # subscribes, and reads: nothing sent yet
  assert first['connected'] and client.subscribe.call_args.args == (PATH + '/service/alert',)
  pushed.append(b'1,00,LASER,8,0,5,F,1')
  clock[0] += 0.1
  second = exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  assert second['alerts'][0]['band'] == 'LASER'  # the detector's own update, no read
  clock[0] += 0.1
  assert exchange(owner, ADDRESS, 'R8', ('live',), notify=True)['alerts'][0]['band'] == 'LASER'  # kept until the next one
  assert [c.args[2] for c in client._call.call_args_list] == ['ReadValue']
  clock[0] += transport.RESYNC_S
  assert bands(exchange(owner, ADDRESS, 'R8', ('live',), notify=True)) == bands({'alerts': parse_alerts(PACKET)})  # the check read
  assert [c.args[2] for c in client._call.call_args_list] == ['ReadValue'] * 2
  assert client.subscribe.call_count == 1


def test_reads_continue_every_exchange_until_the_detector_sends_a_value(setup, monkeypatch):
  owner, client, _ = setup
  client.subscribe.return_value = 'subscription'
  client.pushed.return_value = []
  clock = [100.0]
  monkeypatch.setattr(transport.time, 'monotonic', lambda: clock[0])
  for _ in range(4):
    exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
    clock[0] += 0.1
  assert sum(c.args[2] == 'ReadValue' for c in client._call.call_args_list) == 4


def test_a_mute_write_makes_the_next_exchange_read_and_a_changed_read_counts_as_missed(setup, monkeypatch):
  owner, client, _ = setup
  pushed = [[PACKET], [], []]
  client.subscribe.return_value = 'subscription'
  client.pushed.side_effect = lambda subscription: pushed.pop(0) if pushed else []
  clock = [100.0]
  monkeypatch.setattr(transport.time, 'monotonic', lambda: clock[0])
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  clock[0] += 0.1
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True, mute={'observed_at': clock[0], 'alerts': alert_key(parse_alerts(PACKET))})
  writes = [c.args[2] for c in client._call.call_args_list]
  assert 'WriteValue' in writes and owner.uniden.latest is None
  clock[0] += 0.1
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  assert [c.args[2] for c in client._call.call_args_list].count('ReadValue') == writes.count('ReadValue') + 1
  owner.uniden.latest = b'0'
  clock[0] += transport.RESYNC_S
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  assert owner.uniden.counts['missed'] == 1


def test_a_notification_that_does_not_parse_or_a_failed_subscription_falls_back_to_reading(setup):
  owner, client, _ = setup
  client.subscribe.return_value = 'subscription'
  client.pushed.side_effect = [[], [b'1,00,K']]  # a value split across packets
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  assert bands(exchange(owner, ADDRESS, 'R8', ('live',), notify=True)) == bands({'alerts': parse_alerts(PACKET)})
  assert owner.uniden.counts['unparsed'] == 1
  client.subscribe.side_effect = BluetoothRejected('org.bluez.Error.NotSupported')
  owner.uniden.subscription = None
  for _ in range(3):
    assert exchange(owner, ADDRESS, 'R8', ('live',), notify=True)['connected']
  assert sum(c.args[2] == 'ReadValue' for c in client._call.call_args_list) == 5
  assert client.subscribe.call_count == 2  # a refusal is retried after SUBSCRIBE_RETRY_S, not on every read


def test_turning_notifications_off_or_a_disconnect_ends_the_subscription(setup):
  owner, client, objects = setup
  client.subscribe.return_value = 'subscription'
  client.pushed.return_value = []
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  exchange(owner, ADDRESS, 'R8', ('live',))
  client.unsubscribe.assert_called_once_with('subscription')
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  objects[PATH][DEVICE]['Connected'] = False
  with pytest.raises(BluetoothRejected):
    exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  assert client.unsubscribe.call_count == 2 and owner.uniden.subscription is None
  objects[PATH][DEVICE]['Connected'] = True
  exchange(owner, ADDRESS, 'R8', ('live',), notify=True)
  assert client.subscribe.call_count == 3  # BlueZ ends notifications on a disconnect: subscribe again


def test_notify_setting_is_a_boolean_off_by_default():
  from openpilot.starpilot.uniden.protocol import DEFAULT_CONFIG, normalize_config
  assert DEFAULT_CONFIG['notify'] is False and normalize_config({**CONFIG, 'notify': True})['notify'] is True
  with pytest.raises(ValueError):
    normalize_config({**CONFIG, 'notify': 1})
