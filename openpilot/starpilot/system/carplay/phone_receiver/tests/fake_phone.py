"""The phone's half of the protocol, written against the spec without the package's crypto or parser."""

import plistlib
import socket
import struct
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.hashes import SHA512
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from openpilot.starpilot.system.carplay.phone_receiver import Host, SessionKeys, VerifyResult

SHARED = bytes(range(32))
TO_RECEIVER, TO_PHONE = b"\x11" * 32, b"\x22" * 32
TUNNEL_UUID = "E9459FD0-BCAD-4C45-820F-1E72447EF2F2"
TIMEOUT = 5.0


def wait_for(condition, timeout: float = TIMEOUT):
  deadline = time.monotonic() + timeout
  while not (result := condition()):
    assert time.monotonic() < deadline, "condition not reached in time"
    time.sleep(0.002)
  return result


def hkdf(salt: str, info: str) -> bytes:
  return HKDF(algorithm=SHA512(), length=32, salt=salt.encode(), info=info.encode()).derive(SHARED)


def media(stream_id: int) -> bytes:
  return hkdf(f"DataStream-Salt{stream_id}", "DataStream-Output-Encryption-Key")


def nonce(count: int) -> bytes:
  return bytes(4) + count.to_bytes(8, "little")


class Sealer:
  def __init__(self, key: bytes) -> None:
    self.cipher, self.count = ChaCha20Poly1305(key), 0

  def __call__(self, data: bytes, size: int = 16384) -> bytes:
    out = b""
    for start in range(0, len(data), size):
      chunk = data[start:start + size]
      length = struct.pack("<H", len(chunk))
      out += length + self.cipher.encrypt(nonce(self.count), chunk, length)
      self.count += 1
    return out


class Wire:
  """Blocking client socket that can switch to encrypted records."""

  def __init__(self, port: int, address: str = "127.0.0.1") -> None:
    self.sock = socket.create_connection((address, port), TIMEOUT)
    self.plain = b""
    self.seal = None
    self.cipher = None
    self.count = 0

  def encrypt(self, send_key: bytes, receive_key: bytes) -> None:
    self.seal, self.cipher = Sealer(send_key), ChaCha20Poly1305(receive_key)

  def send(self, data: bytes) -> None:
    self.sock.sendall(self.seal(data) if self.seal else data)

  def _exactly(self, size: int) -> bytes:
    data = b""
    while len(data) < size:
      chunk = self.sock.recv(size - len(data))
      if not chunk:
        raise EOFError
      data += chunk
    return data

  def _more(self) -> None:
    if self.cipher is None:
      chunk = self.sock.recv(65536)
      if not chunk:
        raise EOFError
      self.plain += chunk
      return
    length = self._exactly(2)
    sealed = self._exactly(struct.unpack("<H", length)[0] + 16)
    self.plain += self.cipher.decrypt(nonce(self.count), sealed, length)
    self.count += 1

  def message(self) -> tuple[str, dict[str, str], bytes]:
    while b"\r\n\r\n" not in self.plain:
      self._more()
    head, _, self.plain = self.plain.partition(b"\r\n\r\n")
    start, *lines = head.decode().split("\r\n")
    headers = dict(line.split(": ", 1) for line in lines)
    size = int(headers.get("Content-Length", 0))
    while len(self.plain) < size:
      self._more()
    body, self.plain = self.plain[:size], self.plain[size:]
    return start, headers, body

  def ended(self) -> bool:
    """Wait for the receiver to close this connection."""
    try:
      while self.sock.recv(65536):
        pass
    except ConnectionError:
      pass
    return True

  def close(self) -> None:
    self.sock.close()


def request(method: str, path: str, body: bytes | dict = b"", sequence: int = 1, version: str = "RTSP/1.0") -> bytes:
  if isinstance(body, dict):
    body = plistlib.dumps(body, fmt=plistlib.FMT_BINARY)
  return f"{method} {path} {version}\r\nCSeq: {sequence}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body


