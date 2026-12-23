import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from openpilot.starpilot.system.carplay.phone_pairing import PairedPhones, StoreError
from openpilot.starpilot.system.carplay.phone_pairing.store import MAX_FILE_SIZE, MAX_PHONES

KEY = bytes(range(32))


@pytest.fixture
def path(tmp_path) -> Path:
  return tmp_path / "phones.json"


def test_file_format_and_permissions(tmp_path):
  path = tmp_path / "new" / "phones.json"
  phones = PairedPhones(path)
  assert phones.get("a") is None and not path.parent.exists()
  phones.add("a", KEY)
  assert json.loads(path.read_text()) == {"a": KEY.hex()}
  assert stat.S_IMODE(path.stat().st_mode) == 0o600
  assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_existing_file_keeps_its_phones(path):
  accented = "\xe9t\xe9"
  path.write_text(json.dumps({"old": KEY.hex().upper(), accented: KEY.hex()}))
  phones = PairedPhones(path)
  assert phones.get("old") == phones.get(accented) == KEY
  phones.add("new", bytes(32))
  assert PairedPhones(path).identifiers() == ["old", accented, "new"]
  assert PairedPhones(path).get("old") == KEY


def test_replace_and_remove(path):
  phones = PairedPhones(path)
  phones.add("a", KEY)
  phones.add("a", bytes(32))
  assert phones.get("a") == bytes(32)
  assert phones.remove("a") and not phones.remove("a")
  assert phones.identifiers() == []


def test_saving_the_same_phone_again_does_not_rewrite(path):
  phones = PairedPhones(path)
  phones.add("a", KEY)
  before = path.stat().st_ino
  phones.add("a", KEY)
  assert path.stat().st_ino == before


NONSENSE = [
  b"",
  b"{",
  b"[]",
  b"null",
  b"\xff\xfe",
  json.dumps({"a": KEY.hex()}).encode()[:-5],
  b"[" * 200000,
  b" " * (MAX_FILE_SIZE + 1),
]


@pytest.mark.parametrize("content", NONSENSE, ids=range(len(NONSENSE)))
def test_nonsense_file_counts_as_empty_and_is_kept_aside_by_the_next_save(path, content, caplog):
  aside = path.with_name("phones.json.damaged")
  aside.write_bytes(b"older damage")
  path.write_bytes(content)
  path.chmod(0o644)
  phones = PairedPhones(path)
  assert phones.get("a") is None and phones.identifiers() == [] and not phones.remove("a")
  assert path.read_bytes() == content and aside.read_bytes() == b"older damage"
  assert not caplog.records

  phones.add("a", KEY)
  phones.add("b", KEY)
  assert phones.identifiers() == ["a", "b"]
  assert aside.read_bytes() == content
  assert [stat.S_IMODE(file.stat().st_mode) for file in (path, aside)] == [0o600, 0o600]
  assert sorted(os.listdir(path.parent)) == [path.name, aside.name]
  assert len(caplog.records) == 1
  assert str(path.parent) not in caplog.text and KEY.hex() not in caplog.text


@pytest.mark.parametrize(("identifier", "key"), [
  ("bad", 5),
  ("bad", None),
  ("bad", {"nested": KEY.hex()}),
  ("bad", "00"),
  ("bad", "zz" * 32),
  ("bad", " " * 64),
  ("bad", KEY.hex() + "\n"),
  ("", KEY.hex()),
  ("x" * 129, KEY.hex()),
  (chr(0xD800), KEY.hex()),
], ids=range(10))
def test_unusable_entry_is_skipped_and_the_rest_keep_working(path, identifier, key, caplog):
  path.write_text(json.dumps({"first": KEY.hex(), identifier: key, "last": KEY.hex()}))
  phones = PairedPhones(path)
  assert phones.identifiers() == ["first", "last"]
  assert phones.get(identifier) is None
  phones.add("new", bytes(32))
  assert json.loads(path.read_text()) == {"first": KEY.hex(), "last": KEY.hex(), "new": bytes(32).hex()}
  assert os.listdir(path.parent) == [path.name]
  assert not caplog.records


def test_unusable_entries_do_not_use_up_capacity(path):
  path.write_text(json.dumps({str(n): "bad" for n in range(MAX_PHONES)}))
  PairedPhones(path).add("a", KEY)
  assert PairedPhones(path).identifiers() == ["a"]


