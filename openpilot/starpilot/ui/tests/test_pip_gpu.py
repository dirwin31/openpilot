"""The GPU bubble for the software car view: its shader, its fallbacks and, on a comma, its pixels."""

import os
import time
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from openpilot.starpilot.ui import pip_render
from openpilot.starpilot.ui.pip_gpu import fragment_shader


@pytest.mark.parametrize("shape", ["bubble", "curved"])
def test_shader_reads_rg8_chroma_applies_the_comma_gamma_and_premultiplies(shape):
  source = fragment_shader(shape)
  assert source.startswith("#version 300 es\nprecision highp float;\n")
  assert ".rg - 0.5" in source and ".ra - 0.5" not in source
  assert "pow(clamp(rgb, 0.0, 1.0), vec3(1.0 / 1.28))" in source
  alpha = "surfaceAlpha" if shape == "bubble" else "alpha"
  assert f"fragColor = vec4(clamp(rgb, 0.0, 1.0) * {alpha}, {alpha});" in source


class _Gpu:
  """GpuPip's submit/collect, finishing a bubble when told to."""

  def __init__(self, error=None):
    self.error, self.calls, self.closed = error, 0, False
    self.inflight, self.finishing, self.latency_ns = None, True, 0
    self.ready = True  # the worker's context is open

  def pending(self, slot):
    return self.inflight is not None

  def submit(self, slot, key, *args):
    self.calls += 1
    if self.error is not None:
      raise self.error
    now = time.monotonic_ns()
    self.inflight = (key, np.full((4, 4, 4), self.calls, np.uint8), now, now + self.latency_ns)

  def collect(self, slot, timeout_ns=0):
    if self.inflight is None or not self.ready or not self.finishing or self.inflight[3] > time.monotonic_ns() + timeout_ns:
      return None
    done, self.inflight = self.inflight, None
    return done

  def discard(self):
    self.inflight = None

  def close(self):
    self.closed = True


def _renderer(gpu):
  renderer = pip_render.PiPRenderer("bubble")
  renderer._gpu_enabled, renderer._gpu = True, gpu
  return renderer


def _pip(renderer, key=1):
  return renderer._gpu_pip("left", key, SimpleNamespace(), 4, 4, SimpleNamespace(x=0, y=0, size=4), False, (1, 1, 1), 1.0)


def test_a_frame_the_gpu_cannot_draw_falls_back_for_that_frame_only():
  gpu = _Gpu(ValueError("odd frame"))
  renderer = _renderer(gpu)
  assert _pip(renderer) is None and _pip(renderer) is None
  assert gpu.calls == 2 and renderer._gpu is gpu


def test_a_gpu_failure_closes_it_and_the_cpu_builds_every_bubble_after():
  gpu = _Gpu(RuntimeError("context lost"))
  renderer = _renderer(gpu)
  with patch.object(pip_render.cloudlog, "warning") as warning:
    assert _pip(renderer) is None
    assert _pip(renderer) is None
  assert gpu.calls == 1 and gpu.closed and renderer._gpu is False
  warning.assert_called_once()


def test_a_quick_gpu_shows_this_frames_bubble():
  gpu = _Gpu()
  renderer = _renderer(gpu)
  assert _pip(renderer, key=1)[0, 0, 0] == 1
  assert _pip(renderer, key=2)[0, 0, 0] == 2  # waited GPU_QUICK_NS for it: no frame of added latency


