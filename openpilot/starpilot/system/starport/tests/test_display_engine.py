import ctypes
import struct

from dataclasses import astuple
from typing import cast

import numpy as np
import pytest

from openpilot.starpilot.system.starport import display_engine as de
from openpilot.starpilot.system.phone_projection.view import PHONE_CURVE, PHONE_SATURATION


def test_csc_blob_packs_coefficients_and_ten_bit_biases():
  blob = de.csc_blob(np.eye(3), (-16, 0, 300))
  values = struct.unpack("<9q3I3I6I6I", blob.raw)
  assert values[:9] == (1 << 32, 0, 0, 0, 1 << 32, 0, 0, 0, 1 << 32)
  assert values[9:12] == (0, 0xfe00, 0xfe00)  # the chroma's -128, in 10-bit units
  assert values[12:15] == (-64 & 0xffff, 0, 511)  # clamped to what 10 bits hold
  assert values[15:] == (0, 0x3ff) * 6


def test_phone_conversion_matches_the_cpu_exactly():
  matrix, offsets = de.fit_csc(PHONE_CURVE, PHONE_SATURATION)
  y, u, v = (g.ravel() for g in np.meshgrid(np.arange(16, 236, 4), np.arange(40, 216, 8), np.arange(40, 216, 8), indexing="ij"))
  expected = de._rcpu_rgb(y, u, v, PHONE_CURVE, PHONE_SATURATION)
  fitted = np.clip(np.stack([y, u - 128, v - 128], -1) @ matrix.T + offsets, 0, 255)
  assert np.abs(fitted - expected).max() <= 2


def test_camera_conversion_fits_the_scene_it_samples():
  curve = np.clip(np.rint(255 * (np.clip((np.arange(1280) - 512) / 255, 0, 1) ** 0.8)), 0, 255).astype(np.uint8)
  rng = np.random.default_rng(0)
  y, u, v = rng.integers(40, 120, 3000), rng.integers(118, 138, 3000), rng.integers(118, 138, 3000)  # a dim road
  matrix, offsets = de.fit_csc(curve, 256, (y, u, v))
  fitted = np.clip(np.stack([y, u - 128, v - 128], -1) @ matrix.T + offsets, 0, 255)
  assert np.abs(fitted - de._rcpu_rgb(y, u, v, curve, 256)).mean() < 3


