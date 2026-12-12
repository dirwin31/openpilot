"""Decode CarPlay AAC-LC with the comma's bundled FFmpeg 7."""
import ctypes as C
from ctypes.util import find_library
from importlib.util import find_spec
from pathlib import Path

import numpy as np

RATES = {0x400000: 44100, 0x800000: 48000}
P = C.c_void_p
I = C.c_int


class _Frame(C.Structure):
  _fields_ = [('data', P * 8), ('linesize', I * 8), ('extended_data', P), ('width', I), ('height', I),
              ('nb_samples', I), ('format', I)]


def _codec_path() -> str:
  package = find_spec('ffmpeg')
  if package and package.origin:
    path = Path(package.origin).parent / 'install/lib/libavcodec.so.61'
    if path.is_file():
      return str(path)
  return find_library('avcodec') or 'libavcodec.so.61'


class AACDecoder:
  def __init__(self, rate: int):
    self.rate = rate
    self._resources = []
    lib = C.CDLL(_codec_path())

    def bind(name, result, *args):
      fn = getattr(lib, name)
      fn.restype, fn.argtypes = result, args
      return fn

    def own(value, release):
      if not value:
        raise MemoryError
      ptr = P(value)
      self._resources.append((bind(release, None, C.POINTER(P)), ptr))
      return ptr

    if bind('avcodec_version', C.c_uint)() >> 16 != 61:
      raise RuntimeError('Expected libavcodec 61')
    codec = bind('avcodec_find_decoder_by_name', P, C.c_char_p)(b'aac')
    if not codec:
      raise RuntimeError('AAC unavailable')
    self.ctx = own(bind('avcodec_alloc_context3', P, P)(codec), 'avcodec_free_context')
    if bind('avcodec_open2', I, P, P, P)(self.ctx, codec, None) < 0:
      raise RuntimeError('Cannot open AAC decoder')
    self.frame = own(bind('av_frame_alloc', P)(), 'av_frame_free')
    self.packet = own(bind('av_packet_alloc', P)(), 'av_packet_free')
    self.alloc = bind('av_mallocz', P, C.c_size_t)
    self.free = bind('av_free', None, P)
    self.init = bind('av_packet_from_data', I, P, P, I)
    self.send = bind('avcodec_send_packet', I, P, P)
    self.recv = bind('avcodec_receive_frame', I, P, P)
    self.unref = bind('av_packet_unref', None, P)

  def __del__(self):
    for release, ptr in reversed(self._resources):
      release(C.byref(ptr))

  def decode(self, payload: bytes) -> bytes | None:
    size = len(payload) + 7
    if not 7 < size < 8192:
      return None
    # Each RTP payload is one raw AAC-LC access unit, without its ADTS header.
    adts = bytes([255, 241, 0x50 if self.rate == 44100 else 0x4c, 128 | (size >> 11),
                  (size >> 3) & 255, ((size & 7) << 5) | 31, 252])
    buf = self.alloc(size + 64)
    if not buf:
      return None
    C.memmove(buf, adts + payload, size)
    if self.init(self.packet, buf, size) < 0:
      self.free(buf)
      return None
    result = self.send(self.ctx, self.packet)
    self.unref(self.packet)
    if result < 0 or self.recv(self.ctx, self.frame) < 0:
      return None
    frame = C.cast(self.frame, C.POINTER(_Frame)).contents
    if frame.format != 8 or frame.nb_samples != 1024 or frame.linesize[0] < 4096 or not all(frame.data[:2]):
      return None
    stereo = np.stack([np.frombuffer(C.string_at(p, 4096), dtype=np.float32) for p in frame.data[:2]], axis=1)
    return np.clip(stereo * 32768, -32768, 32767).astype('<i2').tobytes()
