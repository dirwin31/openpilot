"""Audio decoding and encoding. All PCM going in or out is little-endian signed 16-bit, interleaved."""

import array
import ctypes
import ctypes.util
import math
import sys
from ctypes import POINTER, c_char_p, c_int, c_int32, c_int64, c_uint, c_void_p
from dataclasses import dataclass
from typing import Protocol

from .setup import AudioFormat, Codec

try:
  import numpy as np
except ImportError:
  np = None

SAMPLE_SIZE = 2


class CodecError(Exception):
  """A codec library is missing or unsuitable, or it rejected its input."""


class Decoder(Protocol):
  def decode(self, payload: bytes) -> bytes: ...

  def close(self) -> None: ...


@dataclass(frozen=True)
class CodecLibraries:
  """Where the native libraries are; FFmpeg's structures differ by major version, so another libavcodec needs allow_other_avcodec."""

  avcodec: str = "libavcodec.so.61"
  opus: str | None = None  # None finds the system libopus
  allow_other_avcodec: bool = False

  def open_decoder(self, audio_format: AudioFormat) -> Decoder:
    if audio_format.codec is Codec.PCM:
      return PcmDecoder(audio_format.channels)
    if audio_format.codec is Codec.AAC:
      return AacDecoder(self, audio_format.rtp_clock)
    return OpusDecoder(self)


class PcmDecoder:
  def __init__(self, channels: int):
    self._frame_size = channels * SAMPLE_SIZE

  def decode(self, payload: bytes) -> bytes:
    if not payload or len(payload) % self._frame_size:
      raise CodecError("PCM payload is not a whole number of frames")
    samples = array.array("H", payload)
    samples.byteswap()
    return samples.tobytes()

  def close(self) -> None:
    pass


def _load(path: str, signatures: dict[str, tuple]) -> ctypes.CDLL:
  try:
    library = ctypes.CDLL(path)
    for name, (result, *arguments) in signatures.items():
      function = getattr(library, name)
      function.restype = result
      function.argtypes = arguments
  except (OSError, AttributeError):
    raise CodecError("codec library is missing or incomplete") from None
  return library


# --- AAC through libavcodec ---

AAC_FRAME_SAMPLES = 1024
AAC_CHANNELS = 2
ADTS_HEADER_SIZE = 7
ADTS_MAX_FRAME = 2**13 - 1
ADTS_RATE_INDEX = {48000: 3, 44100: 4}
INPUT_PADDING = 64  # AV_INPUT_BUFFER_PADDING_SIZE
FLOAT_PLANAR = 8  # AV_SAMPLE_FMT_FLTP
LOG_QUIET = -8  # AV_LOG_QUIET


class _PacketHead(ctypes.Structure):
  """The leading fields of AVPacket."""

  _fields_ = [("buf", c_void_p), ("pts", c_int64), ("dts", c_int64), ("data", c_void_p), ("size", c_int)]


class _FrameHead(ctypes.Structure):
  """The leading fields of AVFrame."""

  _fields_ = [
    ("data", c_void_p * 8),
    ("linesize", c_int * 8),
    ("extended_data", c_void_p),
    ("width", c_int),
    ("height", c_int),
    ("nb_samples", c_int),
    ("format", c_int),
  ]


# The av_* functions belong to libavutil, which resolves through libavcodec, so the versions always match.
_AVCODEC_FUNCTIONS = {
  "av_log_set_level": (None, c_int),
  "avcodec_find_decoder_by_name": (c_void_p, c_char_p),
  "avcodec_alloc_context3": (c_void_p, c_void_p),
  "avcodec_free_context": (None, POINTER(c_void_p)),
  "avcodec_open2": (c_int, c_void_p, c_void_p, c_void_p),
  "av_packet_alloc": (POINTER(_PacketHead),),
  "av_packet_free": (None, POINTER(POINTER(_PacketHead))),
  "av_frame_alloc": (POINTER(_FrameHead),),
  "av_frame_free": (None, POINTER(POINTER(_FrameHead))),
  "avcodec_send_packet": (c_int, c_void_p, POINTER(_PacketHead)),
  "avcodec_receive_frame": (c_int, c_void_p, POINTER(_FrameHead)),
}