def test_frame_samples_read_luma_and_its_chroma_pair():
  width, height, stride = 64, 32, 80
  frame = np.zeros(stride * height * 3 // 2, np.uint8)
  frame[:stride * height].reshape(height, stride)[:, :width] = 100
  chroma = frame[stride * height:].reshape(height // 2, stride)
  chroma[:, 0:width:2], chroma[:, 1:width:2] = 90, 170
  y, u, v = de.frame_samples(frame, stride, stride * height, width, height, count=100)
  assert len(y) > 50 and set(y) == {100} and set(u) == {90} and set(v) == {170}


def test_video_placement_clips_to_scissor_and_content():
  placement = de.video_placement(1000, 500, de.Rect(0, 0, 1000, 500), de.Rect(-100, 0, 1000, 500), None, 1.0, 0, 0, 640, 480,
                                 de.Rect(0, 20, 640, 400))
  assert placement is not None
  assert placement.pixels == de.Rect(0, 20, 640, 400)
  assert np.allclose(astuple(placement.source), (100, 20, 640, 400))
  assert not placement.mirror


def test_video_placement_mirrors_from_the_far_side():
  placement = de.video_placement(1000, 500, de.Rect(0, 0, -1000, 500), de.Rect(0, 0, 1000, 500), None, 0.5, 0, 0, 250, 250)
  assert placement is not None and placement.mirror
  assert placement.pixels == de.Rect(0, 0, 250, 250)
  assert placement.source.x == 500.0 and placement.source.width == 500.0  # the left half on screen is the frame's right half


def test_video_placement_off_screen_is_none():
  assert de.video_placement(100, 100, de.Rect(0, 0, 100, 100), de.Rect(700, 0, 100, 100), None, 1.0, 0, 0, 640, 480) is None


class _Engine:
  def __init__(self):
    self.released, self.made = [], 0

  def handle(self, fd):
    return fd + 1000

  def framebuffer(self, *args):
    self.made += 1
    return self.made

  def release(self, framebuffer, handle):
    self.released.append((framebuffer, handle))


class _Frame:
  def __init__(self, fd):
    self.fd, self.width, self.height, self.stride, self.uv_offset = fd, 64, 32, 64, 2048


def test_video_buffers_reuse_and_never_drop_a_shown_buffer():
  now = [0.0]
  engine = _Engine()
  videos = de.VideoBuffers(cast(de.DisplayEngine, engine), clock=lambda: now[0])
  first = videos.framebuffer(_Frame(1))
  assert videos.framebuffer(_Frame(1)) == first and engine.made == 1
  now[0] = 10.0  # a stall: everything is idle
  videos.evict({first})
  assert engine.released == []
  second = videos.framebuffer(_Frame(2))
  videos.evict({second})
  assert engine.released == [(first, 1001)]


def test_failed_marker_turns_the_engine_off(tmp_path, monkeypatch):
  marker = tmp_path / "failed"
  marker.write_text("compose failed")
  monkeypatch.setattr(de, "FAILED_PATH", marker)
  assert not de.supported()


def test_rgba_to_nv12_matches_the_encoder_on_flat_colors():
  pytest.importorskip("cv2")
  rgba = np.zeros((4, 4, 4), np.uint8)
  rgba[:] = (40, 60, 90, 255)
  out = np.empty(4 * 4 * 3 // 2, np.uint8)
  de.rgba_to_nv12(rgba, out)
  r, g, b = 40, 60, 90
  y = ((66 * r + 129 * g + 25 * b + 128) >> 8) + 16
  u = ((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128
  v = ((112 * r - 94 * g - 18 * b + 128) >> 8) + 128
  assert abs(int(out[0]) - y) <= 1 and abs(int(out[16]) - u) <= 1 and abs(int(out[17]) - v) <= 1


def test_csc_blob_outlives_its_python_reference():
  blob = de.csc_blob(np.eye(3), (0, 0, 0))
  assert ctypes.sizeof(blob) == struct.calcsize("<9q3I3I6I6I")


def test_even_source_grows_outward_and_keeps_one_pixel_per_pixel():
  placement = de.VideoPlacement(de.Rect(397.0, 3.0, 619.0, 677.0), de.Rect(620, 20, 619, 677), False)
  source, target = de.even_source(placement, 1344, 760, 1280, 720)
  assert (source.x, source.y, source.width, source.height) == (396.0, 2.0, 620.0, 678.0)
  assert (target.x, target.y, target.width, target.height) == (619.0, 19.0, 620.0, 678.0)


def test_even_source_shrinks_at_the_output_edge():
  placement = de.VideoPlacement(de.Rect(1.0, 0.0, 99.0, 100.0), de.Rect(0, 0, 99, 100), False)
  source, target = de.even_source(placement, 200, 200, 640, 480)
  assert source.x == 2.0 and source.width == 98.0 and target.x == 0.0


def test_retained_phone_preserves_the_previous_ui_camera_and_color_blobs():
  from unittest.mock import Mock
  engine = Mock(width=64, height=32, rgb_planes=[4])
  engine.buffer.return_value.array.side_effect = lambda shape: np.zeros(shape, dtype=np.uint8)
  engine.framebuffer.side_effect = iter(range(100, 110))
  compositor = de.Compositor(engine, 0, 0, 64, 32)
  rect = de.Rect(0, 0, 32, 32)
  blob = de.csc_blob(np.eye(3), (0, 0, 0))
  phone = de.Layer(1, 5, rect, rect, csc=ctypes.addressof(blob))
  road = de.Layer(2, 6, rect, rect, csc=ctypes.addressof(blob))
  compositor.layers = [phone, road]
  compositor._blobs[1] = blob
  previous, _ = compositor.scratch("shade", 32, 32)
  assert compositor.compose(np.zeros((32, 64, 4), dtype=np.uint8))
  ui = engine.write.call_args.args[1][-1]
  retained = compositor.retain()
  compositor.begin()
  compositor._blobs.clear()
  current, _ = compositor.scratch("shade", 32, 32)
  assert current != previous
  engine.buffer.return_value.map = bytearray(compositor.frame_bytes)
  assert compositor.refresh_phone(retained, _Frame(7)) is not None
  updated, same_road, same_ui = engine.write.call_args.args[1]
  assert updated.framebuffer != phone.framebuffer and updated.csc == phone.csc
  assert same_road is road and same_ui is ui
  assert retained[2] == (blob,)
  assert not compositor.layers


def test_checking_writeback_does_not_consume_the_fence():
  import os
  engine = object.__new__(de.DisplayEngine)
  reader, writer = os.pipe()
  try:
    engine._fence = reader
    assert not engine.ready()
    os.write(writer, b"x")
    assert engine.ready() and engine.ready()
    assert engine.wait() and engine._fence == -1
    assert engine.ready()
  finally:
    os.close(writer)
    if engine._fence >= 0:
      os.close(reader)
