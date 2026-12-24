import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest


from openpilot.starpilot.system.carplay.connection import codec_libraries
from openpilot.starpilot.system.carplay.phone_audio import AudioSession, CodecError, CodecLibraries
from openpilot.starpilot.system.carplay.phone_audio.codecs import AacDecoder, OpusDecoder
from openpilot.starpilot.system.carplay.phone_audio.packets import FROM_PHONE, TO_PHONE, PacketOpener, PacketSealer, RtpPacket, stream_key

SECRET = bytes(range(32))
AVCODEC = os.environ.get("TEST_AVCODEC", "/opt/homebrew/lib/libavcodec.dylib" if sys.platform == "darwin" else codec_libraries().avcodec)
OPUS = os.environ.get("TEST_OPUS", "/opt/homebrew/lib/libopus.dylib" if sys.platform == "darwin" else "libopus.so.0")
LIBRARIES = CodecLibraries(AVCODEC, OPUS, allow_other_avcodec=True)
NO_LIBRARIES = CodecLibraries("/nonexistent/avcodec", "/nonexistent/opus")

PCM_16K, AAC_44K, AAC_48K = 0x10, 0x400000, 0x800000
OPUS_16K, OPUS_24K, OPUS_48K = 0x10000000, 0x20000000, 0x40000000


def request(type=100, audioType="default", audioFormat=PCM_16K, streamConnectionID=1, **extra):  # noqa: A002 - the names the phone uses
  return dict(type=type, audioType=audioType, audioFormat=audioFormat, streamConnectionID=streamConnectionID, **extra)


def wait_until(condition, timeout=5.0):
  deadline = time.monotonic() + timeout
  while not condition():
    assert time.monotonic() < deadline, "timed out"
    time.sleep(0.002)


def open_files():
  return len(os.listdir("/dev/fd"))


def audio_threads():
  return [thread for thread in threading.enumerate() if thread.name.startswith("phone-audio")]


class App:
  """Records everything the session tells it, in order."""

  def __init__(self):
    self.events = []
    self.write = lambda pcm: None
    self.captures = 0
    self.captures_stopped = 0

  def play(self, stream, pcm):
    self.events.append(("play", stream, pcm))

  def stream_stopped(self, stream):
    self.events.append(("stopped", stream))

  def call_changed(self, active):
    self.events.append(("call", active))

  def open_microphone(self, stream, write):
    self.captures += 1
    self.write = write
    return self.stop_capture

  def stop_capture(self):
    self.captures_stopped += 1

  def of(self, kind):
    return [event for event in list(self.events) if event[0] == kind]

  @property
  def audio(self):
    return [event[2] for event in self.of("play")]


class Phone:
  """The other end: sends audio to the ports in a setup reply and receives microphone packets."""

  def __init__(self, host="127.0.0.1"):
    self.host = host
    self.sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
    self.sock.bind((host, 0))
    self.sock.settimeout(5)
    self.port = self.sock.getsockname()[1]
    self.sealers = {}
    self.sequence = 0

  def seal(self, body, connection_id=1):
    if connection_id not in self.sealers:
      self.sealers[connection_id] = PacketSealer(stream_key(SECRET, connection_id, FROM_PHONE))
    self.sequence += 1
    return self.sealers[connection_id].seal(RtpPacket(96, self.sequence, self.sequence * 320, 1, body))

  def send(self, reply, body):
    self.send_raw(reply, self.seal(body, reply["streamConnectionID"]))

  def send_raw(self, reply, datagram, port="dataPort"):
    self.sock.sendto(datagram, (self.host, reply[port]))

  def receive_raw(self):
    return self.sock.recv(65535)

  def receive(self, connection_id=1):
    return PacketOpener(stream_key(SECRET, connection_id, TO_PHONE)).open(self.receive_raw())

  def assert_silent(self):
    self.sock.settimeout(0.1)
    with pytest.raises(TimeoutError):
      self.sock.recv(65535)
    self.sock.settimeout(5)

  def drain(self):
    packets = []
    self.sock.settimeout(0.1)
    try:
      while True:
        packets.append(self.receive_raw())
    except TimeoutError:
      return packets
    finally:
      self.sock.settimeout(5)


@pytest.fixture
def phone():
  phone = Phone()
  yield phone
  phone.sock.close()


@pytest.fixture
def app():
  return App()


@pytest.fixture
def logs():
  return []


@pytest.fixture
def make_session(app, logs):
  """Sessions that must leave no thread or file behind."""
  sessions = []
  before = open_files()

  def make(application=app, libraries=NO_LIBRARIES, host="127.0.0.1", log=logs.append):
    session = AudioSession(SECRET, host, application, log, libraries, bind_address=host)
    sessions.append(session)
    return session

  yield make
  for session in sessions:
    session.close()
  wait_until(lambda: not audio_threads())
  assert open_files() == before


@pytest.fixture
def session(make_session):
  return make_session()


@pytest.fixture
def opus():
  try:
    OpusDecoder(LIBRARIES).close()
  except CodecError:
    raise pytest.skip.Exception("libopus is not available") from None
  return LIBRARIES


@pytest.fixture
def aac():
  try:
    AacDecoder(LIBRARIES, 44100).close()
  except CodecError:
    raise pytest.skip.Exception("libavcodec is not available") from None
  return LIBRARIES


def split_adts(stream):
  units = []
  while stream:
    size = int.from_bytes(stream[3:6], "big") >> 5 & 0x1FFF
    units.append((stream[:7], stream[7:size]))
    stream = stream[size:]
  return units


@pytest.fixture(scope="session")
def aac_units():
  """(ADTS header, raw access unit) pairs of a stereo tone: 1 kHz left, 3 kHz right."""
  if not shutil.which("ffmpeg"):
    raise pytest.skip.Exception("ffmpeg is not available") from None

  def encode(rate):
    source = f"aevalsrc=0.5*sin(2*PI*1000*t)|0.5*sin(2*PI*3000*t):s={rate}:d=0.5"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-c:a", "aac", "-b:a", "160k", "-f", "adts", "-"]
    result = subprocess.run(command, capture_output=True)
    if b"'lavfi'" in result.stderr:
      raise pytest.skip.Exception("this ffmpeg build has no tone generator") from None
    result.check_returncode()
    return split_adts(result.stdout)

  return {rate: encode(rate) for rate in (44100, 48000)}
