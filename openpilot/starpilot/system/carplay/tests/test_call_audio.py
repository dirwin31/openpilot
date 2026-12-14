import math
import plistlib
import socket
import struct
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from openpilot.starpilot.system.carplay.airplay.crypto import hkdf
from openpilot.starpilot.system.carplay.airplay.info import ReceiverConfig, info_plist
from openpilot.starpilot.system.carplay.airplay.opus import OpusDecoder, OpusEncoder, clock_rate
from openpilot.starpilot.system.carplay.airplay.session import (AirPlaySession, MicrophoneUplink, Request, open_audio_packet,
                                                                seal_audio_packet)
from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner

OPUS_48K = 0x40000000


def opus_or_skip():
  try:
    return OpusEncoder(16000), OpusDecoder(48000, 1)
  except (OSError, RuntimeError):
    pytest.skip("libopus is not installed")


def tone(samples: int, rate: int = 16000) -> bytes:
  return struct.pack(f"<{samples}h", *(int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(samples)))


class FakeFeed:
  def __init__(self, send):
    self.send, self.stopped = send, False

  def stop(self):
    self.stopped = True


def make_session():
  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.lock, runner.trace, runner.speaking, runner.audio_routes = threading.Lock(), None, False, {}
  runner.ctx = Mock()
  runner.ctx.settings.return_value.audio = 'music'
  session = AirPlaySession.__new__(AirPlaySession)
  session.cfg = ReceiverConfig("StarPilot", "device", "radio", 1280, 720, disable_audio=False)
  session.in_call, session.sink, session.log = False, runner, Mock()
  session.audio = {(102, 'media'): Mock(audio_type='media')}
  session.screen, session.closed = Mock(), threading.Event()
  runner.session = session
  return session


def modes(session, states):
  body = plistlib.dumps({'type': 'modesChanged', 'params': {'appStates': states}})
  session._command(Request('POST', '/command', 'RTSP/1.0', {}, body))


def test_music_receiver_offers_call_and_siri_audio_with_opus_input():
  session = make_session()
  info = info_plist(session.cfg)
  inputs = {x['audioType']: x.get('audioInputFormats', 0) for x in info['audioFormats'] if x['type'] == 100}
  assert all(inputs[name] & 0x40000000 for name in ('default', 'telephony', 'speechRecognition'))
  assert inputs['compatibility'] and not inputs['compatibility'] & 0x70000000
  assert {'telephony', 'speechRecognition'} <= {x.get('audioType') for x in info['audioLatencies']}
  assert any(x['type'] == 102 and x['audioOutputFormats'] & 0x400000 for x in info['audioFormats'])


def test_unknown_format_is_accepted_and_dropped():
  session = make_session()
  session.audio, session.host, session.pair_verify = {}, '127.0.0.1', SimpleNamespace(shared=bytes(32))
  entry = session._setup_audio(100, {'audioType': 'default', 'audioFormat': 1, 'streamConnectionID': 1})
  try:
    assert entry['dataPort'] and entry['controlPort']
    assert session.audio[100, 'default'].decoder.decode(b'opus') is None
    assert session.audio[100, 'default'].uplink is None
  finally:
    for stream in session.audio.values():
      stream.close()


def test_opus_round_trip_from_the_16_khz_microphone_to_48_khz_playback():
  encoder, decoder = opus_or_skip()
  packet = encoder.encode(tone(320))
  assert packet and len(packet) < 400
  assert len(decoder.decode(packet)) == 960 * 2
  assert encoder.encode(tone(319)) is None
  assert decoder.decode(b'') is None
  assert [clock_rate(bits) for bits in (0x40000000, 0x20000000, 0x10000000, 0)] == [48000, 24000, 16000, 48000]


def test_microphone_packet_opens_like_the_phones_own_audio():
  key, body = bytes(range(32)), b'opus frame'
  packet = seal_audio_packet(key, 100, 7, 960, 3, body)
  assert packet[:2] == bytes([0x80, 100]) and struct.unpack('>HII', packet[2:12]) == (7, 960, 0)
  assert packet[-8:] == struct.pack('<Q', 3)
  decoder = Mock()
  assert open_audio_packet(key, packet, decoder) == decoder.decode.return_value
  decoder.decode.assert_called_once_with(body)


