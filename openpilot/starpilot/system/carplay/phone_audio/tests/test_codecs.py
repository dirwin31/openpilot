import array
import math
import random
import subprocess
import sys
from pathlib import Path

import pytest

from openpilot.starpilot.system.carplay.phone_audio.tests.conftest import AVCODEC, NO_LIBRARIES
from openpilot.starpilot.system.carplay.phone_audio import CodecError, CodecLibraries, codecs
from openpilot.starpilot.system.carplay.phone_audio.codecs import AacDecoder, OpusDecoder, OpusEncoder, PcmDecoder, adts_header, interleave

REPO = Path(__file__).parents[6]


def samples(pcm):
  values = array.array("h", pcm)
  if sys.byteorder == "big":
    values.byteswap()
  return values


def tone(rate, count, frequency=1000):
  values = array.array("h", [round(12000 * math.sin(2 * math.pi * frequency * n / rate)) for n in range(count)])
  if sys.byteorder == "big":
    values.byteswap()
  return values.tobytes()


def strength(values, rate, frequency):
  """Amplitude of one frequency, by correlation."""
  angles = [2 * math.pi * frequency * n / rate for n in range(len(values))]
  real = sum(v * math.cos(a) for v, a in zip(values, angles, strict=True))
  imaginary = sum(v * math.sin(a) for v, a in zip(values, angles, strict=True))
  return 2 * math.hypot(real, imaginary) / len(values)


def test_pcm_becomes_little_endian():
  assert PcmDecoder(2).decode(bytes.fromhex("0001ff7f8000fffe")).hex() == "01007fff0080feff"


@pytest.mark.parametrize("payload", [b"", b"\0", b"\0\0", b"\0" * 6])
def test_partial_pcm_frames_are_rejected(payload):
  with pytest.raises(CodecError):
    PcmDecoder(2).decode(payload)


@pytest.mark.parametrize("open_codec", [
  lambda: AacDecoder(NO_LIBRARIES, 44100),
  lambda: OpusDecoder(NO_LIBRARIES),
  lambda: OpusEncoder(NO_LIBRARIES, 16000),
])
def test_missing_library(open_codec):
  with pytest.raises(CodecError):
    open_codec()


def test_a_library_without_the_expected_functions(opus):
  with pytest.raises(CodecError):
    AacDecoder(CodecLibraries(avcodec=opus.opus, allow_other_avcodec=True), 44100)


def test_other_avcodec_majors_need_permission(aac):
  if codecs._load(AVCODEC, {"avcodec_version": (codecs.c_uint,)}).avcodec_version() >> 16 == 61:
    raise pytest.skip.Exception("this is the supported major")
  with pytest.raises(CodecError):
    AacDecoder(CodecLibraries(avcodec=AVCODEC), 44100)


@pytest.mark.parametrize("rate", [44100, 48000])
def test_adts_header_matches_ffmpeg(aac_units, rate):
  for header, unit in aac_units[rate]:
    assert adts_header(rate, len(unit)) == header


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("with_numpy", [True, False])
def test_aac_tone(aac, aac_units, rate, with_numpy, monkeypatch):
  if not with_numpy:
    monkeypatch.setattr(codecs, "np", None)
  decoder = AacDecoder(aac, rate)
  try:
    decoded = [decoder.decode(unit) for _, unit in aac_units[rate]]
  finally:
    decoder.close()
  assert {len(pcm) for pcm in decoded} == {1024 * 4}
  steady = samples(b"".join(decoded[5:15]))
  left, right = steady[::2], steady[1::2]
  assert strength(left, rate, 1000) == pytest.approx(16384, rel=0.05)
  assert strength(right, rate, 3000) == pytest.approx(16384, rel=0.05)
  assert strength(left, rate, 3000) < 500 and strength(right, rate, 1000) < 500


def test_aac_survives_garbage_and_recovers(aac, aac_units):
  generator = random.Random(2)
  units = [unit for _, unit in aac_units[44100]]
  decoder = AacDecoder(aac, 44100)
  try:
    for _ in range(3000):
      damaged = bytearray(generator.choice(units))
      for _ in range(generator.randrange(1, 9)):
        damaged[generator.randrange(len(damaged))] = generator.randrange(256)
      for payload in (bytes(damaged[:generator.randrange(1, len(damaged) + 1)]), generator.randbytes(generator.randrange(1, 900))):
        try:
          assert len(decoder.decode(payload)) == 4096
        except CodecError:
          pass
    for payload in (b"", bytes(8185), bytes(65000)):
      with pytest.raises(CodecError):
        decoder.decode(payload)
    assert [len(decoder.decode(unit)) for unit in units[:5]] == [4096] * 5
  finally:
    decoder.close()


