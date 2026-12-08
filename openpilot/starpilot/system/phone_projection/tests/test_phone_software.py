"""The phone picture on the software renderer: crops land on whole chroma samples inside the frame."""

import numpy as np

from openpilot.starpilot.system.phone_projection.view import PHONE_CURVE, crop_nv12


def test_crop_starts_on_even_pixels_with_chroma_from_its_first_row():
  start, uv_offset, width, height = crop_nv12(1024, 1000, 600, 1024 * 608, (101, 51, 401, 301))
  assert (width, height) == (400, 300)
  assert start == 50 * 1024 + 100
  assert start + uv_offset == 1024 * 608 + 25 * 1024 + 100


def test_crop_is_clamped_to_the_frame():
  start, uv_offset, width, height = crop_nv12(1024, 1000, 600, 1024 * 608, (900, 500, 400, 400))
  assert start == 500 * 1024 + 900 and (width, height) == (100, 100)
  assert crop_nv12(1024, 1000, 600, 1024 * 608, (0, 0, 1000, 600)) == (0, 1024 * 608, 1000, 600)


def test_phone_video_is_stretched_from_tv_range():
  # rl.cpu.nv12 indexes the ramp from -512, so index 512 + v is the level v.
  assert PHONE_CURVE[512 + 16] == 0 and PHONE_CURVE[512 + 235] == 255
  assert PHONE_CURVE[512 + 126] == 128 and PHONE_CURVE.dtype == np.uint8