def test_siri_stream_plays_opus_and_sends_the_microphone_to_the_phone():
  _, decoder = opus_or_skip()
  phone = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  phone.bind(('127.0.0.1', 0))
  phone.settimeout(2)
  feeds = []
  session = make_session()
  session.sink.open_microphone = lambda send: feeds.append(FakeFeed(send)) or feeds[-1]
  session.audio, session.host, session.peer = {}, '127.0.0.1', '127.0.0.1'
  session.pair_verify = SimpleNamespace(shared=bytes(32))
  stream = {'audioType': 'speechRecognition', 'audioFormat': OPUS_48K, 'input': True, 'streamConnectionID': -5,
            'dataPort': phone.getsockname()[1]}
  try:
    entry = session._setup_audio(100, stream)
    audio = session.audio[100, 'speechRecognition']
    assert entry['dataPort'] == audio.port and isinstance(audio.decoder, OpusDecoder) and audio.rate == 48000
    feeds[0].send(tone(800))  # one 50 ms micd block: two 20 ms frames, 10 ms left for the next block
    salt = f'DataStream-Salt{(-5) & 0xFFFFFFFFFFFFFFFF}'.encode()
    key = hkdf(bytes(32), salt, b'DataStream-Input-Encryption-Key')
    packets = [phone.recv(2048) for _ in range(2)]
    assert [struct.unpack('>HI', p[2:8]) for p in packets] == [(0, 0), (1, 960)]
    assert all(len(open_audio_packet(key, p, decoder)) == 960 * 2 for p in packets)
    assert open_audio_packet(hkdf(bytes(32), salt, b'DataStream-Output-Encryption-Key'), packets[0], decoder) is None
    session._teardown(Request('TEARDOWN', '/', 'RTSP/1.0', {}, plistlib.dumps({'streams': [{'type': 100}]})))
    assert feeds[0].stopped and not session.audio
    with pytest.raises(OSError):
      feeds[0].send(tone(800))
  finally:
    phone.close()
    for audio in session.audio.values():
      audio.close()


def test_only_streams_that_listen_get_the_microphone():
  opus_or_skip()
  session = make_session()
  session.sink.open_microphone = Mock()
  session.audio, session.host, session.peer = {}, '127.0.0.1', '127.0.0.1'
  session.pair_verify = SimpleNamespace(shared=bytes(32))
  try:
    session._setup_audio(100, {'audioType': 'alert', 'audioFormat': OPUS_48K, 'streamConnectionID': 2, 'dataPort': 5000})
    session._setup_audio(100, {'audioType': 'default', 'audioFormat': OPUS_48K, 'input': False, 'streamConnectionID': 3,
                               'dataPort': 5001})
    assert isinstance(session.audio[100, 'alert'].decoder, OpusDecoder)
    assert session._setup_audio(100, {'audioType': 'telephony', 'audioFormat': OPUS_48K, 'input': True,
                                      'streamConnectionID': 4, 'dataPort': 5002}) is None
    session.sink.open_microphone.assert_not_called()
    assert not session.audio  # the call stays on the phone; every comma stream closes
  finally:
    for audio in session.audio.values():
      audio.close()


def test_uplink_counts_frames_on_the_negotiated_clock_and_stops_its_feed():
  encoder, _ = opus_or_skip()
  feed = Mock()
  uplink = MicrophoneUplink(bytes(32), ('127.0.0.1', 9), 'speechRecognition', 0x20000000, lambda send: feed, Mock(),
                            encoder=encoder)
  uplink.sock = Mock()
  uplink.write(tone(1000))
  assert uplink.sock.sendto.call_count == 3 and uplink.timestamp == 3 * 480 and len(uplink.pending) == 40 * 2
  uplink.close()
  feed.stop.assert_called_once()


def test_call_releases_music_once_and_leaves_video_connected():
  session = make_session()
  stream = session.audio[102, 'media']
  output = session.sink.ctx.audio
  for _ in range(2):
    modes(session, [{'appStateID': 2, 'entity': 1}])
  modes(session, [{'appStateID': 1, 'entity': 0}])
  stream.close.assert_called_once()
  assert not session.audio
  session._on_audio('media', 44100, 2, b'late')
  output.write.assert_not_called()
  assert session._setup_audio(102, {'audioType': 'media', 'audioFormat': 4194304}) is None
  output.request.assert_called_once_with(False)
  modes(session, [{'appStateID': 2, 'entity': 0}])
  assert output.request.call_args_list == [call(False), call(True)]
  session.screen.close.assert_not_called()
  assert not session.closed.is_set()


def test_telephony_setup_before_call_state_and_setting_change():
  session = make_session()
  assert session._setup_audio(100, {'audioType': 'telephony', 'audioFormat': 1073741824}) is None
  session.sink.ctx.settings.return_value.audio = 'off'
  modes(session, [{'appStateID': 2, 'entity': 0}])
  assert session.sink.ctx.audio.request.call_args_list == [call(False), call(False)]
  session.sink.session = SimpleNamespace()
  session._call_state(True)
  assert session.sink.ctx.audio.request.call_count == 2


def test_aac_payload_is_authenticated_before_decoding_without_byte_swapping():
  decoder = Mock()
  key, nonce, header = bytes(32), bytes(8), bytes(12)
  sealed = ChaCha20Poly1305(key).encrypt(bytes(12), b'abcde', header[4:])
  assert open_audio_packet(key, header + sealed + nonce, decoder) == decoder.decode.return_value
  assert open_audio_packet(key, header + sealed + bytes([1]) * 8, decoder) is None
  decoder.decode.assert_called_once_with(b'abcde')
