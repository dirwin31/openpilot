import os
import threading
import time
from typing import Any

import pytest


from openpilot.starpilot.system.carplay.phone_receiver.tests.fake_phone import FakeAudio, FakePairing, Phone, RecordingHost, wait_for
from openpilot.starpilot.system.carplay.phone_receiver import Display, Receiver, ReceiverConfig


def descriptors() -> int:
  return len(os.listdir("/dev/fd"))


@pytest.fixture(autouse=True)
def no_leaks():
  """Every test must give back its threads and descriptors, and must not kill a thread by exception."""
  crashes = []
  previous_hook, threading.excepthook = threading.excepthook, crashes.append
  threads, files = set(threading.enumerate()), descriptors()
  yield
  deadline = time.monotonic() + 3
  while time.monotonic() < deadline and (set(threading.enumerate()) - threads or descriptors() > files):
    time.sleep(0.01)
  threading.excepthook = previous_hook
  assert not set(threading.enumerate()) - threads
  assert descriptors() <= files
  assert not crashes


class Bench:
  def __init__(self, **config) -> None:
    self.host = RecordingHost()
    self.audio: list[FakeAudio] = []
    self.phones: list[Phone] = []
    settings: dict[str, Any] = {"name": "Car", "receiver_id": "02:00:00:00:00:01", "display": Display(800, 480, 150, 90), "host": "127.0.0.1", "port": 0}
    self.receiver = Receiver(ReceiverConfig(**{**settings, **config}), FakePairing, self.host, self._open_audio)
    self.receiver.start()

  def _open_audio(self, session, context) -> FakeAudio:
    self.audio.append(FakeAudio(session, context))
    return self.audio[-1]

  def phone(self) -> Phone:
    phone = Phone(self.receiver.port)
    self.phones.append(phone)
    return phone

  def connected(self) -> Phone:
    """A phone that is verified, set up and has its event channel open."""
    phone = self.phone()
    phone.verify()
    phone.setup_session()
    ready = self.host.count("events_ready")
    phone.open_events()
    wait_for(lambda: self.host.count("events_ready") > ready)
    return phone

  def close(self) -> None:
    for phone in self.phones:
      phone.close()
    assert self.receiver.close(5)


@pytest.fixture
def bench_factory():
  benches = []

  def make(**config) -> Bench:
    benches.append(Bench(**config))
    return benches[-1]
  yield make
  for bench in benches:
    bench.close()


@pytest.fixture
def bench(bench_factory):
  return bench_factory()