def test_a_busy_gpu_shows_the_last_bubble_while_it_draws_the_next():
  gpu = _Gpu()
  renderer = _renderer(gpu)
  assert _pip(renderer, key=1)[0, 0, 0] == 1
  gpu.finishing = False
  assert _pip(renderer, key=2)[0, 0, 0] == 1 and gpu.pending("left")  # drawing frame 2, frame 1 still shown
  assert _pip(renderer, key=3)[0, 0, 0] == 1 and gpu.calls == 2  # one bubble in flight at a time
  gpu.finishing, gpu.latency_ns = True, 2 * pip_render.GPU_QUICK_NS
  assert _pip(renderer, key=3)[0, 0, 0] == 2 and gpu.calls == 3  # frame 2 lands slowly; frame 3 is submitted
  assert not renderer._gpu_quick  # so the next frame does not wait for its bubble
  gpu.finishing = False
  assert _pip(renderer, key=4)[0, 0, 0] == 2


def test_an_old_bubble_is_never_shown_again():
  gpu = _Gpu()
  renderer = _renderer(gpu)
  _pip(renderer, key=1)
  key, pixels, _, finished = renderer._gpu_shown["left"]
  renderer._gpu_shown["left"] = (key, pixels, time.monotonic_ns() - 2 * pip_render.GPU_STALE_NS, finished)
  gpu.finishing = False
  assert _pip(renderer, key=2) is None  # too old to show and the new one is not done: the CPU builds this one
  renderer.deactivate()
  assert renderer._gpu_shown == {} and not gpu.pending("left")


def test_disabled_gpu_is_never_opened():
  renderer = pip_render.PiPRenderer("bubble")
  renderer._gpu_enabled = False
  assert _pip(renderer) is None and renderer._gpu is None


@pytest.mark.skipif(not os.path.exists("/dev/dri/renderD128") or not os.path.exists("/AGNOS"), reason="needs the comma's GPU")
@pytest.mark.parametrize("shape,width,height,invert,gain", [("bubble", 388, 388, False, (1, 1, 1)),
                                                            ("bubble", 360, 360, True, (1.15, 1.0, 0.85)),
                                                            ("curved", 480, 300, False, (1.1, 1.0, 0.9))])
