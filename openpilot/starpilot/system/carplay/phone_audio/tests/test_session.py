import random
import socket
import sys
import threading
import time

import pytest

from openpilot.starpilot.system.carplay.phone_audio.tests.conftest import (AAC_44K, OPUS_24K, PCM_16K, SECRET, App, Phone, audio_threads, open_files, request,
                      wait_until)
from openpilot.starpilot.system.carplay.phone_audio import stream as stream_module
from openpilot.starpilot.system.carplay.phone_audio import AudioSession, InvalidSetup, StreamRefused
from openpilot.starpilot.system.carplay.phone_audio.codecs import OpusEncoder
from openpilot.starpilot.system.carplay.phone_audio.session import MAX_STREAMS
from openpilot.starpilot.system.carplay.phone_audio.stream import RECEIVE_BUFFER, _enlarge_buffer

PCM = bytes.fromhex("00010203")
PLAYED = bytes.fromhex("01000302")


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_pcm_over_loopback(make_session, app, host):
  phone = Phone(host)
  try:
    session = make_session(host=host)
    reply = session.setup(request(streamConnectionID=-5))
    assert set(reply) == {"type", "dataPort", "controlPort", "streamConnectionID"}
    assert reply["type"] == 100 and reply["streamConnectionID"] == 2**64 - 5
    assert reply["dataPort"] != reply["controlPort"]
    phone.send(reply, PCM)
    wait_until(lambda: app.audio == [PLAYED])
    info = app.events[0][1]
    assert (info.type, info.audio_type, info.sample_rate, info.channels) == (100, "default", 16000, 1)
  finally:
    phone.sock.close()


def test_opus_over_loopback(make_session, app, phone, opus):
  reply = make_session(libraries=opus).setup(request(audioFormat=OPUS_24K))
  encoder = OpusEncoder(opus, 24000)
  for _ in range(5):
    phone.send(reply, encoder.encode(bytes(960)))
  encoder.close()
  wait_until(lambda: len(app.audio) == 5)
  assert {len(pcm) for pcm in app.audio} == {1920}
  assert app.events[0][1].sample_rate == 48000


def test_aac_over_loopback(make_session, app, phone, aac, aac_units):
  reply = make_session(libraries=aac).setup(request(102, "media", AAC_44K))
  for _, unit in aac_units[44100][:5]:
    phone.send(reply, unit)
  wait_until(lambda: len(app.audio) == 5)
  assert {len(pcm) for pcm in app.audio} == {4096}


def test_aac_is_refused_without_a_decoder(session):
  with pytest.raises(StreamRefused):
    session.setup(request(102, "media", AAC_44K))


@pytest.mark.parametrize("stream_type, audio_type", [(100, "default"), (101, "media"), (102, "default"), (102, "music")])
def test_aac_elsewhere_is_discarded_even_with_a_decoder(make_session, app, phone, aac, aac_units, stream_type, audio_type):
  session = make_session(libraries=aac)
  elsewhere = session.setup(request(stream_type, audio_type, AAC_44K))
  media = session.setup(request(102, "media", AAC_44K, streamConnectionID=2))
  assert elsewhere["dataPort"] and elsewhere["controlPort"]
  for _, unit in aac_units[44100][:5]:
    phone.send(elsewhere, unit)
    phone.send(media, unit)
  wait_until(lambda: len(app.audio) == 5)
  time.sleep(0.05)
  assert {(event[1].type, event[1].audio_type) for event in app.of("play")} == {(102, "media")}
  session.teardown()
  assert {event[1].sample_rate for event in app.of("stopped")} == {None, 44100}


def test_aac_elsewhere_needs_no_decoder(session):
  assert session.setup(request(audioFormat=AAC_44K))["dataPort"]


@pytest.mark.parametrize("audio_format", [OPUS_24K, 0, 0x80000000, "16", None])
def test_unplayable_formats_are_accepted_and_discarded(session, app, phone, audio_format):
  reply = session.setup(request(audioFormat=audio_format))
  playable = session.setup(request(type=101, streamConnectionID=2))
  phone.send(reply, PCM)
  phone.send(playable, PCM)
  wait_until(lambda: app.audio)
  time.sleep(0.05)
  assert [event[1].type for event in app.of("play")] == [101]
  session.teardown(100)
  assert app.of("stopped")[0][1].sample_rate is None


def test_a_missing_connection_id_is_zero(session, app, phone):
  reply = session.setup({"type": 100, "audioFormat": PCM_16K})
  assert reply["streamConnectionID"] == 0
  phone.send(reply, PCM)
  wait_until(lambda: app.audio == [PLAYED])


