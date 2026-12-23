"""Validation of the phone's stream setup requests."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

MAIN = 100
ALTERNATE = 101
BUFFERED = 102
AUDIO_TYPES = ("default", "media", "alert", "telephony", "speechRecognition", "compatibility")
MAX_AUDIO_TYPE_LENGTH = 64


class StreamRefused(Exception):
  """The stream must not be opened. The message is fixed text and safe to log."""


class InvalidSetup(StreamRefused):
  """The request itself is malformed."""


class Codec(Enum):
  PCM = "pcm"
  AAC = "aac"
  OPUS = "opus"


@dataclass(frozen=True)
class AudioFormat:
  codec: Codec
  rtp_clock: int
  channels: int

  @property
  def output_rate(self) -> int:
    return 48000 if self.codec is Codec.OPUS else self.rtp_clock


FORMATS = {
  0x10: AudioFormat(Codec.PCM, 16000, 1),
  0x20: AudioFormat(Codec.PCM, 16000, 2),
  0x400: AudioFormat(Codec.PCM, 44100, 1),
  0x800: AudioFormat(Codec.PCM, 44100, 2),
  0x4000: AudioFormat(Codec.PCM, 48000, 1),
  0x8000: AudioFormat(Codec.PCM, 48000, 2),
  0x400000: AudioFormat(Codec.AAC, 44100, 2),
  0x800000: AudioFormat(Codec.AAC, 48000, 2),
  0x10000000: AudioFormat(Codec.OPUS, 16000, 1),
  0x20000000: AudioFormat(Codec.OPUS, 24000, 1),
  0x40000000: AudioFormat(Codec.OPUS, 48000, 1),
}


@dataclass(frozen=True, eq=False)
class StreamInfo:
  """Identifies one stream to the application; compared by identity, because a replacement has the same type and audio type."""

  type: int
  audio_type: str  # the phone's own text, which may be none of AUDIO_TYPES
  sample_rate: int | None  # None when the format is unplayable and the audio is being discarded
  channels: int | None


@dataclass(frozen=True)
class StreamRequest:
  type: int
  audio_type: str
  format: AudioFormat | None  # None for a format we do not play here
  connection_id: int
  microphone_port: int | None  # None when this stream may not send microphone audio


def log_name(stream: StreamInfo | StreamRequest) -> str:
  """How to refer to a stream in the log, where text chosen by the phone must not appear."""
  return f"{stream.type}/{stream.audio_type if stream.audio_type in AUDIO_TYPES else 'unlisted'}"


def _integer(request: Mapping, name: str, low: int, high: int) -> int:
  value = request.get(name)
  if type(value) is not int or not low <= value <= high:  # an exact check, because bool is an int
    raise InvalidSetup(f"{name} is missing or invalid")
  return value


def parse_purpose(request: object) -> tuple[int, str]:
  """The stream's type and audio type: enough to recognize a call before judging the rest."""
  if not isinstance(request, Mapping):
    raise InvalidSetup("request is not a dictionary")
  stream_type = _integer(request, "type", MAIN, BUFFERED)
  audio_type = request.get("audioType", "default")
  if not isinstance(audio_type, str) or len(audio_type) > MAX_AUDIO_TYPE_LENGTH:
    raise InvalidSetup("audioType is invalid")
  return stream_type, audio_type


def parse_request(request: Mapping) -> StreamRequest:
  stream_type, audio_type = parse_purpose(request)
  format_bits = request.get("audioFormat")
  audio_format = FORMATS.get(format_bits) if type(format_bits) is int else None
  # A malformed ID is still refused: any guess at it would give the wrong key.
  connection_id = _integer(request, "streamConnectionID", -(2**63), 2**64 - 1) if "streamConnectionID" in request else 0
  if audio_format and audio_format.codec is Codec.AAC and (stream_type, audio_type) != (BUFFERED, "media"):
    audio_format = None
  return StreamRequest(stream_type, audio_type, audio_format, connection_id,
                       _microphone_port(request, stream_type, audio_type, audio_format))


def _microphone_port(request: Mapping, stream_type: int, audio_type: str, audio_format: AudioFormat | None) -> int | None:
  """Bad microphone fields cost the stream its microphone, never its playback."""
  if stream_type != MAIN or audio_format is None or audio_format.codec is not Codec.OPUS:
    return None
  if audio_type != "speechRecognition":
    if audio_type not in ("default", "compatibility") or not _is_true(request.get("input")):
      return None
  try:
    return _integer(request, "dataPort", 1, 65535)
  except InvalidSetup:
    return None


def _is_true(value: object) -> bool:
  if isinstance(value, str):
    return value.strip().lower() in ("1", "true", "yes")
  return isinstance(value, int) and value == 1
