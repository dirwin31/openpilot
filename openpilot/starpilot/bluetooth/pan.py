"""Bluetooth Personal Area Network (PANU) owner backed by NetworkManager.

NetworkManager owns the bnep interface, DHCP, DNS, and routes. This module
never acquires ``bluetooth-owner.lock``, never calls ``Device1.Disconnect``,
and never powers on the Bluetooth radio.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Any

from jeepney import DBusAddress, new_method_call
from jeepney.io.threading import DBusRouter, open_dbus_connection
from jeepney.low_level import MessageType
from jeepney.wrappers import Properties

from openpilot.starpilot.bluetooth.owner import (
  ADAPTER, BLUEZ, DEVICE, BluetoothRejected, BluetoothUnavailable, normalized_address,
)
from openpilot.starpilot.bluetooth.radio_preference import RadioPreference

NAP_UUID = '00001116-0000-1000-8000-00805f9b34fb'
IAP2_UUID = '00000000-deca-fade-deca-deafdecacafe'
NETWORK1_IFACE = 'org.bluez.Network1'

NM = 'org.freedesktop.NetworkManager'
NM_PATH = '/org/freedesktop/NetworkManager'
NM_IFACE = 'org.freedesktop.NetworkManager'
NM_SETTINGS_PATH = '/org/freedesktop/NetworkManager/Settings'
NM_SETTINGS_IFACE = 'org.freedesktop.NetworkManager.Settings'
NM_CONNECTION_IFACE = 'org.freedesktop.NetworkManager.Settings.Connection'
NM_ACTIVE_IFACE = 'org.freedesktop.NetworkManager.Connection.Active'
NM_DEVICE_IFACE = 'org.freedesktop.NetworkManager.Device'
NM_DEVICE_BT_IFACE = 'org.freedesktop.NetworkManager.Device.Bluetooth'
NM_IP4_CONFIG_IFACE = 'org.freedesktop.NetworkManager.IP4Config'
OBJECT_MANAGER = 'org.freedesktop.DBus.ObjectManager'
DBUS_PATH = '/org/freedesktop/DBus'
DBUS_IFACE = 'org.freedesktop.DBus'

NM_DEVICE_TYPE_BT = 5
NM_BT_CAPABILITY_NAP = 0x2
NM_METERED_YES = 1

NM_ACTIVE_STATE_ACTIVATING = 1
NM_ACTIVE_STATE_ACTIVATED = 2

NM_DEVICE_STATE_IP_CONFIG = 70
NM_DEVICE_STATE_IP_CHECK = 80
NM_DEVICE_STATE_ACTIVATED = 100
NM_DEVICE_STATE_FAILED = 120

PROFILE_ID = 'starpilot-bt-pan'
PAN_ROUTE_METRIC = 2500
PAN_DNS_PRIORITY = 200
PAN_POLICY_TABLE = '18083'
PAN_RULE_MAIN_PRIO = 17990
PAN_RULE_TABLE_PRIO = 17991

STATUS_PATH = Path('/dev/shm/starpilot-bt-pan.json')
OWNED_PATH = Path('/dev/shm/starpilot-bt-pan.policy')
# The kernel lists BNEP sockets here only when it was built with Bluetooth networking (CONFIG_BT_BNEP).
BNEP_PROC = Path('/proc/net/bnep')
DEFAULT_CONFIG = {'version': 1, 'enabled': False, 'address': '', 'profileUuid': ''}

# Every attempt links to the iPhone, which flashes its hotspot indicator, so a hotspot that keeps refusing is tried less and less.
BACKOFF_SECONDS = (5.0, 10.0, 20.0, 40.0, 60.0, 120.0, 300.0)
RECONCILE_INTERVAL_S = 2.0
ACTIVATION_TIMEOUT_S = 30.0
HEALTH_PROBE_INTERVAL_S = 15.0
HEALTH_FAIL_THRESHOLD = 2
LEASE_SECONDS = 35.0
IGNORED_PRIMARY_PREFIXES = ('lo', 'spuplink', 'galaxy', 'aa', 'bnep')
UPLINK_PREFIXES = (('wlan', 'wifi'), ('ppp', 'cellular'), ('wwan', 'cellular'), ('rmnet', 'cellular'))
UPLINK_NAMES = {'wifi': 'Wi-Fi', 'cellular': 'Cellular'}
DEFAULT_UPLINK_ORDER = ('wifi', 'cellular', 'bluetooth')
# After this many refusals in a row the iPhone is left alone until Retry, its Bluetooth reconnecting, or a radio toggle.
MAX_FAILED_ATTEMPTS = len(BACKOFF_SECONDS) + 1
# Left alone, the iPhone still gets one quiet try an hour, so a phone fixed overnight needs no Retry.
GIVEN_UP_RETRY_S = 3600.0
GIVEN_UP_DETAIL = ('Personal Hotspot kept refusing. Turn on Allow Others to Join on your iPhone; '
                   + 'the comma asks again within the hour, on the next drive or when the iPhone reconnects.')
# A higher-ranked connection whose route stays up must fail this many checks in a row before the iPhone is dialed.
OUTRANKED_DOWN_CHECKS = 2

_STATUS_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}
_OWNER_LOCK = threading.Lock()
_ACTIVE_OWNER: BluetoothPanOwner | None = None


def bnep_supported(path: Path = BNEP_PROC) -> bool:
  """Whether this kernel can carry a phone's hotspot over Bluetooth; BlueZ drops PAN without it."""
  return path.exists()


def redact_address(address: str) -> str:
  if not address:
    return 'peer-none'
  digest = hashlib.sha256(address.strip().upper().encode('utf-8')).hexdigest()[:8]
  return f'peer-{digest}'


def is_pan_interface(interface: str | None) -> bool:
  return bool(interface and interface.startswith('bnep'))


def _atomic_json(path: Path, value: dict[str, Any], mode: int = 0o600) -> None:
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
  try:
    os.fchmod(fd, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
      json.dump(value, handle)
      handle.flush()
      os.fsync(handle.fileno())
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)


def _bounded_json(path: Path, limit: int = 16384) -> dict[str, Any]:
  from openpilot.starpilot.system.starport.compat_report import read_log
  data = json.loads(read_log(path, limit))
  if type(data) is not dict:
    raise ValueError('JSON state must be an object')
  return data


def _read_cached_status(path: Path = STATUS_PATH) -> dict[str, Any] | None:
  try:
    st = os.lstat(path)
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    cached = _STATUS_CACHE.get(str(path))
    if cached is None or cached[0] != key:
      cached = (key, _bounded_json(path))
      _STATUS_CACHE[str(path)] = cached
    return cached[1]
  except (OSError, ValueError, TypeError, AttributeError):
    return None


def _fresh(state: dict[str, Any] | None, now: float) -> bool:
  if state is None:
    return False
  updated = state.get('updated')
  return isinstance(updated, (int, float)) and not isinstance(updated, bool) and 0 <= now - float(updated) < LEASE_SECONDS