class Phone:
  def __init__(self, port: int, address: str = "127.0.0.1") -> None:
    self.address = address
    self.control = Wire(port, address)
    self.events: Wire | None = None
    self.sequence = 0
    self.timing = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM)
    self.timing.bind((address, 0))
    self.timing.settimeout(TIMEOUT)
    self.extra: list[Wire] = []

  def ask(self, method: str, path: str, body: bytes | dict = b"") -> tuple[int, dict[str, str], bytes]:
    self.sequence += 1
    self.control.send(request(method, path, body, self.sequence))
    return self.answer()

  def answer(self) -> tuple[int, dict[str, str], bytes]:
    start, headers, body = self.control.message()
    return int(start.split()[1]), headers, body

  def ask_plist(self, method: str, path: str, body: dict) -> dict:
    status, _, reply = self.ask(method, path, body)
    assert status == 200
    return plistlib.loads(reply, fmt=plistlib.FMT_BINARY)

  def verify(self) -> None:
    assert self.ask("POST", "/pair-verify", b"start")[2] == b"continue"
    assert self.ask("POST", "/pair-verify", b"finish")[2] == b"done"
    self.control.encrypt(TO_RECEIVER, TO_PHONE)

  def setup_session(self, **changes) -> dict:
    self.ports = self.ask_plist("SETUP", "rtsp://car/1", {"timingPort": self.timing.getsockname()[1], **changes})
    return self.ports

  def open_events(self) -> Wire:
    self.events = self.connect(self.ports["eventPort"])
    self.events.encrypt(hkdf("Events-Salt", "Events-Read-Encryption-Key"), hkdf("Events-Salt", "Events-Write-Encryption-Key"))
    return self.events

  def connect(self, port: int) -> Wire:
    self.extra.append(Wire(port, self.address))
    return self.extra[-1]

  def setup_streams(self, *entries: dict) -> list[dict]:
    return self.ask_plist("SETUP", "rtsp://car/1", {"streams": list(entries)})["streams"]

  def open_screen(self, stream_id: int = 42) -> tuple[Wire, "Screen"]:
    [reply] = self.setup_streams({"type": 110, "streamConnectionID": stream_id})
    return self.connect(reply["dataPort"]), Screen(stream_id % 2**64)

  def open_tunnel(self, seed: int = 7) -> Wire:
    [reply] = self.setup_streams({"type": 130, "seed": seed, "clientTypeUUID": TUNNEL_UUID})
    wire = self.connect(reply["dataPort"])
    wire.seal = Sealer(media(seed))
    return wire

  def event_command(self) -> dict:
    """The next command the receiver sends; answers it like a phone would."""
    assert self.events is not None
    start, headers, body = self.events.message()
    assert start == "POST /command RTSP/1.0"
    assert headers["Content-Type"] == "application/x-apple-binary-plist"
    self.events.send(f"RTSP/1.0 200 OK\r\nCSeq: {headers['CSeq']}\r\n\r\n".encode())
    return plistlib.loads(body, fmt=plistlib.FMT_BINARY)

  def close(self) -> None:
    for wire in (self.control, *self.extra):
      wire.close()
    self.timing.close()


class Screen:
  """Builds screen packets."""

  def __init__(self, stream_id: int) -> None:
    self.cipher, self.count = ChaCha20Poly1305(media(stream_id)), 0

  def video(self, *units: bytes) -> bytes:
    plain = b"".join(struct.pack(">I", len(unit)) + unit for unit in units)
    header = self.packet(0, bytes(len(plain) + 16))[:128]
    self.count += 1
    return header + self.cipher.encrypt(nonce(self.count - 1), plain, header)

  @staticmethod
  def packet(kind: int, body: bytes) -> bytes:
    return struct.pack("<IB", len(body), kind).ljust(128, b"\0") + body


class FakePairing:
  def pair_setup(self, body: bytes) -> bytes:
    if body == b"explode":
      raise RuntimeError("secret detail")
    return b"setup:" + body

  def pair_verify(self, body: bytes) -> VerifyResult:
    if body == b"finish":
      return VerifyResult(b"done", SessionKeys(SHARED, TO_RECEIVER, TO_PHONE))
    return VerifyResult(b"continue")

  def auth_setup(self, body: bytes) -> bytes:
    return b"auth:" + body


class FakeAudio:
  def __init__(self, session, context) -> None:
    self.session = session
    self.context = context
    self.calls: list[tuple] = []

  def setup(self, stream):
    self.calls.append(("setup", stream))
    if stream.get("explode"):
      raise RuntimeError("secret detail")
    if stream.get("unwanted"):
      return None
    return {"type": stream["type"], "dataPort": object() if stream.get("bad_reply") else 5000}

  def stop(self, stream_type):
    self.calls.append(("stop", stream_type))

  def set_call_active(self, active):
    self.calls.append(("call", active))

  def close(self):
    self.calls.append(("close",))


class RecordingHost(Host):
  """Remembers events, and runs an optional action inside a chosen one."""

  def __init__(self) -> None:
    self.lock = threading.Lock()
    self.log: list[tuple] = []
    self.actions = {}

  def count(self, name: str) -> int:
    return len(self.of(name))

  def of(self, name: str) -> list[tuple]:
    with self.lock:
      return [entry for entry in self.log if entry[0] == name]

  def values(self, name: str) -> list:
    return [entry[2] for entry in self.of(name)]

  def _record(self, name, session, *args):
    with self.lock:
      self.log.append((name, session, *args))
    if action := self.actions.get(name):
      action(session)


for _name in ("session_active", "events_ready", "codec_config", "video_frame", "tunnel_opened", "tunnel_data", "command", "session_closed"):
  setattr(RecordingHost, _name, lambda self, session, *args, _name=_name: self._record(_name, session, *args))