def test_unlisted_audio_types_play_without_microphone_or_being_logged(make_session, app, phone, logs, opus):
  session = make_session(libraries=opus)
  reply = session.setup(request(audioType="private words", audioFormat=OPUS_24K, input=True, dataPort=phone.port))
  phone.send(reply, b"")
  encoder = OpusEncoder(opus, 24000)
  phone.send(reply, encoder.encode(bytes(960)))
  encoder.close()
  wait_until(lambda: app.audio)
  assert app.events[0][1].audio_type == "private words"
  assert app.captures == 0
  session.setup(request(audioType="private words", audioFormat=0))
  assert len(logs) == 2 and "private" not in "".join(logs)


def test_the_number_of_streams_is_limited(session, app):
  for index in range(MAX_STREAMS):
    session.setup(request(audioType=f"kind {index}"))
  with pytest.raises(StreamRefused):
    session.setup(request(audioType="one more"))
  session.setup(request(audioType="kind 0"))
  assert len(audio_threads()) == MAX_STREAMS and len(app.of("stopped")) == 1


def test_packets_with_header_flags_are_played(session, app, phone):
  reply = session.setup(request())
  plain = phone.seal(PCM)
  phone.send_raw(reply, bytes([0x91]) + plain[1:12] + bytes(4) + bytes.fromhex("bede0001") + bytes(4) + plain[12:])
  wait_until(lambda: app.audio == [PLAYED])


@pytest.mark.parametrize("packet_ms", [1, 5, 20])
def test_audio_survives_a_receiver_that_does_not_run(make_session, phone, packet_ms):
  """48 kHz stereo PCM arriving for 300 ms while the receiving thread is stuck."""
  entered, leave = threading.Event(), threading.Event()

  class Stuck(App):
    def play(self, stream, pcm):
      entered.set()
      leave.wait(5)
      super().play(stream, pcm)

  app = Stuck()
  reply = make_session(app).setup(request(audioFormat=0x8000))
  blocks = [index.to_bytes(2, "big") * (96 * packet_ms) for index in range(300 // packet_ms + 1)]
  phone.send(reply, blocks[0])
  assert entered.wait(5)
  for block in blocks[1:]:
    phone.send(reply, block)
  leave.set()
  wait_until(lambda: len(app.audio) == len(blocks))
  assert app.audio == [block[1::-1] * (96 * packet_ms) for block in blocks]


def buffer_size(sock):
  return sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)


def test_the_receive_buffer_is_enlarged(session):
  session.setup(request())
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    default = buffer_size(sock)
  granted = buffer_size(session._streams[100, "default"]._data)
  assert granted >= RECEIVE_BUFFER if sys.platform == "darwin" else granted >= default


def test_a_larger_default_buffer_is_kept():
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * RECEIVE_BUFFER)
    before = buffer_size(sock)
    _enlarge_buffer(sock)
    assert buffer_size(sock) >= before


def test_bad_packets_and_control_traffic_are_ignored(session, app, phone, logs):
  reply = session.setup(request())
  generator = random.Random(5)
  for size in (0, 1, 35, 36, 200, 9000):
    phone.send_raw(reply, generator.randbytes(size))
    phone.send_raw(reply, generator.randbytes(size), "controlPort")
  phone.send_raw(reply, phone.seal(PCM), "controlPort")
  phone.send(reply, b"odd")
  phone.send(reply, PCM)
  wait_until(lambda: app.audio == [PLAYED])
  assert len(logs) == 2  # one per kind of failure, however many packets


def test_main_and_alternate_default_streams_are_distinguishable(session, app, phone):
  main = session.setup(request(type=100, streamConnectionID=1))
  alternate = session.setup(request(type=101, streamConnectionID=2))
  phone.send(alternate, PCM)
  wait_until(lambda: len(app.audio) == 1)
  phone.send(main, PCM)
  wait_until(lambda: len(app.audio) == 2)
  assert [(event[1].type, event[1].audio_type) for event in app.events] == [(101, "default"), (100, "default")]


def test_replacement(session, app, phone):
  session.setup(request())
  phone.send(session.setup(request(streamConnectionID=2)), PCM)
  wait_until(lambda: app.audio)
  stopped, played = app.events
  assert stopped[0] == "stopped" and played[0] == "play"
  assert stopped[1] != played[1]
  assert len(audio_threads()) == 1


