"""Opus for CarPlay call and Siri audio, through the OS's libopus (the comma's bundled FFmpeg has no Opus)."""
import ctypes as C
from ctypes.util import find_library

APPLICATION_VOIP = 2048
MAX_FRAME = 5760  # 120 ms at 48 kHz, the longest Opus frame
MAX_PACKET = 1275
FORMAT_RATES = ((0x40000000, 48000), (0x20000000, 24000), (0x10000000, 16000))
OPUS_FORMATS = 0x70000000


def clock_rate(bits: int) -> int:
  """The RTP clock of a CarPlay Opus format: 48, 24 or 16 kHz, whatever rate the audio was coded at."""
  return next((rate for bit, rate in FORMAT_RATES if bits & bit), 48000)


def _library():
  lib = C.CDLL(find_library("opus") or "libopus.so.0")
  P, I = C.c_void_p, C.c_int
  for name, result, args in (
    ("opus_decoder_create", P, (C.c_int32, I, C.POINTER(I))),
    ("opus_decode", I, (P, C.c_char_p, C.c_int32, C.POINTER(C.c_int16), I, I)),
    ("opus_decoder_destroy", None, (P,)),
    ("opus_encoder_create", P, (C.c_int32, I, I, C.POINTER(I))),
    ("opus_encode", C.c_int32, (P, C.POINTER(C.c_int16), I, C.c_char_p, C.c_int32)),
    ("opus_encoder_destroy", None, (P,)),
  ):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
  return lib


class OpusDecoder:
  """Decodes one raw Opus packet per RTP payload to little-endian 16-bit PCM."""

  def __init__(self, rate: int = 48000, channels: int = 1):
    self.lib, self.rate, self.channels = _library(), rate, channels
    error = C.c_int()
    self.state = self.lib.opus_decoder_create(rate, channels, C.byref(error))
    if not self.state or error.value:
      raise RuntimeError(f"opus_decoder_create failed ({error.value})")
    self.pcm = (C.c_int16 * (MAX_FRAME * channels))()

  def decode(self, payload: bytes) -> bytes | None:
    if not payload or self.state is None:
      return None
    samples = self.lib.opus_decode(self.state, payload, len(payload), self.pcm, MAX_FRAME, 0)
    if samples <= 0:
      return None
    return C.string_at(self.pcm, samples * self.channels * 2)

  def __del__(self):
    if getattr(self, "state", None):
      self.lib.opus_decoder_destroy(self.state)
      self.state = None


class OpusEncoder:
  """Encodes 20 ms frames of mono 16-bit PCM for the phone's microphone input."""

  def __init__(self, rate: int = 16000):
    self.lib, self.rate = _library(), rate
    self.frame_samples = rate // 50
    error = C.c_int()
    self.state = self.lib.opus_encoder_create(rate, 1, APPLICATION_VOIP, C.byref(error))
    if not self.state or error.value:
      raise RuntimeError(f"opus_encoder_create failed ({error.value})")
    self.out = C.create_string_buffer(MAX_PACKET)

  def encode(self, pcm: bytes) -> bytes | None:
    """One frame of exactly frame_samples samples in, one Opus packet out."""
    if len(pcm) != self.frame_samples * 2 or self.state is None:
      return None
    samples = (C.c_int16 * self.frame_samples).from_buffer_copy(pcm)
    size = self.lib.opus_encode(self.state, samples, self.frame_samples, self.out, MAX_PACKET)
    return self.out.raw[:size] if size > 0 else None

  def __del__(self):
    if getattr(self, "state", None):
      self.lib.opus_encoder_destroy(self.state)
      self.state = None
