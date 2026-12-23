"""A simulated phone written from the spec alone. It borrows only the config types."""
import struct
import threading
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

from openpilot.starpilot.system.carplay.phone_iap2 import Accessory, HandoffConfig, Receiver, WifiNetwork

HELLO = b"\xff\x55\x02\x00\xee\x10"
SYN, ACK, EAK, RST = 0x80, 0x40, 0x20, 0x10
CHALLENGE = bytes(range(32))
PASSPHRASE = "correct horse battery"
ADDRESS = "192.168.77.1"
SUBSCRIPTIONS = [0x5000, 0x5200, 0xAE00, 0x4157, 0x4154]


class FakeSigner:
  def __init__(self, certificate=b"certificate" * 90):
    self.key = ec.generate_private_key(ec.SECP256R1())
    self.public = certificate
    self.signatures = 0

  def certificate(self):
    return self.public

  def sign(self, digest):
    self.signatures += 1
    return self.key.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256())))


def make_config(signer=None):
  return HandoffConfig(
    Accessory("Car", "Model", "Maker", "S1", "1.0", "1", b"\x02\x00\x00\xaa\xbb\xcc"),
    WifiNetwork("CarNet", PASSPHRASE, 36, b"\x02\x00\x00\x11\x22\x33"),
    Receiver(ADDRESS, 7000, "02:00:00:11:22:33", bytes(range(32))),
    signer or FakeSigner(),
  )


def seal(block):
  return block + bytes([(256 - sum(block) % 256) % 256])


def packet(control, seq, ack=0, session=0, payload=b""):
  size = 9 + (len(payload) + 1 if payload else 0)
  return seal(b"\xff\x5a" + struct.pack(">HBBBB", size, control, seq, ack, session)) + (seal(payload) if payload else b"")


def syn_payload(window=4, size=2048, rto=400, ack=50, retries=30, cumulative=2, sessions=((1, 0, 2),)):
  return struct.pack(">BBHHHBB", 1, window, size, rto, ack, retries, cumulative) + b"".join(map(bytes, sessions))


def split_frames(data):
  """Strict: every byte we were sent must belong to a valid hello or packet."""
  found = []
  while data:
    if data[:6] == HELLO:
      found.append(HELLO)
      data = data[6:]
      continue
    assert data[:2] == b"\xff\x5a"
    size, control, seq, ack, session = struct.unpack(">HBBBB", data[2:8])
    assert sum(data[:9]) % 256 == 0 and size != 10 and len(data) >= size
    body = data[9:size]
    assert sum(body) % 256 == 0
    found.append((control, seq, ack, session, body[:-1]))
    data = data[size:]
  return found


def whole(data):
  while data:
    if len(data) < 6:
      return False
    size = 6 if data[:6] == HELLO else int.from_bytes(data[2:4], "big")
    if len(data) < size:
      return False
    data = data[size:]
  return True


def param(ident, value=b""):
  return struct.pack(">HH", len(value) + 4, ident) + value


def message(ident, body=b""):
  return struct.pack(">HHH", 0x4040, len(body) + 6, ident) + body


def params(body):
  result = {}
  while body:
    size, ident = struct.unpack(">HH", body[:4])
    assert 4 <= size <= len(body) and ident not in result
    result[ident] = body[4:size]
    body = body[size:]
  return result