def test_failed_save_after_moving_damage_aside_can_be_retried(path, monkeypatch):
  path.write_bytes(b"{")
  phones = PairedPhones(path)

  def fail(*_):
    raise OSError("disk full")

  with monkeypatch.context() as patch:
    patch.setattr(os, "fsync", fail)
    with pytest.raises(StoreError):
      phones.add("a", KEY)
  phones.add("a", KEY)
  assert phones.get("a") == KEY
  assert path.with_name("phones.json.damaged").read_bytes() == b"{"


def test_concurrent_saves_over_a_damaged_file_lose_nothing(path, caplog):
  path.write_bytes(b"{")
  threads = [threading.Thread(target=PairedPhones(path).add, args=(str(n), KEY)) for n in range(12)]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join(30)
  assert sorted(PairedPhones(path).identifiers(), key=int) == [str(n) for n in range(12)]
  assert path.with_name("phones.json.damaged").read_bytes() == b"{"
  assert len(caplog.records) == 1


@pytest.mark.parametrize("error", [PermissionError, OSError])
def test_read_error_is_not_damage(path, monkeypatch, error):
  path.write_bytes(b"{")

  open_file = os.open

  def fail(target, *rest, **options):
    if target == path:
      raise error("no")
    return open_file(target, *rest, **options)

  phones = PairedPhones(path)
  with monkeypatch.context() as patch:
    patch.setattr(os, "open", fail)
    for use in (lambda: phones.get("a"), lambda: phones.add("a", KEY), lambda: phones.remove("a")):
      with pytest.raises(StoreError, match="cannot be read"):
        use()
  assert path.read_bytes() == b"{"
  assert os.listdir(path.parent) == [path.name]


def test_a_pipe_in_place_of_the_file_does_not_hang(path):
  os.mkfifo(path)
  with pytest.raises(StoreError, match="cannot be read"):
    PairedPhones(path).get("a")


def test_unreadable_path(path):
  path.mkdir()
  for use in (lambda: PairedPhones(path).get("a"), lambda: PairedPhones(path).add("a", KEY)):
    with pytest.raises(StoreError):
      use()


def test_capacity_refuses_new_phones_but_not_known_ones(path):
  path.write_text(json.dumps({str(n): KEY.hex() for n in range(MAX_PHONES)}))
  phones = PairedPhones(path)
  with pytest.raises(StoreError):
    phones.add("one more", KEY)
  phones.add("0", bytes(32))
  assert phones.get("0") == bytes(32)


@pytest.mark.parametrize(("identifier", "key"), [("a", bytes(31)), ("", KEY), ("x" * 129, KEY), (chr(0xD800), KEY)], ids=range(4))
def test_add_refuses_what_it_could_not_read_back(path, identifier, key):
  with pytest.raises(ValueError):
    PairedPhones(path).add(identifier, key)
  assert not path.exists()


@pytest.mark.parametrize("broken", ["replace", "fsync"])
def test_failed_write_keeps_the_old_file_and_leaves_no_litter(path, monkeypatch, broken):
  phones = PairedPhones(path)
  phones.add("a", KEY)
  before = path.read_bytes()

  def fail(*_):
    raise OSError("disk full")

  with monkeypatch.context() as patch:
    patch.setattr(os, broken, fail)
    with pytest.raises(StoreError):
      phones.add("b", KEY)
  assert path.read_bytes() == before
  assert os.listdir(path.parent) == [path.name]


def test_threads_with_separate_instances_lose_nothing(path):
  problems = []

  def work(worker: int) -> None:
    try:
      for n in range(10):
        PairedPhones(path).add(f"{worker}-{n}", KEY)
        assert PairedPhones(path).get(f"{worker}-{n}") == KEY
    except Exception as error:
      problems.append(error)

  threads = [threading.Thread(target=work, args=(worker,)) for worker in range(8)]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join(60)
  assert problems == []
  assert len(PairedPhones(path).identifiers()) == 80
  assert os.listdir(path.parent) == [path.name]


def test_processes_lose_nothing(path):
  script = """
import sys
from openpilot.starpilot.system.carplay.phone_pairing import PairedPhones
for n in range(20):
  PairedPhones(sys.argv[2]).add(f"{sys.argv[3]}-{n}", bytes(32))
"""
  root = str(Path(__file__).parents[6])
  workers = [subprocess.Popen([sys.executable, "-B", "-c", script, root, str(path), str(n)]) for n in range(4)]
  assert [worker.wait(60) for worker in workers] == [0] * 4
  assert len(PairedPhones(path).identifiers()) == 80