def pan_uplink_active(path: Path = STATUS_PATH, clock: Callable[[], float] = time.monotonic) -> bool:
  """True while Bluetooth PAN is carrying default internet traffic and verified healthy."""
  state = _read_cached_status(path)
  return bool(state and _fresh(state, clock()) and state.get('carryingDefault') is True and state.get('internetOk') is True)


def pan_interface_unhealthy(interface: str, path: Path | None = None, clock: Callable[[], float] = time.monotonic) -> bool:
  """True when the given bnep interface has a fresh status reporting internet failure."""
  if not is_pan_interface(interface):
    return False
  state = _read_cached_status(STATUS_PATH if path is None else path)
  return bool(state and _fresh(state, clock()) and state.get('interface') == interface and state.get('internetOk') is False)


def uplink_kind(interface: str) -> str | None:
  """'wifi' or 'cellular' for a default route's interface; None for anything else, such as Ethernet, which always outranks the hotspot."""
  return next((kind for prefix, kind in UPLINK_PREFIXES if interface.startswith(prefix)), None)


def read_uplink_order() -> list[str]:
  """The Networks page ranking of Wi-Fi, cellular and the Bluetooth hotspot, best first."""
  try:
    from openpilot.starpilot.galaxy.network_prefs import read_prefs
    return list(read_prefs()['order'])
  except Exception:
    return list(DEFAULT_UPLINK_ORDER)


def config_path(root: Path | None = None) -> Path:
  from openpilot.starpilot.storage import starpilot_storage_root  # the updater imports this module without the hardware layer
  base = starpilot_storage_root() if root is None else Path(root)
  return base / 'bluetooth-pan.json'


def validate_config(data: Any) -> dict[str, Any]:
  if type(data) is not dict or set(data) != set(DEFAULT_CONFIG):
    raise ValueError('Invalid Bluetooth PAN config')
  if data.get('version') != 1 or type(data.get('enabled')) is not bool:
    raise ValueError('Invalid Bluetooth PAN config')
  address = data.get('address', '')
  profile_uuid = data.get('profileUuid', '')
  if not isinstance(address, str) or not isinstance(profile_uuid, str):
    raise ValueError('Invalid Bluetooth PAN config')
  if data['enabled']:
    address = normalized_address(address)
    profile_uuid = str(uuid.UUID(profile_uuid))
  else:
    if address:
      address = normalized_address(address)
    if profile_uuid:
      profile_uuid = str(uuid.UUID(profile_uuid))
  return {'version': 1, 'enabled': data['enabled'], 'address': address, 'profileUuid': profile_uuid}


def read_config(root: Path | None = None) -> dict[str, Any]:
  try:
    return validate_config(_bounded_json(config_path(root)))
  except (OSError, ValueError):
    return dict(DEFAULT_CONFIG)


def _unwrap(value: Any) -> Any:
  if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
    return _unwrap(value[1])
  if isinstance(value, dict):
    return {key: _unwrap(item) for key, item in value.items()}
  if isinstance(value, list):
    return [_unwrap(item) for item in value]
  return value


def _close_router(router: DBusRouter | None) -> None:
  if router is None:
    return
  conn = getattr(router, 'conn', None)
  try:
    router.close()
  finally:
    try:
      if conn is not None:
        conn.close()
    finally:
      for name in ('_stop_r', '_stop_w') if conn is not None else ():
        fd = getattr(conn, name, -1)
        setattr(conn, name, -1)
        try:
          if fd >= 0 and stat.S_ISFIFO(os.fstat(fd).st_mode):
            os.close(fd)
        except OSError:
          pass


def pan_profile_settings(profile_uuid: str, address: str) -> dict[str, dict[str, tuple[str, Any]]]:
  """Return the NetworkManager D-Bus settings dictionary for a PANU profile."""
  addr_bytes = bytes.fromhex(normalized_address(address).replace(':', ''))
  return {
    'connection': {
      'id': ('s', PROFILE_ID),
      'uuid': ('s', str(uuid.UUID(profile_uuid))),
      'type': ('s', 'bluetooth'),
      'autoconnect': ('b', False),
      'metered': ('i', NM_METERED_YES),
    },
    'bluetooth': {
      'bdaddr': ('ay', addr_bytes),
      'type': ('s', 'panu'),
    },
    'ipv4': {
      'method': ('s', 'auto'),
      'route-metric': ('x', PAN_ROUTE_METRIC),
      'dns-priority': ('i', PAN_DNS_PRIORITY),
    },
    'ipv6': {
      'method': ('s', 'auto'),
      'route-metric': ('x', PAN_ROUTE_METRIC),
      'dns-priority': ('i', PAN_DNS_PRIORITY),
    },
  }


