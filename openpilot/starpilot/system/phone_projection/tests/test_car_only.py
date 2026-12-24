import threading
from types import SimpleNamespace as NS

from openpilot.starpilot.system.phone_projection import settings
from openpilot.starpilot.system.phone_projection.bluez import IAP2_UUID
from openpilot.starpilot.system.phone_projection.car_only import CarOnlyKeeper, Ignition, wifi_address

PHONE = "AA:BB:CC:DD:EE:FF"
OTHER = "11:22:33:44:55:66"


class Messages:
  def __init__(self, ignition, alive=True):
    self.ignition, self.alive_ = ignition, alive

  def update(self, timeout=0):
    pass

  @property
  def seen(self):
    return {"pandaStates": True}

  @property
  def alive(self):
    return {"pandaStates": self.alive_}

  def __getitem__(self, name):
    return [NS(ignitionLine=self.ignition, ignitionCan=False)]


class Bluez:
  def __init__(self):
    self.calls = []

  def devices(self):
    return [{"path": "/org/bluez/hci0/dev_AA", "address": PHONE, "name": "iPhone", "paired": True, "connected": False,
             "uuids": [IAP2_UUID]},
            {"path": "/org/bluez/hci0/dev_11", "address": OTHER, "name": "Speaker", "paired": True, "connected": False, "uuids": []}]

  def set_blocked(self, path, blocked):
    self.calls.append((path, blocked))


def test_ignition_holds_on_through_a_short_gap():
  now = [100.0]
  messages = Messages(True)
  ignition = Ignition(messages, clock=lambda: now[0], grace=30)
  assert ignition.on()
  messages.ignition = False
  now[0] = 120
  assert ignition.on()
  now[0] = 131
  assert not ignition.on()
  messages.ignition, messages.alive_ = True, False
  assert not ignition.on()  # stale panda data never counts as the car on


def test_wifi_address_reads_the_hotspot_arp_entry(tmp_path):
  arp = tmp_path / "arp"
  arp.write_text("\n".join(["IP address  HW type  Flags  HW address  Mask  Device",
                            "172.31.254.12  0x1  0x2  6a:11:22:33:44:55  *  galaxy0",
                            "192.168.1.5  0x1  0x2  00:11:22:33:44:55  *  wlan0"]))
  assert wifi_address("172.31.254.12", arp) == "6a:11:22:33:44:55"
  assert wifi_address("192.168.1.5", arp) == ""


def keeper(tmp_path, car_on, holds):
  settings.update(tmp_path, car_only=(PHONE,))
  ignition = NS(on=lambda: car_on[0])
  return CarOnlyKeeper(Bluez(), lambda: settings.load(tmp_path), log=lambda m: None, ignition=ignition,
                       state_dir=tmp_path / "state", hold=holds.append)


def test_keeper_blocks_car_only_phones_while_the_car_is_off(tmp_path):
  car_on, holds = [False], []
  k = keeper(tmp_path, car_on, holds)
  k.wifi[PHONE] = "6a:11:22:33:44:55"
  k.tick()
  assert k.held_back() == {PHONE} and k.bluez.calls == [("/org/bluez/hci0/dev_AA", True)]
  assert holds[-1] == ["6a:11:22:33:44:55"]
  assert k.phones == [{"address": PHONE, "name": "iPhone", "kind": "iphone"}]
  k.tick()
  assert len(k.bluez.calls) == 1  # blocked once, not every tick
  car_on[0] = True
  k.tick()
  assert k.held_back() == frozenset() and k.bluez.calls[-1] == ("/org/bluez/hci0/dev_AA", False) and holds[-1] == []


def test_logs_never_carry_a_phone_address(tmp_path, monkeypatch):
  from openpilot.starpilot.system.phone_projection import car_only
  k, lines = keeper(tmp_path, [False], []), []
  k.log = lines.append
  monkeypatch.setattr(car_only, "wifi_address", lambda ip: "6a:11:22:33:44:55")

  def refuse(path, blocked):
    raise OSError(f"{path} {PHONE}")

  monkeypatch.setattr(k.bluez, "set_blocked", refuse)
  k.remember_wifi(PHONE, "172.31.254.12")
  k.tick()
  assert len(lines) == 3 and not any(text in line for line in lines for text in (PHONE, "6a:11", "dev_AA"))


def test_keeper_releases_phones_it_blocked_before_a_restart(tmp_path):
  car_on, holds = [False], []
  k = keeper(tmp_path, car_on, holds)
  k.tick()
  again = keeper(tmp_path, car_on, holds)
  assert again.blocked == {PHONE}
  again.release()
  assert again.bluez.calls == [("/org/bluez/hci0/dev_AA", False)] and holds[-1] == [] and again.held_back() == frozenset()
  again.tick()
  assert again.bluez.calls == [("/org/bluez/hci0/dev_AA", False)]  # no blocking after release


def test_car_only_setting_round_trips(tmp_path):
  settings.update(tmp_path, car_only=("aa:bb:cc:dd:ee:ff", "bogus", PHONE))
  assert settings.load(tmp_path).car_only == (PHONE,)


def test_carplay_does_not_call_a_held_iphone(tmp_path):
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner

  def connect(address):
    raise AssertionError("dialed a held phone")

  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.state, runner.message, runner.phone, runner.address = "starting", "", "", ""
  runner.session, runner.server_key = None, None
  runner.mfi_loader, runner.hotspot_source, runner.connect = (lambda: object()), (lambda: object()), connect
  runner.ctx = NS(showing="", held_back=lambda: frozenset({PHONE}), settings=lambda: settings.Settings(), bluez=Bluez(),
                  log=lambda m: None, stop=threading.Event())
  runner._attempt()
  assert runner.state == "waiting_car"


def test_status_with_phones_keeps_the_picture_fields(tmp_path):
  from openpilot.starpilot.system.phone_projection.ipc import StatusReader, write_status
  path = tmp_path / "status.json"
  phones = [{"address": f"AA:BB:CC:DD:EE:{i:02X}", "name": f"Phone {i}", "kind": "iphone"} for i in range(8)]
  write_status({"state": "active", "stream": 1, "crop": [0, 0, 960, 1080], "carOn": True, "phones": phones}, path)
  value = StatusReader(path).read()
  assert value["stream"] == 1 and value["crop"] == [0, 0, 960, 1080] and len(value["phones"]) == 8
