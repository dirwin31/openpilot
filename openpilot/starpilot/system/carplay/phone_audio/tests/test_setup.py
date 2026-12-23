import pytest

from openpilot.starpilot.system.carplay.phone_audio.tests.conftest import AAC_44K, AAC_48K, OPUS_16K, OPUS_48K, PCM_16K, request
from openpilot.starpilot.system.carplay.phone_audio import InvalidSetup
from openpilot.starpilot.system.carplay.phone_audio.setup import log_name, parse_request


@pytest.mark.parametrize("bit, codec, clock, output_rate, channels", [
  (0x10, "pcm", 16000, 16000, 1), (0x20, "pcm", 16000, 16000, 2),
  (0x400, "pcm", 44100, 44100, 1), (0x800, "pcm", 44100, 44100, 2),
  (0x4000, "pcm", 48000, 48000, 1), (0x8000, "pcm", 48000, 48000, 2),
  (0x400000, "aac", 44100, 44100, 2), (0x800000, "aac", 48000, 48000, 2),
  (0x10000000, "opus", 16000, 48000, 1), (0x20000000, "opus", 24000, 48000, 1), (0x40000000, "opus", 48000, 48000, 1),
])
def test_formats(bit, codec, clock, output_rate, channels):
  found = parse_request(request(type=102, audioType="media", audioFormat=bit)).format
  assert found is not None
  assert (found.codec.value, found.rtp_clock, found.output_rate, found.channels) == (codec, clock, output_rate, channels)


@pytest.mark.parametrize("bad", [
  None, [], "type",
  request(type=99), request(type=103), request(type="100"), request(type=True), request(type=100.0), request(type=None),
  request(audioType="x" * 65), request(audioType=None), request(audioType=b"media"), request(audioType=["media"]),
  request(streamConnectionID=2**64), request(streamConnectionID=-(2**63) - 1), request(streamConnectionID="1"),
  request(streamConnectionID=False), request(streamConnectionID=None),
  {"audioFormat": 16},
])
def test_malformed_requests(bad):
  with pytest.raises(InvalidSetup):
    parse_request(bad)


def test_missing_audio_type_is_default():
  wanted = request()
  del wanted["audioType"]
  assert parse_request(wanted).audio_type == "default"


@pytest.mark.parametrize("unknown", [0, 1, 0x30, 0x80000000, 2**64, -1, True, "16", 16.0, None, b"16", [16], {}])
def test_unknown_or_badly_typed_formats_are_not_an_error(unknown):
  assert parse_request(request(audioFormat=unknown)).format is None


def test_type_alone_is_enough():
  wanted = parse_request({"type": 100})
  assert (wanted.audio_type, wanted.format, wanted.connection_id, wanted.microphone_port) == ("default", None, 0, None)


@pytest.mark.parametrize("text", ["music", "Default", "", "ü", "two\nlines", "x" * 64])
def test_unlisted_audio_types_are_kept_but_never_get_the_microphone(text):
  wanted = parse_request(request(audioType=text, audioFormat=OPUS_16K, input=True, dataPort=5000))
  assert wanted.audio_type == text and wanted.format is not None
  assert wanted.microphone_port is None
  assert log_name(wanted) == "100/unlisted"


@pytest.mark.parametrize("audio_format", [AAC_44K, AAC_48K])
@pytest.mark.parametrize("stream_type, audio_type", [
  (100, "default"), (100, "media"), (101, "media"), (102, "default"), (102, "alert"), (102, "Media"), (102, "music"),
])
def test_aac_elsewhere_than_buffered_media_counts_as_unknown(stream_type, audio_type, audio_format):
  assert parse_request(request(type=stream_type, audioType=audio_type, audioFormat=audio_format)).format is None


def microphone(**fields):
  return parse_request(request(**{"audioFormat": OPUS_16K, "dataPort": 5000, "input": True} | fields)).microphone_port


@pytest.mark.parametrize("value", [True, 1, "1", "true", "TRUE", " yes "])
def test_input_spellings_that_ask_for_the_microphone(value):
  assert microphone(input=value) == 5000


@pytest.mark.parametrize("value", [False, 0, "0", "false", "no", "", None, 2, 1.0, b"true", []])
def test_input_values_that_do_not(value):
  assert microphone(input=value) is None


def test_who_gets_the_microphone():
  assert microphone(audioType="compatibility") == 5000
  assert microphone(audioType="speechRecognition", input=False) == 5000
  assert microphone(audioType="speechRecognition", audioFormat=OPUS_48K) == 5000
  assert microphone(audioType="media") is None
  assert microphone(audioType="alert") is None
  assert microphone(type=101) is None
  assert microphone(type=102, audioType="speechRecognition") is None
  assert microphone(audioFormat=PCM_16K) is None
  assert microphone(audioFormat=0) is None


@pytest.mark.parametrize("port", [0, -1, 65536, "5000", True, None])
def test_a_bad_microphone_port_costs_only_the_microphone(port):
  assert microphone(dataPort=port) is None