def test_gpu_bubble_matches_the_cpu_bubble(shape, width, height, invert, gain):
  from openpilot.starpilot.ui.pip_gpu import GpuPip
  frame_width, frame_height, stride = 1344, 760, 1408
  uv_offset = stride * 768
  rng = np.random.default_rng(1)
  yy, xx = np.mgrid[0:frame_height, 0:frame_width]
  data = np.zeros(uv_offset + stride * frame_height // 2, np.uint8)
  luma = 120 + 60 * np.sin(xx / 37) + 50 * np.cos(yy / 23) + rng.normal(0, 4, (frame_height, frame_width))
  data[:stride * frame_height].reshape(frame_height, stride)[:, :frame_width] = luma.clip(0, 255)
  chroma = data[uv_offset:].reshape(frame_height // 2, stride)
  chroma[:, 0:frame_width:2] = 128 + 40 * np.sin(xx[::2, ::2] / 51)
  chroma[:, 1:frame_width:2] = 128 + 40 * np.cos(yy[::2, ::2] / 41)
  frame = SimpleNamespace(data=data, width=frame_width, height=frame_height, stride=stride, uv_offset=uv_offset, frame_id=1)
  args = (width, height, shape, 300.0, 150.0, 420.0, invert, gain, 0.75)
  gpu = GpuPip()
  try:
    drawn = gpu.render(frame, *args)
  finally:
    gpu.close()
  expected = pip_render._software_pip(frame, *args)
  difference = np.abs(drawn.astype(np.int16) - expected.astype(np.int16))
  inside = expected[..., 3] == 255
  # The same look: color within a few levels; only the antialiased rim differs (fwidth against a fixed width).
  assert np.percentile(difference[..., :3][inside], 99) <= 4
  assert difference[..., :3][inside].max() <= 10
  assert difference[..., 3].max() <= 32


def test_a_starting_worker_never_holds_up_the_frame():
  gpu = _Gpu()
  gpu.ready = False
  renderer = _renderer(gpu)
  assert _pip(renderer, key=1) is None and not gpu.pending("left")  # the CPU builds it; nothing waits in the queue
  gpu.ready = True
  assert _pip(renderer, key=2)[0, 0, 0] == 1 and gpu.calls == 1  # ready: the first job is this frame's bubble


def test_a_reopened_slot_keeps_its_new_job_when_a_discarded_one_finishes():
  import threading
  from openpilot.starpilot.ui import pip_gpu

  class Context:
    def __init__(self):
      self.release, self.drawn = threading.Event(), []

    def _program(self, shape):
      pass

    def draw(self, job):
      self.drawn.append(job.key)
      if job.key == "old":
        self.release.wait(2)
      return np.zeros((2, 2, 4), np.uint8)

    def close(self):
      pass

  context = Context()
  frame = SimpleNamespace(data=np.zeros(64 * 48 * 3 // 2, np.uint8), width=64, height=48, stride=64, uv_offset=64 * 48)
  with patch.object(pip_gpu, "_Context", lambda: context):
    gpu = pip_gpu.GpuPip()
    try:
      gpu.submit("left", "old", frame, 2, 2, "bubble", 4., 4., 16., False, (1, 1, 1), 1.)
      deadline = time.monotonic() + 2
      while "old" not in context.drawn and time.monotonic() < deadline:
        time.sleep(0.001)
      gpu.discard()  # hidden while "old" is on the GPU
      gpu.submit("left", "skipped", frame, 2, 2, "bubble", 4., 4., 16., False, (1, 1, 1), 1.)
      gpu.discard()  # hidden again before the worker reaches it
      gpu.submit("left", "new", frame, 2, 2, "bubble", 4., 4., 16., False, (1, 1, 1), 1.)
      context.release.set()
      done = gpu.collect("left", 1_000_000_000)
      assert done is not None and done[0] == "new"
      assert "skipped" not in context.drawn
    finally:
      gpu.close(1.0)


def test_a_worker_slow_to_start_is_not_taken_for_a_stuck_gpu():
  from openpilot.starpilot.ui import pip_gpu

  class Context:
    def __init__(self):
      time.sleep(0.05)

    def _program(self, shape):
      pass

    def draw(self, job):
      return np.full((4, 4, 4), 7, np.uint8)

    def close(self):
      pass

  frame = SimpleNamespace(data=np.zeros(64 * 48 * 3 // 2, np.uint8), width=64, height=48, stride=64, uv_offset=64 * 48,
                          frame_id=1)
  renderer = pip_render.PiPRenderer("bubble")
  renderer._gpu_enabled = True
  with patch.object(pip_gpu, "_Context", Context), patch.object(pip_gpu, "STUCK_NS", 10_000_000):
    renderer._gpu = pip_gpu.GpuPip()
    try:
      crop = SimpleNamespace(x=4., y=4., size=16.)
      for key in range(40):  # the start outlasts STUCK_NS several times over
        renderer._gpu_pip("left", key, frame, 4, 4, crop, False, (1, 1, 1), 1.0)
        time.sleep(0.005)
      assert renderer._gpu is not False and renderer._gpu.ready
      assert renderer._gpu_pip("left", 99, frame, 4, 4, crop, False, (1, 1, 1), 1.0)[0, 0, 0] == 7
    finally:
      renderer.close()


def test_the_headless_car_view_builds_bubbles_at_the_size_they_are_shown():
  renderer = pip_render.PiPRenderer("bubble")
  rect, crop = SimpleNamespace(width=600., height=600.), SimpleNamespace(x=0., y=0., size=10.)
  frame = SimpleNamespace(frame_id=1)
  with patch("openpilot.starpilot.ui.render_target.matrix_ready", return_value=True), \
       patch("openpilot.starpilot.ui.render_target.modelview_scale", return_value=(4 / 9, 4 / 9)):
    sized = renderer._bubble_key(frame, rect, crop, False, (1, 1, 1), 1.0)
  assert sized is not None and sized[:2] == (267, 267)