class PanBus:
  """Minimal NetworkManager + read-only BlueZ D-Bus client for PAN."""

  def __init__(self) -> None:
    self.router: DBusRouter | None = None
    self._lock = threading.Lock()

  def _router(self) -> DBusRouter:
    if self.router is None:
      self.router = DBusRouter(open_dbus_connection(bus='SYSTEM'))
    return self.router

  def close(self) -> None:
    with self._lock:
      router, self.router = self.router, None
      if router is not None:
        try:
          _close_router(router)
        except OSError:
          pass

  def _call(self, bus_name: str, path: str, interface: str, member: str,
            signature: str | None = None, body: tuple = (), timeout: float = 10.0) -> Any:
    address = DBusAddress(path, bus_name=bus_name, interface=interface)
    message = new_method_call(address, member, signature, body) if signature else new_method_call(address, member)
    with self._lock:
      try:
        reply = self._router().send_and_get_reply(message, timeout=timeout)
      except (OSError, RuntimeError, TimeoutError) as exc:
        self._reset_locked()
        raise BluetoothUnavailable('System D-Bus is unavailable') from exc
    if reply.header.message_type == MessageType.error:
      error_name = str(reply.header.fields.get('error_name', reply.header.fields.get(3, 'D-Bus error')))
      detail = str(reply.body[0]) if reply.body else error_name
      if error_name.startswith('org.freedesktop.DBus.Error.'):
        raise BluetoothUnavailable(detail)
      raise RuntimeError(f'{error_name}: {detail}')
    return reply.body

  def _reset_locked(self) -> None:
    router, self.router = self.router, None
    if router is not None:
      try:
        _close_router(router)
      except OSError:
        pass

  def _get(self, bus_name: str, path: str, interface: str, prop: str, timeout: float = 5.0) -> Any:
    address = DBusAddress(path, bus_name=bus_name, interface=interface)
    with self._lock:
      try:
        reply = self._router().send_and_get_reply(Properties(address).get(prop), timeout=timeout)
      except (OSError, RuntimeError, TimeoutError) as exc:
        self._reset_locked()
        raise BluetoothUnavailable('System D-Bus is unavailable') from exc
    if reply.header.message_type == MessageType.error:
      error_name = str(reply.header.fields.get(3, 'D-Bus property error'))
      raise RuntimeError(error_name)
    return _unwrap(reply.body[0])

  def _name_owner(self, bus_name: str) -> str:
    try:
      body = self._call('org.freedesktop.DBus', DBUS_PATH, DBUS_IFACE, 'GetNameOwner', 's', (bus_name,), timeout=3.0)
      return str(body[0]) if body else ''
    except (BluetoothUnavailable, RuntimeError):
      return ''

  def bluez_owner(self) -> str:
    return self._name_owner(BLUEZ)

  def nm_owner(self) -> str:
    return self._name_owner(NM)

  def bluez_state(self) -> dict[str, Any]:
    objects = _unwrap(self._call(BLUEZ, '/', OBJECT_MANAGER, 'GetManagedObjects', timeout=5.0)[0])
    adapter_path = ''
    adapter_props: dict[str, Any] = {}
    for path, interfaces in objects.items():
      if ADAPTER in interfaces:
        adapter_path = path
        adapter_props = interfaces[ADAPTER]
        break
    devices: dict[str, dict[str, Any]] = {}
    for path, interfaces in objects.items():
      if DEVICE not in interfaces:
        continue
      props = interfaces[DEVICE]
      try:
        addr = normalized_address(str(props.get('Address', '')))
      except ValueError:
        continue
      net = interfaces.get(NETWORK1_IFACE, {})
      uuids = tuple(str(u).lower() for u in props.get('UUIDs', ()))
      name = str(props.get('Alias') or props.get('Name') or addr).strip()[:80]
      devices[addr] = {
        'path': path,
        'address': addr,
        'name': name or addr,
        'paired': props.get('Paired') is True,
        'connected': props.get('Connected') is True,
        'blocked': props.get('Blocked') is True,
        'uuids': uuids,
        'has_nap': NAP_UUID in uuids,
        'network_connected': net.get('Connected') is True,
        'network_interface': str(net.get('Interface') or ''),
      }
    return {
      'adapter_path': adapter_path,
      'adapter_address': str(adapter_props.get('Address', '')).upper(),
      'powered': adapter_props.get('Powered') is True,
      'devices': devices,
    }

  def nm_connections(self) -> list[tuple[str, dict[str, Any]]]:
    paths = self._call(NM, NM_SETTINGS_PATH, NM_SETTINGS_IFACE, 'ListConnections', timeout=5.0)[0]
    connections: list[tuple[str, dict[str, Any]]] = []
    for path in paths:
      try:
        settings = _unwrap(self._call(NM, path, NM_CONNECTION_IFACE, 'GetSettings', timeout=5.0)[0])
        connections.append((path, settings))
      except (RuntimeError, BluetoothUnavailable):
        continue
    return connections

  def ensure_profile(self, profile_uuid: str, address: str) -> str:
    settings = pan_profile_settings(profile_uuid, address)
    existing_path = ''
    for path, data in self.nm_connections():
      conn = data.get('connection', {})
      conn_uuid = str(conn.get('uuid') or '')
      if conn_uuid == profile_uuid:
        existing_path = path
        break
    if existing_path:
      self._call(NM, existing_path, NM_CONNECTION_IFACE, 'Update', 'a{sa{sv}}', (settings,), timeout=5.0)
      try:
        self._call(NM, existing_path, NM_CONNECTION_IFACE, 'Save', timeout=5.0)
      except (RuntimeError, BluetoothUnavailable):
        pass
      return existing_path
    added = self._call(NM, NM_SETTINGS_PATH, NM_SETTINGS_IFACE, 'AddConnection', 'a{sa{sv}}', (settings,), timeout=5.0)[0]
    return str(added)

  def delete_profile(self, profile_uuid: str) -> None:
    if not profile_uuid:
      return
    for path, data in self.nm_connections():
      conn = data.get('connection', {})
      if conn.get('uuid') == profile_uuid:
        self._call(NM, path, NM_CONNECTION_IFACE, 'Delete', timeout=5.0)
        return

  def nm_bt_device(self, address: str) -> dict[str, Any] | None:
    target = normalized_address(address)
    for path in self._call(NM, NM_PATH, NM_IFACE, 'GetDevices', timeout=5.0)[0]:
      try:
        if self._get(NM, path, NM_DEVICE_IFACE, 'DeviceType') != NM_DEVICE_TYPE_BT:
          continue
        hw = str(self._get(NM, path, NM_DEVICE_IFACE, 'HwAddress') or '').upper()
        if hw != target:
          continue
        caps = 0
        try:
          caps = int(self._get(NM, path, NM_DEVICE_BT_IFACE, 'BtCapabilities'))
        except (RuntimeError, ValueError, TypeError):
          pass
        return {
          'path': path,
          'address': hw,
          'capabilities': caps,
          'has_nap': bool(caps & NM_BT_CAPABILITY_NAP),
          'state': int(self._get(NM, path, NM_DEVICE_IFACE, 'State')),
          'ip_interface': str(self._get(NM, path, NM_DEVICE_IFACE, 'IpInterface') or ''),
        }
      except (RuntimeError, BluetoothUnavailable):
        continue
    return None

  def nm_active_connection(self, profile_uuid: str) -> dict[str, Any] | None:
    if not profile_uuid:
      return None
    active_paths = self._call(NM, NM_PATH, 'org.freedesktop.DBus.Properties', 'Get', 'ss',
                              (NM_IFACE, 'ActiveConnections'), timeout=5.0)[0]
    for path in _unwrap(active_paths):
      try:
        if str(self._get(NM, path, NM_ACTIVE_IFACE, 'Uuid') or '') != profile_uuid:
          continue
        state = int(self._get(NM, path, NM_ACTIVE_IFACE, 'State'))
        devices = self._get(NM, path, NM_ACTIVE_IFACE, 'Devices') or []
        default = bool(self._get(NM, path, NM_ACTIVE_IFACE, 'Default'))
        default6 = bool(self._get(NM, path, NM_ACTIVE_IFACE, 'Default6'))
        ip_interface = ''
        device_state = 0
        device_reason = 0
        device_address = ''
        gateway = ''
        nameservers: list[str] = []
        if devices:
          dev_path = str(devices[0])
          ip_interface = str(self._get(NM, dev_path, NM_DEVICE_IFACE, 'IpInterface') or '')
          device_state = int(self._get(NM, dev_path, NM_DEVICE_IFACE, 'State'))
          try:
            device_address = str(self._get(NM, dev_path, NM_DEVICE_IFACE, 'HwAddress') or '').upper()
          except (RuntimeError, ValueError, TypeError):
            pass
          try:
            reason_val = self._get(NM, dev_path, NM_DEVICE_IFACE, 'StateReason')
            if isinstance(reason_val, (list, tuple)) and len(reason_val) >= 2:
              device_reason = int(reason_val[1])
          except (RuntimeError, ValueError, TypeError):
            pass
          try:
            ip4_path = str(self._get(NM, dev_path, NM_DEVICE_IFACE, 'Ip4Config') or '')
            if ip4_path and ip4_path != '/':
              gateway = str(self._get(NM, ip4_path, NM_IP4_CONFIG_IFACE, 'Gateway') or '')
              ns_data = self._get(NM, ip4_path, NM_IP4_CONFIG_IFACE, 'NameserverData') or []
              for entry in ns_data:
                if isinstance(entry, dict) and entry.get('address'):
                  nameservers.append(str(entry['address']))
          except (RuntimeError, ValueError, TypeError):
            pass
        return {
          'path': str(path),
          'state': state,
          'ip_interface': ip_interface,
          'address': device_address,
          'device_state': device_state,
          'device_reason': device_reason,
          'gateway': gateway,
          'nameservers': nameservers,
          'default': default,
          'default6': default6,
        }
      except (RuntimeError, BluetoothUnavailable):
        continue
    return None

  def activate_profile(self, connection_path: str, device_path: str) -> str:
    active = self._call(NM, NM_PATH, NM_IFACE, 'ActivateConnection', 'ooo',
                        (connection_path, device_path, '/'), timeout=15.0)[0]
    return str(active)

  def deactivate_connection(self, active_path: str) -> None:
    if active_path:
      self._call(NM, NM_PATH, NM_IFACE, 'DeactivateConnection', 'o', (active_path,), timeout=10.0)


