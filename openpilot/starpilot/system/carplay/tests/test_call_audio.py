import plistlib
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from openpilot.starpilot.system.carplay.airplay.info import ReceiverConfig, info_plist
from openpilot.starpilot.system.carplay.airplay.session import AirPlaySession, Request, open_audio_packet
from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner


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


def test_unplayable_siri_stream_is_accepted_and_dropped():
  session = make_session()
  session.audio, session.host, session.pair_verify = {}, '127.0.0.1', SimpleNamespace(shared=bytes(32))
  entry = session._setup_audio(100, {'audioType': 'speechRecognition', 'audioFormat': 1073741824, 'input': 'True',
                                     'streamConnectionID': 1})
  try:
    assert entry['dataPort'] and entry['controlPort']
    assert session.audio[100, 'speechRecognition'].decoder.decode(b'opus') is None
  finally:
    for stream in session.audio.values():
      stream.close()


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