def test_float_conversion_is_the_same_with_and_without_numpy(monkeypatch):
  edge = [0.0, 1.0, -1.0, 2.0, -2.0, math.nan, math.inf, -math.inf, 3e38, 0.5 / 32768, 1.5 / 32768, -0.5 / 32768, 0.99999]
  generator = random.Random(3)
  left = array.array("f", edge + [generator.uniform(-1.1, 1.1) for _ in range(500)]).tobytes()
  right = array.array("f", [0.25] * (len(edge) + 500)).tobytes()
  plain = []
  if codecs.np is not None:
    plain.append(interleave([left, right]))
  monkeypatch.setattr(codecs, "np", None)
  plain.append(interleave([left, right]))
  assert len(set(plain)) == 1
  values = samples(plain[0])
  assert list(values[0:26:2]) == [0, 32767, -32768, 32767, -32768, 0, 32767, -32768, 32767, 0, 2, 0, 32767]
  assert set(values[1::2]) == {8192}


def test_package_works_without_numpy():
  code = "import sys; sys.modules['numpy'] = None; from openpilot.starpilot.system.carplay.phone_audio import codecs as c; assert c.np is None"
  subprocess.run([sys.executable, "-c", code], cwd=REPO, check=True)


@pytest.mark.parametrize("rate", [16000, 24000, 48000])
def test_opus_decodes_to_48k_whatever_the_encoder_rate(opus, rate):
  encoder, decoder = OpusEncoder(opus, rate), OpusDecoder(opus)
  frame = rate // 50 * 2
  pcm = tone(rate, rate // 2)
  try:
    packets = [encoder.encode(pcm[start:start + frame]) for start in range(0, len(pcm), frame)]
    decoded = [decoder.decode(packet) for packet in packets]
  finally:
    encoder.close()
    decoder.close()
  assert {len(block) for block in decoded} == {960 * 2}
  assert strength(samples(b"".join(decoded[10:20])), 48000, 1000) > 6000


def test_opus_accepts_120_ms_packets(opus):
  encoder, decoder = OpusEncoder(opus, 48000), OpusDecoder(opus)
  try:
    packet = encoder.encode(tone(48000, 960))
    # RFC 6716 code 3: the same 20 ms frame six times, constant bit rate.
    long_packet = bytes([packet[0] | 3, 6]) + packet[1:] * 6
    assert len(decoder.decode(long_packet)) == 5760 * 2
    with pytest.raises(CodecError):
      decoder.decode(bytes([packet[0] | 3, 7]) + packet[1:] * 7)
  finally:
    encoder.close()
    decoder.close()


def test_opus_survives_garbage(opus):
  generator = random.Random(4)
  decoder = OpusDecoder(opus)
  try:
    with pytest.raises(CodecError):
      decoder.decode(b"")
    for _ in range(5000):
      try:
        assert 0 < len(decoder.decode(generator.randbytes(generator.randrange(1, 400)))) <= 5760 * 2
      except CodecError:
        pass
  finally:
    decoder.close()


def test_closed_codecs_are_safe_to_touch(opus, aac):
  for codec in (OpusDecoder(opus), AacDecoder(aac, 48000)):
    codec.close()
    codec.close()
    with pytest.raises(CodecError):
      codec.decode(b"abc")
  encoder = OpusEncoder(opus, 16000)
  encoder.close()
  encoder.close()
  with pytest.raises(CodecError):
    encoder.encode(bytes(640))


LEAK_CHECK = """
import resource, sys
from openpilot.starpilot.system.carplay.phone_audio.codecs import AacDecoder, CodecError, CodecLibraries, OpusDecoder, OpusEncoder

libraries = CodecLibraries(sys.argv[2], sys.argv[3], allow_other_avcodec=True)
unit = bytes.fromhex(sys.stdin.read())

def cycle(times):
  for _ in range(times):
    if sys.argv[1] == "encoder":
      codec = OpusEncoder(libraries, 16000)
      codec.encode(bytes(640))
    else:
      codec = AacDecoder(libraries, 44100) if sys.argv[1] == "aac" else OpusDecoder(libraries)
      for payload in (unit, b"\\xff\\xff"):
        try:
          codec.decode(payload)
        except CodecError:
          pass
    codec.close()

def peak():
  return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)

cycle(200)
before = peak()
cycle(2000)
print(peak() - before)
"""


@pytest.mark.parametrize("codec", ["aac", "opus", "encoder"])
def test_native_memory_is_released(opus, aac, aac_units, codec):
  # A fresh process, because the peak left by earlier tests would hide a leak.
  command = [sys.executable, "-c", LEAK_CHECK, codec, aac.avcodec, opus.opus]
  result = subprocess.run(command, input=aac_units[44100][5][1].hex(), cwd=REPO,
                          capture_output=True, text=True, check=True)
  assert int(result.stdout) < 8 * 2**20