def _load_avcodec(libraries: CodecLibraries) -> ctypes.CDLL:
  version = _load(libraries.avcodec, {"avcodec_version": (c_uint,)}).avcodec_version()
  if version >> 16 != 61 and not libraries.allow_other_avcodec:
    raise CodecError("libavcodec is not major version 61")
  return _load(libraries.avcodec, _AVCODEC_FUNCTIONS)


def adts_header(sample_rate: int, payload_size: int) -> bytes:
  """An ISO 14496-3 ADTS header for one stereo AAC-LC access unit without a CRC."""
  fields = (
    (0xFFF, 12),  # syncword
    (0, 1), (0, 2),  # MPEG-4, layer
    (1, 1),  # no CRC
    (1, 2),  # AAC-LC, stored as object type minus one
    (ADTS_RATE_INDEX[sample_rate], 4),
    (0, 1),  # private
    (AAC_CHANNELS, 3),
    (0, 4),  # original, home, copyright bit, copyright start
    (ADTS_HEADER_SIZE + payload_size, 13),
    (0x7FF, 11),  # variable bit rate
    (0, 2),  # one raw data block
  )
  packed = 0
  for value, width in fields:
    packed = packed << width | value
  return packed.to_bytes(ADTS_HEADER_SIZE, "big")


class AacDecoder:
  """Decodes raw access units, each given an ADTS header so that FFmpeg learns the format from the data."""

  def __init__(self, libraries: CodecLibraries, sample_rate: int):
    self._sample_rate = sample_rate
    self._av = av = _load_avcodec(libraries)
    self._context = c_void_p()
    self._packet = POINTER(_PacketHead)()
    self._frame = POINTER(_FrameHead)()
    # FFmpeg otherwise writes a line to stderr for every damaged packet. The setting is process-wide.
    av.av_log_set_level(LOG_QUIET)
    try:
      codec = av.avcodec_find_decoder_by_name(b"aac")
      if not codec:
        raise CodecError("libavcodec has no AAC decoder")
      self._context = c_void_p(av.avcodec_alloc_context3(codec))
      self._packet = av.av_packet_alloc()
      self._frame = av.av_frame_alloc()
      if not (self._context and self._packet and self._frame):
        raise CodecError("libavcodec is out of memory")
      if av.avcodec_open2(self._context, codec, None) < 0:
        raise CodecError("the AAC decoder did not open")
    except BaseException:
      self.close()
      raise

  def decode(self, payload: bytes) -> bytes:
    if not self._context:
      raise CodecError("decoder is closed")
    if not payload or ADTS_HEADER_SIZE + len(payload) > ADTS_MAX_FRAME:
      raise CodecError("AAC access unit has an impossible size")
    unit = adts_header(self._sample_rate, len(payload)) + payload
    # The packet does not own this buffer, so avcodec_send_packet copies it before returning.
    buffer = ctypes.create_string_buffer(unit, len(unit) + INPUT_PADDING)
    packet = self._packet.contents
    packet.data = ctypes.addressof(buffer)
    packet.size = len(unit)
    try:
      status = self._av.avcodec_send_packet(self._context, self._packet)
    finally:
      packet.data = None
      packet.size = 0
    pcm = []
    while self._av.avcodec_receive_frame(self._context, self._frame) >= 0:
      pcm.append(self._read_frame())
    if status < 0 or len(pcm) != 1 or not pcm[0]:
      raise CodecError("AAC access unit did not decode")
    return pcm[0]

  def _read_frame(self) -> bytes:
    """The decoded frame as PCM, or nothing if it is not the shape an AAC-LC stereo frame must have."""
    frame = self._frame.contents
    size = AAC_FRAME_SAMPLES * ctypes.sizeof(ctypes.c_float)
    planes = frame.data[:AAC_CHANNELS]
    if frame.format != FLOAT_PLANAR or frame.nb_samples != AAC_FRAME_SAMPLES or frame.linesize[0] < size or not all(planes):
      return b""
    return interleave([ctypes.string_at(plane, size) for plane in planes])

  def close(self) -> None:
    # Each function also clears the pointer it is given, which makes a second close harmless.
    self._av.av_frame_free(ctypes.byref(self._frame))
    self._av.av_packet_free(ctypes.byref(self._packet))
    self._av.avcodec_free_context(ctypes.byref(self._context))