def test_a_refused_replacement_leaves_the_old_stream_playing(session, app, phone):
  reply = session.setup(request(102, "media"))
  with pytest.raises(StreamRefused):
    session.setup(request(102, "media", AAC_44K))
  phone.send(reply, PCM)
  wait_until(lambda: app.audio)


def test_teardown_by_type_then_all(session, app):
  session.setup(request(100, "default"))
  session.setup(request(100, "alert"))
  session.setup(request(101))
  session.setup(request(102, "media"))
  session.teardown(100)
  assert sorted(event[1].audio_type for event in app.events) == ["alert", "default"]
  session.teardown(100)
  session.teardown()
  assert sorted(event[1].type for event in app.events) == [100, 100, 101, 102]
  assert not audio_threads()


def test_no_audio_after_teardown_returns(session, app, phone):
  for _ in range(20):
    reply = session.setup(request())
    for _ in range(20):
      phone.send(reply, PCM)
    session.teardown()
    count = len(app.events)
    assert app.events[-1][0] == "stopped"
    time.sleep(0.002)
    assert len(app.events) == count


def test_calls(session, app, phone):
  session.setup(request())
  with pytest.raises(StreamRefused):
    session.setup(request(audioType="telephony"))
  with pytest.raises(StreamRefused):
    session.setup(request(audioType="telephony"))
  session.set_call_active(True)
  assert [event[0] for event in app.events] == ["stopped", "call"]
  for refused in (request(), request(type=101, audioType="alert"), request(audioFormat=0)):
    with pytest.raises(StreamRefused):
      session.setup(refused)
  session.set_call_active(False)
  session.set_call_active(False)
  assert app.of("call") == [("call", True), ("call", False)]
  phone.send(session.setup(request()), PCM)
  wait_until(lambda: app.audio)


def test_a_telephony_request_counts_even_if_the_rest_is_malformed(session, app):
  with pytest.raises(StreamRefused):
    session.setup({"type": 100, "audioType": "telephony"})
  assert app.events == [("call", True)]


def test_a_malformed_request_disturbs_nothing(session, app, phone):
  reply = session.setup(request())
  for bad in (None, {}, request(type=7), request(streamConnectionID="1")):
    with pytest.raises(InvalidSetup):
      session.setup(bad)
  phone.send(reply, PCM)
  wait_until(lambda: app.audio)


def test_a_closed_session_refuses(session, app):
  session.close()
  session.close()
  with pytest.raises(StreamRefused):
    session.setup(request())
  session.set_call_active(True)
  assert app.events == []


@pytest.mark.parametrize("address", ["", "phone.local", "300.1.1.1", "a\0b"])
def test_the_phone_address_must_be_numeric(app, address):
  with pytest.raises(ValueError):
    AudioSession(SECRET, address, app, print)


def test_an_application_that_fails_does_not_stop_playback(make_session, phone, logs):
  class Failing(App):
    def play(self, stream, pcm):
      super().play(stream, pcm)
      raise RuntimeError("secret detail")

    def stream_stopped(self, stream):
      super().stream_stopped(stream)
      raise RuntimeError("secret detail")

  app = Failing()
  session = make_session(app)
  reply = session.setup(request())
  for _ in range(3):
    phone.send(reply, PCM)
  wait_until(lambda: len(app.audio) == 3)
  session.set_call_active(True)
  assert app.of("call") == [("call", True)]
  assert len(logs) == 2 and "secret" not in "".join(logs)


def test_a_failing_log_is_harmless(make_session, app, phone):
  def log(message):
    raise OSError

  reply = make_session(log=log).setup(request())
  phone.send(reply, b"odd")
  phone.send(reply, PCM)
  wait_until(lambda: app.audio)


def test_callbacks_may_tear_down_the_session(make_session, phone):
  class Reentrant(App):
    def play(self, stream, pcm):
      super().play(stream, pcm)
      session.teardown()

    def stream_stopped(self, stream):
      super().stream_stopped(stream)
      session.close()

  app = Reentrant()
  session = make_session(app)
  replies = [session.setup(request(kind, streamConnectionID=kind)) for kind in (100, 101)]
  for reply in replies:
    phone.send(reply, PCM)
  wait_until(lambda: len(app.of("stopped")) == 2 and not audio_threads())


def test_stopping_waits_for_a_callback_in_progress_even_from_a_second_thread(make_session, phone):
  entered, leave = threading.Event(), threading.Event()

  class Slow(App):
    def play(self, stream, pcm):
      entered.set()
      leave.wait(5)
      super().play(stream, pcm)

  app = Slow()
  session = make_session(app)
  phone.send(session.setup(request()), PCM)
  assert entered.wait(5)
  finished = []
  closers = [threading.Thread(target=lambda: (session.close(), finished.append(len(app.audio)))) for _ in range(2)]
  for closer in closers:
    closer.start()
  time.sleep(0.05)
  assert finished == []
  leave.set()
  for closer in closers:
    closer.join(5)
  assert finished == [1, 1]


