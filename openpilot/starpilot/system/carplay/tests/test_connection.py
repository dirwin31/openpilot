import socket

from openpilot.starpilot.system.carplay import connection
from openpilot.starpilot.system.carplay.phone_audio import StreamInfo
from openpilot.starpilot.system.carplay.phone_receiver.net import enable_keepalive


class Sink:
  def __init__(self):
    self.played, self.write, self.stopped = [], None, False

  def on_audio(self, *audio):
    self.played.append(audio)

  def on_audio_stopped(self, name):
    self.played.append(name)

  def open_microphone(self, write):
    self.write = write
    return self

  def stop(self):
    self.stopped = True


def test_a_stream_request_is_logged_by_its_numbers_only():
  asked = {"type": 100, "audioType": "speechRecognition", "audioFormat": 0x20000000, "input": True, "dataPort": 5000,
           "streamConnectionID": 987654321, "shk": b"key material", "Pat's iPhone": "Pat's iPhone"}
  assert connection.describe_stream(asked) == "type 100, speechRecognition, format 0x20000000, input yes, microphone port True"
  odd = connection.describe_stream({"type": "Pat", "audioType": "Pat's iPhone", "audioFormat": b"key"})
  assert odd == "type invalid, unlisted, format invalid, input no, microphone port False"
  assert connection.describe_stream({"audioType": ["Pat"]}).startswith("type none, unlisted, format none")


def test_the_log_shows_what_became_of_each_stream():
  logs, sink = [], Sink()
  audio = connection._SessionAudio.__new__(connection._SessionAudio)
  audio.sink, audio.log, audio.heard = sink, logs.append, {}
  music, silent = StreamInfo(102, "media", 44100, 2), StreamInfo(100, "Pat's iPhone", None, None)
  for _ in range(3):
    audio.play(music, bytes(4096))
  audio.stream_stopped(music)
  audio.stream_stopped(silent)
  stop = audio.open_microphone(StreamInfo(100, "speechRecognition", 48000, 1), sent := [].append)
  assert sent is not None and sink.write is not None
  sink.write(bytes(640))
  sink.write(bytes(640))
  stop()
  assert sink.stopped and len(sink.played) == 5
  assert logs == ["audio stream 102/media: first sound, 4096 bytes at 44100 Hz x2", "audio stream 102/media: ended after 3 blocks of sound",
                  "audio stream 100/unlisted: ended after 0 blocks of sound", "microphone for 100/speechRecognition: open",
                  "microphone for 100/speechRecognition: first sound, 640 bytes",
                  "microphone for 100/speechRecognition: closed after 2 blocks of sound"]


def test_a_quiet_phone_outlasts_a_30_second_hotspot_pause():
  with socket.socket() as sock:
    enable_keepalive(sock)
    if hasattr(socket, "TCP_KEEPIDLE"):
      idle, interval, count = (sock.getsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_KEEP" + name)) for name in ("IDLE", "INTVL", "CNT"))
      assert 30 < idle + interval * count <= 40