def interleave(planes: list[bytes]) -> bytes:
  """Native float planes to interleaved PCM, with overflow clipped and NaN silenced."""
  if np is not None:
    samples = np.array([np.frombuffer(plane, np.float32) for plane in planes])
    np.clip(samples, -1.0, 32767 / 32768, out=samples)  # before scaling, so that nothing can overflow
    samples *= 32768.0
    np.rint(samples, out=samples)
    if math.isnan(samples.min()):  # one NaN makes the minimum NaN
      samples[np.isnan(samples)] = 0.0
    return samples.T.astype("<i2").tobytes()
  output = array.array("h", bytes(sum(map(len, planes)) // 2))
  for channel, plane in enumerate(planes):
    output[channel::len(planes)] = array.array("h", map(_to_int16, array.array("f", plane)))
  if sys.byteorder == "big":
    output.byteswap()
  return output.tobytes()


def _to_int16(sample: float) -> int:
  if math.isnan(sample):
    return 0
  return round(max(-32768.0, min(32767.0, sample * 32768.0)))


# --- Opus ---

OPUS_OUTPUT_RATE = 48000
OPUS_MAX_SAMPLES = OPUS_OUTPUT_RATE * 120 // 1000
OPUS_APPLICATION_VOIP = 2048
OPUS_MAX_ENCODED = 1275  # the largest single Opus frame, RFC 6716

_OPUS_FUNCTIONS = {
  "opus_decoder_create": (c_void_p, c_int32, c_int, POINTER(c_int)),
  "opus_decoder_destroy": (None, c_void_p),
  "opus_decode": (c_int, c_void_p, c_char_p, c_int32, c_void_p, c_int, c_int),
  "opus_encoder_create": (c_void_p, c_int32, c_int, c_int, POINTER(c_int)),
  "opus_encoder_destroy": (None, c_void_p),
  "opus_encode": (c_int32, c_void_p, c_void_p, c_int, c_void_p, c_int32),
}


def _load_opus(libraries: CodecLibraries) -> ctypes.CDLL:
  return _load(libraries.opus or ctypes.util.find_library("opus") or "libopus.so.0", _OPUS_FUNCTIONS)


class OpusDecoder:
  def __init__(self, libraries: CodecLibraries):
    self._opus = _load_opus(libraries)
    self._state = self._opus.opus_decoder_create(OPUS_OUTPUT_RATE, 1, ctypes.byref(c_int()))
    if not self._state:
      raise CodecError("the Opus decoder did not open")
    self._pcm = (ctypes.c_int16 * OPUS_MAX_SAMPLES)()

  def decode(self, payload: bytes) -> bytes:
    if not self._state:
      raise CodecError("decoder is closed")
    if not payload:  # libopus would read this as a lost packet and invent audio for it
      raise CodecError("Opus packet is empty")
    count = self._opus.opus_decode(self._state, payload, len(payload), self._pcm, OPUS_MAX_SAMPLES, 0)
    if count <= 0:
      raise CodecError("Opus packet did not decode")
    return _little_endian(ctypes.string_at(self._pcm, count * SAMPLE_SIZE))

  def close(self) -> None:
    state, self._state = self._state, None
    if state:
      self._opus.opus_decoder_destroy(state)


class OpusEncoder:
  """Encodes mono voice."""

  def __init__(self, libraries: CodecLibraries, sample_rate: int):
    self._opus = _load_opus(libraries)
    self._state = self._opus.opus_encoder_create(sample_rate, 1, OPUS_APPLICATION_VOIP, ctypes.byref(c_int()))
    if not self._state:
      raise CodecError("the Opus encoder did not open")
    self._packet = ctypes.create_string_buffer(OPUS_MAX_ENCODED)

  def encode(self, pcm: bytes) -> bytes:
    if not self._state:
      raise CodecError("encoder is closed")
    size = self._opus.opus_encode(self._state, _little_endian(pcm), len(pcm) // SAMPLE_SIZE, self._packet, OPUS_MAX_ENCODED)
    if size <= 0:
      raise CodecError("Opus did not encode")
    return self._packet.raw[:size]

  def close(self) -> None:
    state, self._state = self._state, None
    if state:
      self._opus.opus_encoder_destroy(state)


def _little_endian(pcm: bytes) -> bytes:
  """Converts between native and little-endian samples, in either direction."""
  if sys.byteorder == "little":
    return pcm
  samples = array.array("h", pcm)
  samples.byteswap()
  return samples.tobytes()