def test_closing_gives_up_on_an_application_that_is_stuck(make_session, phone, monkeypatch):
  monkeypatch.setattr(stream_module, "STOP_TIMEOUT", 0.1)
  entered, leave = threading.Event(), threading.Event()

  class Stuck(App):
    def play(self, stream, pcm):
      entered.set()
      leave.wait(5)

  session = make_session(Stuck())
  phone.send(session.setup(request()), PCM)
  assert entered.wait(5)
  started = time.monotonic()
  session.close()
  assert time.monotonic() - started < 2
  leave.set()


def test_close_waits_for_a_callback_that_itself_tore_down_the_session(make_session, phone):
  entered, leave = threading.Event(), threading.Event()

  class Slow(App):
    def play(self, stream, pcm):
      session.teardown()
      entered.set()
      leave.wait(5)

  session = make_session(Slow())
  phone.send(session.setup(request()), PCM)
  assert entered.wait(5)
  closer = threading.Thread(target=session.close)
  closer.start()
  closer.join(0.1)
  waited = closer.is_alive()
  leave.set()
  closer.join(5)
  assert waited and not closer.is_alive() and not audio_threads()


def test_out_of_sockets_is_a_refusal(session, monkeypatch):
  before = open_files()
  monkeypatch.setattr(session, "_bind_address", "192.0.2.1")
  with pytest.raises(StreamRefused):
    session.setup(request())
  assert open_files() == before


def test_a_thread_that_cannot_start_is_a_refusal(session, monkeypatch):
  before = open_files()

  def fail(thread):
    raise RuntimeError

  with monkeypatch.context() as patch:
    patch.setattr(threading.Thread, "start", fail)
    with pytest.raises(StreamRefused):
      session.setup(request())
  assert open_files() == before
  session.setup(request())


def test_racing_setup_teardown_calls_and_traffic(make_session, phone, opus):
  app = App()
  session = make_session(app, opus)
  failures = []
  deadline = time.monotonic() + 1.5

  def worker(seed):
    generator = random.Random(seed)
    try:
      while time.monotonic() < deadline:
        action = generator.randrange(6)
        if action < 3:
          try:
            reply = session.setup(request(generator.choice((100, 101)), audioFormat=generator.choice((PCM_16K, OPUS_24K)),
                                          input=True, dataPort=phone.port))
            phone.send_raw(reply, generator.randbytes(100))
          except StreamRefused:
            pass
        elif action == 3:
          session.teardown(generator.choice((100, 101, None)))
        elif action == 4:
          session.set_call_active(generator.random() < 0.5)
        elif app.write:
          app.write(bytes(700))
    except Exception as error:
      failures.append(error)

  threads = [threading.Thread(target=worker, args=(seed,)) for seed in range(6)]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join(20)
  assert not failures and not any(thread.is_alive() for thread in threads)
  session.close()
  assert not audio_threads()
  calls = [event[1] for event in app.of("call")]
  assert calls == [index % 2 == 0 for index in range(len(calls))]
  stopped = [event[1] for event in app.of("stopped")]
  assert len(stopped) == len(set(stopped))
  assert app.captures == app.captures_stopped


def test_a_call_starting_during_setup_leaves_no_stream(make_session, monkeypatch, app):
  """Lands the call exactly between opening the stream and installing it."""
  session = make_session()
  open_stream = session._open_stream

  def open_then_call(wanted):
    stream = open_stream(wanted)
    session.set_call_active(True)
    return stream

  monkeypatch.setattr(session, "_open_stream", open_then_call)
  before = open_files()
  with pytest.raises(StreamRefused):
    session.setup(request())
  assert open_files() == before and not audio_threads()
  assert app.events == [("call", True)]


def test_nothing_private_is_logged(make_session, app, phone, logs, opus):
  session = make_session(libraries=opus)
  reply = session.setup(request(audioFormat=OPUS_24K, streamConnectionID=987654321, input=True, dataPort=phone.port))
  phone.send_raw(reply, b"junk")
  phone.send(reply, b"")
  session.setup(request(101, audioFormat=0))
  wait_until(lambda: len(logs) >= 3)
  text = "\n".join(logs)
  for private in (SECRET.hex(), "127.0.0.1", str(phone.port), "987654321"):
    assert private not in text