def read_default_routes(run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
  try:
    proc = run(['ip', '-j', '-4', 'route', 'show', 'table', 'main'], capture_output=True, text=True, timeout=3)
    if proc.returncode != 0:
      return []
    rows = json.loads(proc.stdout or '[]')
    return [row for row in rows if row.get('dst', 'default') == 'default' and row.get('dev')]
  except (OSError, ValueError, subprocess.SubprocessError):
    return []


def effective_interface() -> str:
  try:
    result = subprocess.run(['ip', '-j', '-4', 'route', 'get', '1.1.1.1'], capture_output=True,
                            text=True, check=True, timeout=3)
    routes = json.loads(result.stdout)
    return routes[0]['dev'] if routes else ''
  except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
    return ''


def probe_tcp(interface: str, timeout: float = 1.0) -> bool:
  if not interface:
    return False
  so_bindtodevice = getattr(socket, 'SO_BINDTODEVICE', 25)
  for address in ('1.1.1.1', '8.8.8.8'):
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.SOL_SOCKET, so_bindtodevice, interface.encode('ascii') + b'\x00')
        sock.connect((address, 443))
      return True
    except OSError:
      continue
  return False


def _build_dns_query(domain: str = 'example.com') -> tuple[int, bytes]:
  txid = int.from_bytes(os.urandom(2), 'big')
  header = struct.pack('!HHHHHH', txid, 0x0100, 1, 0, 0, 0)
  qname = b''.join(bytes([len(part)]) + part.encode('ascii') for part in domain.split('.')) + b'\x00'
  return txid, header + qname + struct.pack('!HH', 1, 1)


def probe_dns(interface: str, nameservers: list[str], timeout: float = 1.0) -> bool:
  if not interface:
    return False
  targets: list[str] = []
  for ns in nameservers:
    try:
      addr = ipaddress.ip_address(ns)
      if addr.version == 4:
        targets.append(str(addr))
    except ValueError:
      continue
  if not targets:
    targets = ['1.1.1.1', '8.8.8.8']
  so_bindtodevice = getattr(socket, 'SO_BINDTODEVICE', 25)
  txid, query = _build_dns_query()
  for target in targets[:3]:
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.SOL_SOCKET, so_bindtodevice, interface.encode('ascii') + b'\x00')
        sock.sendto(query, (target, 53))
        response, _ = sock.recvfrom(512)
      if len(response) >= 12:
        resp_txid, flags = struct.unpack('!HH', response[:4])
        rcode = flags & 0x0F
        if resp_txid == txid and (flags & 0x8000) and rcode in (0, 3):
          return True
    except OSError:
      continue
  return False


