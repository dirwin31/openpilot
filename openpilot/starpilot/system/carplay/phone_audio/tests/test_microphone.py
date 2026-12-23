import threading

import pytest

from openpilot.starpilot.system.carplay.phone_audio.tests.conftest import NO_LIBRARIES, OPUS_16K, OPUS_24K, OPUS_48K, SECRET, App, request, wait_until
from openpilot.starpilot.system.carplay.phone_audio import CodecError
from openpilot.starpilot.system.carplay.phone_audio.codecs import OpusDecoder, OpusEncoder
from openpilot.starpilot.system.carplay.phone_audio.packets import TO_PHONE, PacketOpener, stream_key
from openpilot.starpilot.system.carplay.phone_audio.tests.test_codecs import samples, strength, tone

BLOCK = bytes(640)


def microphone_request(phone, **fields):
  return request(**{"audioFormat": OPUS_16K, "input": True, "dataPort": phone.port} | fields)


@pytest.mark.parametrize("audio_format, ticks", [(OPUS_16K, 320), (OPUS_24K, 480), (OPUS_48K, 960)])
def test_packets_from_oddly_sized_blocks(make_session, app, phone, opus, audio_format, ticks):
  reply = make_session(libraries=opus).setup(microphone_request(phone, audioFormat=audio_format, streamConnectionID=-5))
  pcm = tone(16000, 16000)
  position = 0
  for size in [1, 333, 0, 639, 641, 5000] + [777] * 40:
    app.write(pcm[position:position + size])
    position += size
  position = min(position, len(pcm))
  decoder = OpusDecoder(opus)
  decoded = []
  for index in range(position // 640):
    raw, sender = phone.sock.recvfrom(65535)
    packet = PacketOpener(stream_key(SECRET, -5, TO_PHONE)).open(raw)
    assert sender[1] == reply["dataPort"]
    assert raw[0] == 0x80 and raw[1] == 100
    assert (packet.sequence, packet.timestamp, packet.ssrc) == (index, index * ticks, 0)
    assert raw[-8:] == index.to_bytes(8, "little")
    decoded.append(decoder.decode(packet.body))
  decoder.close()
  phone.assert_silent()
  assert {len(block) for block in decoded} == {1920}
  assert strength(samples(b"".join(decoded[10:30])), 48000, 1000) > 6000


def test_only_eligible_streams_open_the_microphone(make_session, app, phone, opus):
  session = make_session(libraries=opus)
  session.setup(microphone_request(phone, input=False))
  session.setup(microphone_request(phone, dataPort=0))
  session.setup(microphone_request(phone, audioType="media"))
  assert app.captures == 0
  session.setup(microphone_request(phone, audioType="speechRecognition", input=False))
  assert app.captures == 1


def test_reusing_a_connection_id_never_reuses_a_nonce(make_session, app, phone, opus):
  session = make_session(libraries=opus)
  for audio_type in ("default", "default", "speechRecognition", "default"):
    session.setup(microphone_request(phone, audioType=audio_type))
    app.write(BLOCK * 3)
  session.teardown()
  session.setup(microphone_request(phone, streamConnectionID=1))
  app.write(BLOCK * 3)
  counters = [raw[-8:] for raw in phone.drain()]
  assert len(counters) == 15 and len(set(counters)) == 15


def test_time_moves_on_across_failures(make_session, app, phone, opus, monkeypatch, logs):
  make_session(libraries=opus).setup(microphone_request(phone))
  app.write(BLOCK)
  encode = OpusEncoder.encode
  with monkeypatch.context() as patch:
    patch.setattr(OpusEncoder, "encode", lambda encoder, pcm: (_ for _ in ()).throw(CodecError("private")))
    app.write(BLOCK * 2)
  assert OpusEncoder.encode is encode

  sender = app.write.__self__
  real = sender._sock

  class Unreachable:
    def sendto(self, data, address):
      raise OSError("private")

  sender._sock = Unreachable()
  app.write(BLOCK * 3)
  sender._sock = real
  app.write(BLOCK)
  first, second = phone.receive(), phone.receive()
  assert (first.timestamp, second.timestamp) == (0, 6 * 320)
  assert (first.sequence, second.sequence) == (0, 4)
  assert len(logs) == 1 and "private" not in logs[0]


def test_sequence_and_timestamp_wrap(make_session, app, phone, opus):
  make_session(libraries=opus).setup(microphone_request(phone))
  sender = app.write.__self__
  sender._sequence, sender._timestamp = 2**16 - 1, 2**32 - 320
  app.write(BLOCK * 2)
  packets = [phone.receive(), phone.receive()]
  assert [(p.sequence, p.timestamp) for p in packets] == [(2**16 - 1, 2**32 - 320), (0, 0)]


def play_one(phone, app, reply, opus):
  encoder = OpusEncoder(opus, 16000)
  phone.send(reply, encoder.encode(BLOCK))
  encoder.close()
  wait_until(lambda: app.audio)


def test_a_microphone_that_does_not_open_leaves_playback(make_session, phone, opus, logs):
  class Mute(App):
    def open_microphone(self, stream, write):
      self.write = write
      raise RuntimeError("private")

  app = Mute()
  reply = make_session(app, opus).setup(microphone_request(phone))
  play_one(phone, app, reply, opus)
  app.write(BLOCK)
  phone.assert_silent()
  assert logs == ["100/default: no microphone (RuntimeError)"]


def test_an_encoder_that_does_not_open_leaves_playback(make_session, app, phone, opus, monkeypatch):
  def fail(*arguments):
    raise CodecError("no encoder")

  monkeypatch.setattr("openpilot.starpilot.system.carplay.phone_audio.microphone.OpusEncoder", fail)
  reply = make_session(libraries=opus).setup(microphone_request(phone))
  play_one(phone, app, reply, opus)
  assert app.captures == 0


def test_without_libopus_the_stream_still_opens(make_session, app, phone):
  assert make_session(libraries=NO_LIBRARIES).setup(microphone_request(phone))["dataPort"]
  assert app.captures == 0


@pytest.mark.parametrize("stop", [
  lambda session: session.close(),
  lambda session: session.teardown(100),
  lambda session: session.set_call_active(True),
])
def test_nothing_is_sent_after_stopping_returns(make_session, phone, opus, stop):
  """The capture thread keeps writing throughout, and stop_capture waits for it as a real one would."""

  class Capturing(App):
    def open_microphone(self, stream, write):
      self.running = threading.Event()
      self.running.set()

      def capture():
        while self.running.is_set():
          write(BLOCK)

      thread = threading.Thread(target=capture)
      thread.start()

      def stop_capture():
        self.running.clear()
        thread.join(5)
        assert not thread.is_alive()
        self.captures_stopped += 1
        write(BLOCK)

      return stop_capture

  for _ in range(10):
    app = Capturing()
    session = make_session(app, opus)
    session.setup(microphone_request(phone))
    phone.receive_raw()
    stop(session)
    assert app.captures_stopped == 1
    phone.drain()
    phone.assert_silent()


def test_stream_closed_while_the_microphone_is_opening(make_session, phone, opus):
  class Slow(App):
    def open_microphone(self, stream, write):
      session.teardown()
      write(BLOCK)
      return super().open_microphone(stream, write)

  app = Slow()
  session = make_session(app, opus)
  session.setup(microphone_request(phone))
  assert (app.captures, app.captures_stopped) == (1, 1)
  phone.assert_silent()


def test_audio_flows_both_ways_at_once(make_session, app, phone, opus):
  reply = make_session(libraries=opus).setup(microphone_request(phone))
  encoder = OpusEncoder(opus, 16000)
  for _ in range(50):
    phone.send(reply, encoder.encode(BLOCK))
    app.write(BLOCK)
  encoder.close()
  assert [phone.receive().sequence for _ in range(50)] == list(range(50))
  wait_until(lambda: len(app.audio) == 50)