class PhoneLink:
  """Link peer. Over Bluetooth it repairs loss; in a tunnel it only checks and counts."""

  def __init__(self, tunnel=False, first=250, **terms):
    self.tunnel = tunnel
    if tunnel:
      terms = {"rto": 0, "ack": 0, "retries": 0, "cumulative": 0} | terms
    self.terms = syn_payload(**terms)
    self.first = self.seq = first
    self.last_in: int | None = None
    self.open = False
    self.reset = False
    self.next_opening = 0.0
    self.queue = []
    self.flying = {}
    self.ahead = {}
    self.want_ack = False
    self.missing = b""

  def send(self, data, size=500):
    self.queue += [data[i:i + size] for i in range(0, len(data), size)]

  def receive(self, data, now):
    out = b""
    for item in split_frames(data):
      if item == HELLO:
        continue
      control, seq, ack, session, body = item
      if control & RST:
        self.reset = True
      elif control & SYN:
        if not self.open:
          self.last_in = seq
        if control & ACK and ack == self.first:
          self.open = True
        self.want_ack = True
      else:
        if ack == self.first and self.last_in is not None:
          self.open = True
        for sent in list(self.flying):
          if (ack - sent) % 256 < 64:
            del self.flying[sent]
        if control & EAK:
          for sent in body:
            if sent in self.flying:
              self.flying[sent][1] = now
        elif body and self.open:
          out += self.take(seq, session, body)
    return out

  def take(self, seq, session, body):
    assert session == 1 and self.last_in is not None
    self.want_ack = not self.tunnel
    offset = (seq - self.last_in) % 256
    assert offset == 1 or not self.tunnel
    if not 1 <= offset <= 4:
      return b""
    self.ahead[seq] = body
    out = b""
    while (following := (self.last_in + 1) % 256) in self.ahead:
      out += self.ahead.pop(following)
      self.last_in = following
    self.missing = bytes((self.last_in + 1 + i) % 256 for i in range(offset - 1)) if self.ahead else b""
    return out

  def poll(self, now):
    frames = []
    if not self.open and (now >= self.next_opening or self.want_ack):
      self.next_opening = now + 0.3
      frames.append(HELLO)
      if self.last_in is not None:
        frames.append(packet(SYN | ACK, self.first, self.last_in, 0, self.terms))
        self.want_ack = False
    if not self.open:
      return frames
    if self.missing:
      frames.append(packet(EAK | ACK, self.seq, self.last_in, 0, self.missing))
      self.missing = b""
    if self.want_ack:
      frames.append(packet(ACK, self.seq, self.last_in))
      self.want_ack = False
    for seq, entry in self.flying.items():
      if now >= entry[1]:
        entry[1] = now + 0.3
        frames.append(packet(ACK, seq, self.last_in, 1, entry[0]))
    while self.queue and (self.tunnel or len(self.flying) < 4):
      self.seq = (self.seq + 1) % 256
      body = self.queue.pop(0)
      if not self.tunnel:
        self.flying[self.seq] = [body, now + 0.3]
      frames.append(packet(ACK, self.seq, self.last_in, 1, body))
    return frames


class PhoneApp:
  """Phone side of the conversation, checking what it is told."""

  def __init__(self, signer, tunnel=False, reject=b"", **terms):
    self.link = PhoneLink(tunnel, **terms)
    self.signer = signer
    self.reject = reject
    self.buffer = b""
    self.log = []
    self.begun = False

  def say(self, ident, body=b""):
    self.link.send(message(ident, body))

  def feed(self, data, now):
    self.buffer += self.link.receive(data, now)
    if self.link.open and not self.begun:
      self.begun = True
      self.say(0xAA00)
    while len(self.buffer) >= 6:
      magic, size, ident = struct.unpack(">HHH", self.buffer[:6])
      assert magic == 0x4040
      if len(self.buffer) < size:
        break
      body, self.buffer = params(self.buffer[6:size]), self.buffer[size:]
      self.log.append((ident, body))
      self.on_message(ident, body)

  def on_message(self, ident, body):
    if ident == 0xAA01:
      assert body == {0: self.signer.public}
      self.say(0xAA02, param(0, CHALLENGE))
    elif ident == 0xAA03:
      self.signer.key.public_key().verify(body[0], CHALLENGE, ec.ECDSA(Prehashed(hashes.SHA256())))
      self.say(0xAA05)
      self.say(0x1D00)
    elif ident == 0x1D01 and self.reject:
      self.say(0x1D03, self.reject)
      self.reject = b""
    elif ident == 0x1D01:
      self.say(0x1D02)
      self.say(0x4E0D, param(0, b"\x01"))
      self.say(0x5702)
      self.say(0x4E0E)
      self.say(0x4300)
      self.say(0x5001, param(0, param(1, b"Song\0")))

  def ids(self):
    return [ident for ident, _ in self.log]


class SocketPhone(threading.Thread):
  """Drives a PhoneApp over a socket until its peer closes, then closes too."""

  def __init__(self, sock, app):
    super().__init__(daemon=True)
    self.sock, self.app = sock, app
    self.error = None

  def run(self):
    try:
      self.sock.settimeout(0.005)
      pending = b""
      while True:
        try:
          for frame in self.app.link.poll(time.monotonic()):
            self.sock.sendall(frame)
        except BrokenPipeError:
          pass  # read what is left
        try:
          data = self.sock.recv(65536)
        except TimeoutError:
          continue
        if not data:
          return
        pending += data
        if whole(pending):
          self.app.feed(pending, time.monotonic())
          pending = b""
    except Exception as error:
      self.error = error
    finally:
      self.sock.close()