class PanRoutePolicy:
  """Runtime-only fallback policy routing when a dead primary default route blocks PAN."""

  def __init__(self, run: Callable[..., Any] = subprocess.run, owned_path: Path = OWNED_PATH) -> None:
    self.run = run
    self.owned_path = owned_path
    self.active_interface = ''
    self.active_gateway = ''
    self.active_families: tuple[bool, bool, str] | None = None

  def _cmd(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    command = args if os.geteuid() == 0 else ['sudo', '-n', *args]
    return self.run(command, capture_output=True, text=True, timeout=5, check=check)

  def _rule_cleanup(self) -> None:
    for ip in (['ip'], ['ip', '-6']):
      self._cmd([*ip, 'rule', 'del', 'priority', str(PAN_RULE_TABLE_PRIO), 'table', PAN_POLICY_TABLE], check=False)
      self._cmd([*ip, 'rule', 'del', 'priority', str(PAN_RULE_MAIN_PRIO), 'lookup', 'main', 'suppress_prefixlength', '0'], check=False)
      self._cmd([*ip, 'route', 'flush', 'table', PAN_POLICY_TABLE], check=False)

  def clear_stale(self) -> None:
    if not self.owned_path.exists() and not self.active_interface:
      return
    iface = self.active_interface
    if not iface:
      try:
        iface = _bounded_json(self.owned_path).get('interface', '')
      except (OSError, ValueError):
        iface = ''
    self._rule_cleanup()
    if iface:
      self._cmd(['resolvectl', 'revert', iface], check=False)
      self._cmd(['resolvectl', 'flush-caches'], check=False)
    self.active_interface = ''
    self.active_gateway = ''
    self.owned_path.unlink(missing_ok=True)

  def apply(self, interface: str, gateway: str, *, override_ipv4: bool = True) -> None:
    if not is_pan_interface(interface):
      raise ValueError('Invalid PAN interface')
    rows = json.loads(self._cmd(['ip', '-6', '-j', 'route', 'show', 'table', 'main', 'default', 'dev', interface]).stdout)
    ipv6_route = min(rows, key=lambda row: row.get('metric', 0)) if rows else None
    gateway6 = str(ipaddress.IPv6Address(ipv6_route['gateway'])) if ipv6_route and ipv6_route.get('gateway') else ''
    if not override_ipv4 and ipv6_route is None:
      self.clear_stale()
      return
    families = (override_ipv4, ipv6_route is not None, gateway6)
    if self.active_interface == interface and self.active_gateway == gateway and self.active_families == families:
      return
    self.clear_stale()
    route_args = ['ip', 'route', 'replace', 'default']
    if gateway:
      route_args += ['via', gateway]
    route_args += ['dev', interface, 'metric', str(PAN_ROUTE_METRIC), 'table', PAN_POLICY_TABLE]
    _atomic_json(self.owned_path, {'interface': interface, 'gateway': gateway}, mode=0o600)
    try:
      if override_ipv4:
        self._cmd(route_args)
      if ipv6_route is not None:
        via = ['via', gateway6] if gateway6 else []
        self._cmd(['ip', '-6', 'route', 'replace', 'default', *via, 'dev', interface, 'table', PAN_POLICY_TABLE])
      for ip, override in ((['ip'], override_ipv4), (['ip', '-6'], ipv6_route is not None)):
        if override:
          self._cmd([*ip, 'rule', 'add', 'priority', str(PAN_RULE_MAIN_PRIO), 'lookup', 'main', 'suppress_prefixlength', '0'])
          self._cmd([*ip, 'rule', 'add', 'priority', str(PAN_RULE_TABLE_PRIO), 'table', PAN_POLICY_TABLE])
      self.active_families = families
      self._cmd(['resolvectl', 'domain', interface, '~.'], check=False)
      self._cmd(['resolvectl', 'default-route', interface, 'yes'], check=False)
      self._cmd(['resolvectl', 'flush-caches'], check=False)
      self.active_interface = interface
      self.active_gateway = gateway
    except Exception:
      self._rule_cleanup()
      self.owned_path.unlink(missing_ok=True)
      self.active_interface = ''
      self.active_gateway = ''
      raise


def _primary_routes(routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
  return [
    row for row in routes
    if row.get('dst', 'default') == 'default' and row.get('dev') and
    not any(str(row['dev']).startswith(prefix) for prefix in IGNORED_PRIMARY_PREFIXES)
  ]


class _Superseded(Exception):
  pass


class BluetoothPanOwner:
  """Persistent opt-in Bluetooth PAN owner for one bonded phone."""

  def __init__(self, parked: Callable[[], bool], *, root: Path | None = None,
               status_path: Path = STATUS_PATH, radio_preference: RadioPreference | None = None,
               bus_factory: Callable[[], PanBus] = PanBus, route_policy: PanRoutePolicy | None = None,
               routes_reader: Callable[[], list[dict[str, Any]]] = read_default_routes,
               route_interface: Callable[[], str] = effective_interface,
               probe_tcp_fn: Callable[[str], bool] = probe_tcp,
               probe_dns_fn: Callable[[str, list[str]], bool] = probe_dns,
               clock: Callable[[], float] = time.monotonic,
               log: Callable[..., None] | None = None,
               supported: Callable[[], bool] = bnep_supported,
               uplink_order: Callable[[], list[str]] = read_uplink_order) -> None:
    self.parked = parked
    self.supported = supported
    self.root = root
    self.status_path = status_path
    self.radio_preference = radio_preference if radio_preference is not None else RadioPreference()
    self.bus_factory = bus_factory
    self.route_policy = route_policy if route_policy is not None else PanRoutePolicy()
    self.route_interface = route_interface
    self._reconcile_lock = threading.Lock()
    self.routes_reader = routes_reader
    self.probe_tcp_fn = probe_tcp_fn
    self.probe_dns_fn = probe_dns_fn
    self.clock = clock
    self._log = log
    self.uplink_order = uplink_order

    self._lock = threading.RLock()
    self._wake = threading.Event()
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self._bus: PanBus | None = None

    self._config = read_config(self.root)
    self._generation = 0
    self._bluez_owner = ''
    self._nm_owner = ''
    self._backoff_index = 0
    self._failed_attempts = 0
    self._next_attempt_at = 0.0
    self._activating_since: float | None = None
    self._last_probe_at = -HEALTH_PROBE_INTERVAL_S
    self._last_probe_iface = ''
    self._health_fail_streak = 0
    self._internet_ok = False
    self._startup_cleaned = False
    self._last_error_code: str | None = None
    self._reconcile_error = ''
    self._outranked_down_checks = 0
    self._peer_was_connected = False
    self._was_parked = True
    self._gave_up_at: float | None = None
    self._state: dict[str, Any] = self._build_state()
    with _OWNER_LOCK:
      global _ACTIVE_OWNER
      _ACTIVE_OWNER = self

  def _emit_log(self, event: str, **fields: Any) -> None:
    if self._log is not None:
      self._log(event, **fields)
      return
    try:
      from openpilot.common.swaglog import cloudlog
      cloudlog.event(event, **fields)
    except Exception:
      pass

  def _bus_client(self) -> PanBus:
    if self._bus is None:
      self._bus = self.bus_factory()
    return self._bus

  def _build_state(self, *, state: str | None = None, peer_name: str = '', connected: bool = False,
                   internet_ok: bool = False, carrying_default: bool = False, interface: str = '',
                   error_code: str | None = None, detail: str = '', retrying: bool = False) -> dict[str, Any]:
    enabled = bool(self._config.get('enabled'))
    if state is None:
      state = 'waiting_phone' if enabled else 'disabled'
    return {
      'version': 1,
      'enabled': enabled,
      'address': self._config.get('address', '') if enabled else '',
      'peerName': peer_name if enabled else '',
      'profileUuid': self._config.get('profileUuid', '') if enabled else '',
      'state': state,
      'connected': connected if enabled else False,
      'internetOk': internet_ok if enabled else False,
      'carryingDefault': carrying_default if enabled else False,
      'interface': interface if enabled else '',
      'errorCode': error_code if enabled else None,
      'detail': detail if enabled else '',
      'retrying': retrying if enabled else False,
      'parked': bool(self.parked()),
      'supported': bool(self.supported()),
    }

  def _publish_status(self, state: dict[str, Any]) -> None:
    self._state = state
    payload = {
      'version': 1,
      'enabled': state['enabled'],
      'state': state['state'],
      'connected': state['connected'],
      'internetOk': state['internetOk'],
      'carryingDefault': state['carryingDefault'],
      'interface': state['interface'],
      'errorCode': state['errorCode'],
      'updated': self.clock(),
    }
    try:
      _atomic_json(self.status_path, payload, mode=0o644)
    except OSError:
      pass

  def _save_config(self, cfg: dict[str, Any]) -> None:
    validated = validate_config(cfg)
    _atomic_json(config_path(self.root), validated, mode=0o600)
    self._config = validated

  def _reset_health(self) -> None:
    self._last_probe_at = -HEALTH_PROBE_INTERVAL_S
    self._last_probe_iface = ''
    self._health_fail_streak = 0
    self._internet_ok = False
    self._activating_since = None

  def _deactivate_owned(self, bus: PanBus | None, profile_uuid: str, *, delete: bool) -> None:
    self.route_policy.clear_stale()
    if bus is None or not profile_uuid:
      return
    active = bus.nm_active_connection(profile_uuid)
    if active is not None:
      bus.deactivate_connection(active['path'])
    if delete:
      bus.delete_profile(profile_uuid)
      if not self._config['enabled'] and self._config['profileUuid'] == profile_uuid:
        self._save_config(dict(DEFAULT_CONFIG))

  def start(self) -> None:
    with self._lock:
      if self._thread is not None and self._thread.is_alive():
        return
      self._stop.clear()
      self._thread = threading.Thread(target=self._run, name='bluetooth-pan', daemon=True)
      self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    self._wake.set()
    thread = self._thread
    if thread is not None and thread.is_alive():
      thread.join(timeout=3.0)
    self._thread = None
    with self._reconcile_lock, self._lock:
      self.route_policy.clear_stale()
      bus, self._bus = self._bus, None
      if bus is not None:
        bus.close()

  def close(self) -> None:
    with _OWNER_LOCK:
      global _ACTIVE_OWNER
      if _ACTIVE_OWNER is self:
        _ACTIVE_OWNER = None
    self.stop()

  def _run(self) -> None:
    while not self._stop.is_set():
      self._wake.clear()
      delay: float | None = RECONCILE_INTERVAL_S
      try:
        state = self.reconcile_once()
        self._reconcile_error = ''
        with self._lock:
          if not self._config['enabled'] and not self._config['profileUuid']:
            delay = None
          elif state['connected'] or (state['state'] == 'standby' and not self._outranked_down_checks):
            delay = HEALTH_PROBE_INTERVAL_S
      except Exception as error:
        if type(error).__name__ != self._reconcile_error:  # log a repeating failure once
          self._reconcile_error = type(error).__name__
          self._emit_log('bt_pan_reconcile_error', error=self._reconcile_error)
      if not self._stop.is_set():
        self._wake.wait(delay)

  def snapshot(self) -> dict[str, Any]:
    with self._lock:
      return dict(self._state, parked=bool(self.parked()), supported=bool(self.supported()))

  def enable(self, address: str) -> dict[str, Any]:
    address = normalized_address(address)
    with self._lock:
      if not self.parked():
        raise BluetoothRejected('Park before enabling Bluetooth hotspot', code='park_required')
      if not self.supported():
        raise BluetoothRejected('This comma cannot use a Bluetooth hotspot', code='unsupported')
      bus = self._bus_client()
      bluez = bus.bluez_state()
      peer = bluez['devices'].get(address)
      if peer is None or not peer['paired']:
        raise BluetoothRejected('Pair this device before enabling Bluetooth hotspot', code='not_paired')
      if bluez['adapter_path'] and not peer['path'].startswith(bluez['adapter_path'] + '/'):
        raise BluetoothRejected('Device is on another Bluetooth adapter', code='changed')
      if IAP2_UUID not in peer['uuids']:
        raise BluetoothRejected('Select a paired iPhone', code='not_iphone')
      previous_uuid = self._config.get('profileUuid', '')
      previous_address = self._config.get('address', '') if self._config.get('enabled') else ''
      profile_uuid = previous_uuid or str(uuid.uuid4())
      switching = bool(previous_address and previous_address != address)
      self._generation += 1
      self._backoff_index = 0
      self._failed_attempts = 0
      self._next_attempt_at = 0.0
      self._last_error_code = None
      self._reset_health()
      if switching:
        self._deactivate_owned(bus, profile_uuid, delete=False)
      self._save_config({'version': 1, 'enabled': True, 'address': address, 'profileUuid': profile_uuid})
      self._emit_log('bt_pan_enabled', peer=redact_address(address), switched=switching)
      state = self._build_state(state='connecting', peer_name=peer['name'])
      self._publish_status(state)
      self._wake.set()
      return dict(state)

  def disable(self) -> dict[str, Any]:
    with self._lock:
      previous_uuid = self._config.get('profileUuid', '')
      previous_address = self._config.get('address', '')
      self._generation += 1
      self._backoff_index = 0
      self._failed_attempts = 0
      self._next_attempt_at = 0.0
      self._last_error_code = None
      self._reset_health()
      self._save_config(dict(DEFAULT_CONFIG, profileUuid=previous_uuid))
      if self._reconcile_lock.locked():
        state = self._build_state(state='disabled')
        self._publish_status(state)
        self._wake.set()
        return dict(state)
      bus = None
      try:
        bus = self._bus_client()
      except Exception:
        bus = None
      self._deactivate_owned(bus, previous_uuid, delete=True)
      if previous_address:
        self._emit_log('bt_pan_disabled', peer=redact_address(previous_address))
      state = self._build_state(state='disabled')
      self._publish_status(state)
      self._wake.set()
      return dict(state)

  def retry(self) -> dict[str, Any]:
    with self._lock:
      if not self._config.get('enabled'):
        raise BluetoothRejected('Bluetooth hotspot is not enabled', code='not_enabled')
      self._generation += 1
      self._backoff_index = 0
      self._failed_attempts = 0
      self._next_attempt_at = 0.0
      self._last_error_code = None
      self._reset_health()
      state = self._build_state(state='connecting', peer_name=self._state.get('peerName', ''))
      self._publish_status(state)
      self._wake.set()
      return dict(state)

  def forget_peer(self, address: str) -> None:
    try:
      target = normalized_address(address)
    except ValueError:
      return
    with self._lock:
      if self._config.get('address') == target:
        self._emit_log('bt_pan_forgot_peer', peer=redact_address(target))
        self.disable()

  def _radio_powered(self, bluez: dict[str, Any]) -> bool:
    try:
      if not self.radio_preference.enabled():
        return False
    except OSError:
      return False
    return bool(bluez.get('adapter_path') and bluez.get('powered'))

  def _advance_backoff(self) -> None:
    self._failed_attempts += 1
    delay = BACKOFF_SECONDS[min(self._backoff_index, len(BACKOFF_SECONDS) - 1)]
    self._next_attempt_at = self.clock() + delay
    if self._backoff_index < len(BACKOFF_SECONDS) - 1:
      self._backoff_index += 1

  def _probe_pan_health(self, iface: str, nameservers: list[str], read) -> bool:
    now = self.clock()
    if iface != self._last_probe_iface:
      self._last_probe_iface = iface
      self._last_probe_at = -HEALTH_PROBE_INTERVAL_S
      self._health_fail_streak = 0
      self._internet_ok = False
    if now - self._last_probe_at < HEALTH_PROBE_INTERVAL_S:
      return self._internet_ok
    self._last_probe_at = now
    ok = bool(read(self.probe_tcp_fn, iface) and read(self.probe_dns_fn, iface, nameservers))
    if ok:
      self._health_fail_streak = 0
      self._internet_ok = True
    elif self._internet_ok:
      self._health_fail_streak += 1
      if self._health_fail_streak >= HEALTH_FAIL_THRESHOLD:
        self._internet_ok = False
    else:
      self._internet_ok = False
    return self._internet_ok

  def _outranked_by(self, primaries: list[dict[str, Any]], read) -> str:
    """The name of a working connection ranked above the hotspot, or '' when the hotspot should carry traffic."""
    order = read(self.uplink_order)
    rank = order.index('bluetooth') if 'bluetooth' in order else len(order)
    above = [str(route['dev']) for route in primaries
             if (kind := uplink_kind(str(route['dev']))) is None or kind not in order or order.index(kind) < rank]
    working = next((dev for dev in above if read(self.probe_tcp_fn, dev)), '')
    if working:
      self._outranked_down_checks = 0
      kind = uplink_kind(working)
      return UPLINK_NAMES.get(kind, 'Another connection') if kind else 'Another connection'
    if not above:
      self._outranked_down_checks = 0
      return ''
    # A route that is still there but fails one check may be a blip: confirm before linking to the iPhone.
    self._outranked_down_checks += 1
    if self._outranked_down_checks < OUTRANKED_DOWN_CHECKS:
      return 'Another connection'
    return ''

  def reconcile_once(self) -> dict[str, Any]:
    with self._reconcile_lock:
      try:
        return self._reconcile()
      except _Superseded:
        return self.snapshot()

  def _reconcile(self) -> dict[str, Any]:
    with self._lock:
      if self._config['enabled']:
        saved = read_config(self.root)
        if not saved['enabled'] and saved['profileUuid'] == self._config['profileUuid']:
          self._config = saved
          self._generation += 1
          self._reset_health()
      gen = self._generation

      def read(fn, *args):
        self._lock.release()
        try:
          result = fn(*args)
        finally:
          self._lock.acquire()
          if gen != self._generation or self._stop.is_set():
            raise _Superseded
        return result

      if not self._startup_cleaned:
        self.route_policy.clear_stale()
        self._startup_cleaned = True

      if not self._config['enabled'] and not self._config['profileUuid']:
        state = self._build_state(state='disabled')
        self._publish_status(state)
        return dict(state)

      try:
        bus = self._bus_client()
        bluez_owner = read(bus.bluez_owner)
        nm_owner = read(bus.nm_owner)
      except (BluetoothUnavailable, RuntimeError, OSError):
        self.route_policy.clear_stale()
        state = self._build_state(
          state='error' if self._config.get('enabled') else 'disabled',
          error_code='service_unavailable' if self._config.get('enabled') else None,
          detail='Bluetooth or NetworkManager is starting.' if self._config.get('enabled') else '',
        )
        self._publish_status(state)
        return dict(state)

      if (self._bluez_owner and bluez_owner != self._bluez_owner) or (self._nm_owner and nm_owner != self._nm_owner):
        self._emit_log('bt_pan_daemon_restarted', bluez_changed=bluez_owner != self._bluez_owner,
                       nm_changed=nm_owner != self._nm_owner)
        self._backoff_index = 0
        self._failed_attempts = 0
        self._next_attempt_at = 0.0
        self._reset_health()
      self._bluez_owner = bluez_owner
      self._nm_owner = nm_owner

      if not self._config.get('enabled'):
        self._deactivate_owned(bus, self._config.get('profileUuid', ''), delete=True)
        state = self._build_state(state='disabled')
        self._publish_status(state)
        return dict(state)

      if not self.supported():
        self.route_policy.clear_stale()
        state = self._build_state(state='error', error_code='unsupported',
                                  detail='This comma cannot use a Bluetooth hotspot until AGNOS adds Bluetooth networking.')
        self._publish_status(state)
        return dict(state)

      if not nm_owner or not bluez_owner:
        self.route_policy.clear_stale()
        state = self._build_state(
          state='error',
          error_code='service_unavailable',
          detail='Waiting for Bluetooth and NetworkManager.',
        )
        self._publish_status(state)
        return dict(state)

      try:
        bluez = read(bus.bluez_state)
      except (BluetoothUnavailable, RuntimeError, OSError):
        self.route_policy.clear_stale()
        state = self._build_state(state='error', error_code='service_unavailable', detail='Bluetooth service is unavailable.')
        self._publish_status(state)
        return dict(state)

      if not self._radio_powered(bluez):
        self._deactivate_owned(bus, self._config['profileUuid'], delete=False)
        self._reset_health()
        self._backoff_index = 0
        self._failed_attempts = 0
        self._next_attempt_at = 0.0
        state = self._build_state(state='radio_off', detail='Bluetooth is turned off.')
        self._publish_status(state)
        return dict(state)

      address = self._config['address']
      profile_uuid = self._config['profileUuid']
      peer = bluez['devices'].get(address)
      if peer is None or not peer['path'].startswith(bluez['adapter_path'] + '/'):
        self.route_policy.clear_stale()
        self._reset_health()
        state = self._build_state(state='waiting_phone')
        self._publish_status(state)
        return dict(state)
      if not peer['paired']:
        self._emit_log('bt_pan_peer_unpaired', peer=redact_address(address))
        self.disable()
        self._deactivate_owned(bus, profile_uuid, delete=True)
        return dict(self._state)

      peer_name = peer['name']
      peer_connected = bool(peer.get('connected'))
      if peer_connected and not self._peer_was_connected and self._failed_attempts:
        # The iPhone just came back over Bluetooth (say, getting into the car): worth asking it again.
        self._backoff_index = 0
        self._failed_attempts = 0
        self._next_attempt_at = 0.0
      self._peer_was_connected = peer_connected
      parked = bool(self.parked())
      if self._was_parked and not parked and self._failed_attempts:
        # A new drive starts the ladder over too.
        self._backoff_index = 0
        self._failed_attempts = 0
        self._next_attempt_at = 0.0
      self._was_parked = parked
      if peer.get('blocked'):
        self._deactivate_owned(bus, profile_uuid, delete=False)
        self._reset_health()
        state = self._build_state(state='waiting_phone', peer_name=peer_name,
                                  detail='Waiting for phone availability.')
        self._publish_status(state)
        return dict(state)

      primaries = _primary_routes(read(self.routes_reader))
      outranked_by = self._outranked_by(primaries, read)
      if outranked_by:
        # Stay off the iPhone entirely while a better connection works: linking shows its hotspot indicator and costs its battery.
        active = read(bus.nm_active_connection, profile_uuid)
        if active is not None:
          bus.deactivate_connection(active['path'])
        self.route_policy.clear_stale()
        self._reset_health()
        state = self._build_state(state='standby', peer_name=peer_name, detail=f'Standing by; {outranked_by} is in use.')
        self._publish_status(state)
        return dict(state)

      active = read(bus.nm_active_connection, profile_uuid)
      if active is not None:
        if self._generation != gen or (active.get('address') and active['address'] != address):
          bus.deactivate_connection(active['path'])
          if self._generation != gen:
            return dict(self._state)
          active = None
      if active is not None:
        if active['device_state'] == NM_DEVICE_STATE_FAILED:
          code = 'address_failed' if active['device_reason'] == 5 else 'hotspot_unavailable'
          detail = ('Could not get an IP address from the iPhone.' if code == 'address_failed'
                    else 'Personal Hotspot did not answer on this iPhone.')
          bus.deactivate_connection(active['path'])
          self._reset_health()
          self._advance_backoff()
          self._last_error_code = code
          state = self._build_state(state='error', peer_name=peer_name, error_code=code, detail=detail, retrying=True)
          self._publish_status(state)
          return dict(state)

        if active['state'] == NM_ACTIVE_STATE_ACTIVATING:
          now = self.clock()
          if self._activating_since is None:
            self._activating_since = now
          if now - self._activating_since < ACTIVATION_TIMEOUT_S:
            state = self._build_state(state='connecting', peer_name=peer_name, detail='Connecting to Personal Hotspot…')
            self._publish_status(state)
            return dict(state)
          in_ip_config = active['device_state'] in (NM_DEVICE_STATE_IP_CONFIG, NM_DEVICE_STATE_IP_CHECK)
          code = 'address_failed' if in_ip_config else 'hotspot_unavailable'
          detail = ('Could not get an IP address from the iPhone.' if code == 'address_failed'
                    else 'Personal Hotspot did not answer on this iPhone.')
          bus.deactivate_connection(active['path'])
          self._reset_health()
          self._advance_backoff()
          self._last_error_code = code
          state = self._build_state(state='error', peer_name=peer_name, error_code=code, detail=detail, retrying=True)
          self._publish_status(state)
          return dict(state)

        if active['state'] == NM_ACTIVE_STATE_ACTIVATED:
          self._activating_since = None
          self._backoff_index = 0
          self._failed_attempts = 0
          self._next_attempt_at = 0.0
          iface = active['ip_interface'] or peer.get('network_interface', '')
          if not is_pan_interface(iface):
            self.route_policy.clear_stale()
            state = self._build_state(state='connecting', peer_name=peer_name, detail='Waiting for network interface…')
            self._publish_status(state)
            return dict(state)

          internet_ok = self._probe_pan_health(iface, active.get('nameservers', []), read)
          if internet_ok:
            self.route_policy.apply(iface, active.get('gateway', ''), override_ipv4=bool(primaries))
            carrying = read(self.route_interface) == iface
            self._last_error_code = None
            state = self._build_state(
              state='active' if carrying else 'connected', peer_name=peer_name, connected=True, internet_ok=True,
              carrying_default=carrying, interface=iface,
              detail='Carrying default internet traffic.' if carrying else 'Waiting for route handoff.',
            )
            self._publish_status(state)
            return dict(state)

          self.route_policy.clear_stale()
          self._last_error_code = 'internet_unavailable'
          state = self._build_state(
            state='error', peer_name=peer_name, connected=True, internet_ok=False,
            carrying_default=False, interface=iface, error_code='internet_unavailable',
            detail='Hotspot connected, but internet or DNS is unavailable.',
          )
          self._publish_status(state)
          return dict(state)

      # Not active in NetworkManager
      self.route_policy.clear_stale()
      attempted = self._activating_since is not None
      self._reset_health()
      if attempted:
        # NetworkManager dropped the attempt unfinished (the iPhone refused the link): back off instead of redialing.
        if not self._failed_attempts:
          self._emit_log('bt_pan_attempt_dropped', peer=redact_address(address))
        self._advance_backoff()
        self._last_error_code = 'hotspot_unavailable'
        state = self._build_state(state='error', peer_name=peer_name, error_code='hotspot_unavailable',
                                  detail='Personal Hotspot ended the connection. Turn on Allow Others to Join on your iPhone.',
                                  retrying=True)
        self._publish_status(state)
        return dict(state)
      now = self.clock()
      if self._failed_attempts < MAX_FAILED_ATTEMPTS:
        self._gave_up_at = None
      else:
        if self._gave_up_at is None:
          self._gave_up_at = now
        if now - self._gave_up_at < GIVEN_UP_RETRY_S:
          # Each attempt flashes the iPhone's hotspot indicator, so stop asking a phone that keeps refusing.
          state = self._build_state(state='error', peer_name=peer_name, error_code=self._last_error_code or 'hotspot_unavailable',
                                    detail=GIVEN_UP_DETAIL)
          self._publish_status(state)
          return dict(state)
        # One quiet try: a refusal gives up for another hour rather than restarting the ladder.
        self._gave_up_at = None
        self._failed_attempts = MAX_FAILED_ATTEMPTS - 1
        self._next_attempt_at = 0.0
      if now < self._next_attempt_at:
        retry_code = self._last_error_code
        state = self._build_state(
          state='error' if retry_code else 'waiting_phone',
          peer_name=peer_name,
          error_code=retry_code,
          detail=self._state.get('detail') or 'Waiting before retrying hotspot.',
          retrying=True,
        )
        self._publish_status(state)
        return dict(state)

      nm_dev = read(bus.nm_bt_device, address)
      if nm_dev is None or (not nm_dev['has_nap'] and not peer['has_nap']):
        self._advance_backoff()
        self._last_error_code = 'hotspot_unavailable'
        detail = 'Personal Hotspot is unavailable. Enable Allow Others to Join on your iPhone.'
        state = self._build_state(state='error', peer_name=peer_name, error_code='hotspot_unavailable',
                                  detail=detail, retrying=True)
        self._publish_status(state)
        return dict(state)

      try:
        conn_path = read(bus.ensure_profile, profile_uuid, address)
        self._lock.release()
        try:
          active_path = bus.activate_profile(conn_path, nm_dev['path'])
        finally:
          self._lock.acquire()
      except (RuntimeError, BluetoothUnavailable, OSError) as exc:
        if gen != self._generation:
          return dict(self._state)
        self._emit_log('bt_pan_activate_failed', peer=redact_address(address))
        self._advance_backoff()
        self._last_error_code = 'hotspot_unavailable' if 'timeout' not in str(exc).lower() else 'address_failed'
        state = self._build_state(
          state='error', peer_name=peer_name, error_code=self._last_error_code,
          detail='Could not connect to Personal Hotspot on this iPhone.', retrying=True,
        )
        self._publish_status(state)
        return dict(state)

      if self._generation != gen or self._stop.is_set():
        try:
          bus.deactivate_connection(active_path)
        except Exception:
          pass
        return dict(self._state)

      self._activating_since = self.clock()
      self._last_error_code = None
      state = self._build_state(state='connecting', peer_name=peer_name, detail='Connecting to Personal Hotspot…')
      self._publish_status(state)
      return dict(state)


def forget_saved_peer(address: str, root: Path | None = None) -> None:
  """Clean up PAN persistence and NM profile when a phone is forgotten."""
  try:
    target = normalized_address(address)
  except ValueError:
    return
  with _OWNER_LOCK:
    owner = _ACTIVE_OWNER
  if owner is not None and root is None:
    owner.forget_peer(target)
    return
  cfg = read_config(root)
  if cfg.get('address') != target:
    return
  _atomic_json(config_path(root), dict(DEFAULT_CONFIG, profileUuid=cfg['profileUuid']))


def _diagnostics() -> dict[str, Any]:
  cfg = read_config()
  status = _read_cached_status() or {}
  bus = PanBus()
  try:
    profiles = sum(1 for _, data in bus.nm_connections() if data.get('connection', {}).get('id') == PROFILE_ID)
    active = bus.nm_active_connection(cfg.get('profileUuid', '')) if cfg.get('profileUuid') else None
  except Exception:
    profiles, active = -1, None
  finally:
    bus.close()
  return {
    'enabled': cfg.get('enabled', False),
    'peer': redact_address(cfg.get('address', '')),
    'profileCount': profiles,
    'active': bool(active),
    'interface': (active or {}).get('ip_interface', ''),
    'status': status,
    'defaultRoutes': read_default_routes(),
  }


if __name__ == '__main__':
  print(json.dumps(_diagnostics(), indent=2))
