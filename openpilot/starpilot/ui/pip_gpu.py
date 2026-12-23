"""The PiP bubble on the GPU for the software car view.

The software car view renders on the CPU, and building a bubble there costs about 25 ms per new cabin frame (a lens bend
remap, color and the look). Here the PiP shader draws it instead, in a small offscreen LOW-priority GLES context.

The render thread copies the crop's rows out of the frame (about a quarter of a MB) and hands them to a worker thread
that owns the context, uploads them as R8 and RG8 textures (Adreno imports neither plane format from a dma-buf), draws
and reads the bubble back. Every Adreno readback waits for the GPU, even into a pixel-pack buffer, and at LOW priority
that wait is as long as the models' work ahead of it; on the worker it holds up only the bubble, never the car view.
The premultiplied RGBA goes to the same blit the CPU bubble uses, and the CPU bubble stays the fallback.
"""

from __future__ import annotations

import ctypes as C
import os
import queue
import threading
import time
from dataclasses import dataclass

import numpy as np

from openpilot.starpilot.ui.pip_shaders import PIP_CURVED_FRAGMENT_SHADER, PIP_FRAGMENT_SHADER

RENDER_NODE = "/dev/dri/renderD128"

EGL_OPENGL_ES_API = 0x30A0
EGL_CONTEXT_CLIENT_VERSION = 0x3098
EGL_CONTEXT_PRIORITY_LEVEL_IMG = 0x3100
EGL_CONTEXT_PRIORITY_LOW_IMG = 0x3103
EGL_NONE = 0x3038
EGL_WIDTH, EGL_HEIGHT = 0x3057, 0x3056

GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER = 0x2801, 0x2800
GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T = 0x2802, 0x2803
GL_LINEAR, GL_CLAMP_TO_EDGE = 0x2601, 0x812F
GL_R8, GL_RG8, GL_RED, GL_RG = 0x8229, 0x822B, 0x1903, 0x8227
GL_UNPACK_ALIGNMENT = 0x0CF5
GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_FRAMEBUFFER_COMPLETE = 0x8D40, 0x8CE0, 0x8CD5
GL_RGBA, GL_UNSIGNED_BYTE, GL_FLOAT = 0x1908, 0x1401, 0x1406
GL_COLOR_BUFFER_BIT = 0x4000
GL_BLEND = 0x0BE2
GL_TRIANGLE_STRIP = 0x0005
GL_FRAGMENT_SHADER, GL_VERTEX_SHADER = 0x8B30, 0x8B31
GL_COMPILE_STATUS, GL_LINK_STATUS = 0x8B81, 0x8B82
GL_PACK_ALIGNMENT = 0x0D05
STUCK_NS = 1_000_000_000  # a bubble the GPU has not finished in this long: the GPU path is given up


VERTEX_SHADER = """#version 300 es
in vec2 aPos;
out vec2 fragTexCoord;
void main() {
  // Read back bottom row first, so the bubble's top (fragTexCoord.y = 0) is the first row in memory.
  fragTexCoord = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}
"""

_YUV = "vec3 rgb = vec3(y + 1.402 * c.y, y - 0.344 * c.x - 0.714 * c.y, y + 1.772 * c.x);"


def fragment_shader(shape: str) -> str:
  """The PiP shader as the CPU bubble draws it: RG8 chroma, the comma's 1/1.28 gamma, premultiplied output."""
  source = PIP_FRAGMENT_SHADER if shape == "bubble" else PIP_CURVED_FRAGMENT_SHADER
  body = "in vec2 fragTexCoord;" + source.split("in vec2 fragTexCoord;", 1)[1]
  alpha = "surfaceAlpha" if shape == "bubble" else "alpha"
  for old, new in ((".ra - 0.5", ".rg - 0.5"),
                   (_YUV, _YUV + "\n  rgb = pow(clamp(rgb, 0.0, 1.0), vec3(1.0 / 1.28));"),
                   (f"fragColor = vec4(rgb, {alpha});", f"fragColor = vec4(clamp(rgb, 0.0, 1.0) * {alpha}, {alpha});")):
    if old not in body:
      raise ValueError(f"PiP shader changed: {old!r} not found")
    body = body.replace(old, new)
  return "#version 300 es\nprecision highp float;\n" + body


@dataclass
class _Job:
  slot: str
  key: object
  luma: np.ndarray
  chroma: np.ndarray
  width: int
  height: int
  shape: str
  crop_min: tuple[float, float]
  crop_size: tuple[float, float]
  invert: bool
  gains: tuple[float, float, float]
  saturation: float
  highlight: bool
  submitted_ns: int
  job_id: int


class _Target:
  """One bubble's framebuffer and plane textures, so each side keeps its own."""

  def __init__(self, gl):
    self.framebuffer, self.color = C.c_uint(0), C.c_uint(0)
    self.planes = (C.c_uint(0), C.c_uint(0))
    gl.glGenFramebuffers(1, C.byref(self.framebuffer))
    for texture in (self.color, *self.planes):
      gl.glGenTextures(1, C.byref(texture))
    self.size = (0, 0)

  def delete(self, gl) -> None:
    gl.glDeleteFramebuffers(1, C.byref(self.framebuffer))
    for texture in (self.color, *self.planes):
      gl.glDeleteTextures(1, C.byref(texture))


def _bind(library, signatures) -> None:
  for name, (result, args) in signatures.items():
    function = getattr(library, name)
    function.restype, function.argtypes = result, args


class _Context:
  """The EGL context and GL calls; used only on the worker thread."""

  def __init__(self):
    self.display = self.context = self.surface = self.gbm_device = None
    self.drm_fd: int | None = None
    self._programs: dict[str, tuple[int, dict[str, int]]] = {}
    self._targets: dict[str, _Target] = {}
    try:
      self._open()
    except BaseException:
      self.close()
      raise

  def _open(self) -> None:
    egl = self.egl = C.CDLL("libEGL.so")  # CDLL calls release the GIL, so a wait here never holds up the renderer
    _bind(egl, {
      "eglGetDisplay": (C.c_void_p, [C.c_void_p]),
      "eglInitialize": (C.c_uint, [C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_int)]),
      "eglBindAPI": (C.c_uint, [C.c_uint]),
      "eglChooseConfig": (C.c_uint, [C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_void_p), C.c_int, C.POINTER(C.c_int)]),
      "eglCreatePbufferSurface": (C.c_void_p, [C.c_void_p, C.c_void_p, C.POINTER(C.c_int)]),
      "eglCreateContext": (C.c_void_p, [C.c_void_p, C.c_void_p, C.c_void_p, C.POINTER(C.c_int)]),
      "eglQueryContext": (C.c_uint, [C.c_void_p, C.c_void_p, C.c_int, C.POINTER(C.c_int)]),
      "eglMakeCurrent": (C.c_uint, [C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p]),
      "eglDestroySurface": (C.c_uint, [C.c_void_p, C.c_void_p]),
      "eglDestroyContext": (C.c_uint, [C.c_void_p, C.c_void_p]),
      "eglTerminate": (C.c_uint, [C.c_void_p]),
      "eglGetError": (C.c_int, []),
    })
    gbm = self.gbm = C.CDLL("libgbm.so")
    _bind(gbm, {"gbm_create_device": (C.c_void_p, [C.c_int]), "gbm_device_destroy": (None, [C.c_void_p])})
    self.drm_fd = os.open(RENDER_NODE, os.O_RDWR | os.O_CLOEXEC)  # the render node: no DRM master, no scanout
    self.gbm_device = gbm.gbm_create_device(self.drm_fd)
    self._check(self.gbm_device, "GBM device")
    self.display = egl.eglGetDisplay(self.gbm_device)
    major, minor, count, config = C.c_int(), C.c_int(), C.c_int(), C.c_void_p()
    self._check(egl.eglInitialize(self.display, C.byref(major), C.byref(minor)), "initialize")
    self._check(egl.eglBindAPI(EGL_OPENGL_ES_API), "bind GLES")
    attrs = (C.c_int * 13)(0x3033, 1, 0x3040, 0x0040, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8, EGL_NONE)  # PBUFFER, ES3, RGBA8888
    self._check(egl.eglChooseConfig(self.display, attrs, C.byref(config), 1, C.byref(count)) and count.value, "config")
    self.surface = egl.eglCreatePbufferSurface(self.display, config, (C.c_int * 5)(EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE))
    self._check(self.surface, "pbuffer")
    # LOW priority, as the GPU car view used: the driving models come first.
    self.context = egl.eglCreateContext(self.display, config, None, (C.c_int * 5)(
      EGL_CONTEXT_CLIENT_VERSION, 3, EGL_CONTEXT_PRIORITY_LEVEL_IMG, EGL_CONTEXT_PRIORITY_LOW_IMG, EGL_NONE))
    self._check(self.context, "LOW-priority context")
    priority = C.c_int(-1)
    self._check(egl.eglQueryContext(self.display, self.context, EGL_CONTEXT_PRIORITY_LEVEL_IMG, C.byref(priority)), "query priority")
    if priority.value != EGL_CONTEXT_PRIORITY_LOW_IMG:
      raise RuntimeError(f"PiP GPU context priority is not LOW ({priority.value:#x})")
    self._check(egl.eglMakeCurrent(self.display, self.surface, self.surface, self.context), "make current")

    gl = self.gl = C.CDLL("libGLESv2.so")
    uint_p = C.POINTER(C.c_uint)
    _bind(gl, {
      "glGenTextures": (None, [C.c_int, uint_p]), "glDeleteTextures": (None, [C.c_int, uint_p]),
      "glBindTexture": (None, [C.c_uint, C.c_uint]), "glActiveTexture": (None, [C.c_uint]),
      "glTexParameteri": (None, [C.c_uint, C.c_uint, C.c_int]),
      "glTexImage2D": (None, [C.c_uint, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int, C.c_uint, C.c_uint, C.c_void_p]),
      "glGenFramebuffers": (None, [C.c_int, uint_p]), "glDeleteFramebuffers": (None, [C.c_int, uint_p]),
      "glBindFramebuffer": (None, [C.c_uint, C.c_uint]),
      "glFramebufferTexture2D": (None, [C.c_uint, C.c_uint, C.c_uint, C.c_uint, C.c_int]),
      "glCheckFramebufferStatus": (C.c_uint, [C.c_uint]),
      "glCreateShader": (C.c_uint, [C.c_uint]), "glShaderSource": (None, [C.c_uint, C.c_int, C.POINTER(C.c_char_p), C.c_void_p]),
      "glCompileShader": (None, [C.c_uint]), "glGetShaderiv": (None, [C.c_uint, C.c_uint, C.POINTER(C.c_int)]),
      "glGetShaderInfoLog": (None, [C.c_uint, C.c_int, C.c_void_p, C.c_char_p]), "glDeleteShader": (None, [C.c_uint]),
      "glCreateProgram": (C.c_uint, []), "glAttachShader": (None, [C.c_uint, C.c_uint]),
      "glBindAttribLocation": (None, [C.c_uint, C.c_uint, C.c_char_p]), "glLinkProgram": (None, [C.c_uint]),
      "glGetProgramiv": (None, [C.c_uint, C.c_uint, C.POINTER(C.c_int)]),
      "glGetProgramInfoLog": (None, [C.c_uint, C.c_int, C.c_void_p, C.c_char_p]),
      "glDeleteProgram": (None, [C.c_uint]), "glUseProgram": (None, [C.c_uint]),
      "glGetUniformLocation": (C.c_int, [C.c_uint, C.c_char_p]),
      "glUniform1i": (None, [C.c_int, C.c_int]), "glUniform1f": (None, [C.c_int, C.c_float]),
      "glUniform2f": (None, [C.c_int, C.c_float, C.c_float]), "glUniform3f": (None, [C.c_int, C.c_float, C.c_float, C.c_float]),
      "glVertexAttribPointer": (None, [C.c_uint, C.c_int, C.c_uint, C.c_ubyte, C.c_int, C.c_void_p]),
      "glEnableVertexAttribArray": (None, [C.c_uint]),
      "glViewport": (None, [C.c_int] * 4), "glDisable": (None, [C.c_uint]),
      "glClearColor": (None, [C.c_float] * 4), "glClear": (None, [C.c_uint]),
      "glDrawArrays": (None, [C.c_uint, C.c_int, C.c_int]),
      "glPixelStorei": (None, [C.c_uint, C.c_int]),
      "glReadPixels": (None, [C.c_int] * 4 + [C.c_uint, C.c_uint, C.c_void_p]),
      "glGetError": (C.c_uint, []),
    })
    self._quad = (C.c_float * 8)(-1, -1, 1, -1, -1, 1, 1, 1)

  def _check(self, value, operation: str) -> None:
    if not value:
      raise RuntimeError(f"PiP GPU {operation} failed: {self.egl.eglGetError():#x}")

  def _program(self, shape: str) -> tuple[int, dict[str, int]]:
    if shape not in self._programs:
      gl = self.gl
      program = gl.glCreateProgram()
      for kind, source in ((GL_VERTEX_SHADER, VERTEX_SHADER), (GL_FRAGMENT_SHADER, fragment_shader(shape))):
        shader = gl.glCreateShader(kind)
        gl.glShaderSource(shader, 1, (C.c_char_p * 1)(source.encode()), None)
        gl.glCompileShader(shader)
        status = C.c_int(0)
        gl.glGetShaderiv(shader, GL_COMPILE_STATUS, C.byref(status))
        if not status.value:
          log = C.create_string_buffer(2048)
          gl.glGetShaderInfoLog(shader, 2048, None, log)
          gl.glDeleteShader(shader)
          gl.glDeleteProgram(program)
          raise RuntimeError(f"PiP GPU shader: {log.value.decode(errors='replace')}")
        gl.glAttachShader(program, shader)
        gl.glDeleteShader(shader)
      gl.glBindAttribLocation(program, 0, b"aPos")
      gl.glLinkProgram(program)
      status = C.c_int(0)
      gl.glGetProgramiv(program, GL_LINK_STATUS, C.byref(status))
      if not status.value:
        log = C.create_string_buffer(2048)
        gl.glGetProgramInfoLog(program, 2048, None, log)
        gl.glDeleteProgram(program)
        raise RuntimeError(f"PiP GPU program: {log.value.decode(errors='replace')}")
      names = ("texture0", "texture1", "uCropMin", "uCropSize", "uFlipX", "uGain", "uSaturation", "uHighlight", "uRectSize")
      self._programs[shape] = (program, {name: gl.glGetUniformLocation(program, name.encode()) for name in names})
    return self._programs[shape]

  def _upload(self, texture: C.c_uint, plane: np.ndarray, internal: int, layout: int) -> None:
    gl = self.gl
    height, width = plane.shape[0], plane.shape[1] // (2 if layout == GL_RG else 1)  # RG8: two bytes a texel
    gl.glBindTexture(GL_TEXTURE_2D, texture)
    gl.glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
    gl.glTexImage2D(GL_TEXTURE_2D, 0, internal, width, height, 0, layout, GL_UNSIGNED_BYTE, plane.ctypes.data)
    for name, value in ((GL_TEXTURE_MIN_FILTER, GL_LINEAR), (GL_TEXTURE_MAG_FILTER, GL_LINEAR),
                        (GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE), (GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)):
      gl.glTexParameteri(GL_TEXTURE_2D, name, value)

  def draw(self, job: _Job) -> np.ndarray:
    gl = self.gl
    program, uniforms = self._program(job.shape)
    if job.slot not in self._targets:
      self._targets[job.slot] = _Target(gl)
    target = self._targets[job.slot]
    self._upload(target.planes[0], job.luma, GL_R8, GL_RED)
    self._upload(target.planes[1], job.chroma, GL_RG8, GL_RG)
    width, height = job.width, job.height
    gl.glBindFramebuffer(GL_FRAMEBUFFER, target.framebuffer)
    try:
      if target.size != (width, height):
        gl.glBindTexture(GL_TEXTURE_2D, target.color)
        gl.glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, width, height, 0, GL_RGBA, GL_UNSIGNED_BYTE, None)
        gl.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, target.color, 0)
        if gl.glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE:
          raise RuntimeError("PiP GPU framebuffer incomplete")
        target.size = (width, height)
      gl.glViewport(0, 0, width, height)
      gl.glDisable(GL_BLEND)
      gl.glClearColor(0, 0, 0, 0)
      gl.glClear(GL_COLOR_BUFFER_BIT)
      gl.glUseProgram(program)
      for unit, texture, name in ((0, target.planes[0], "texture0"), (1, target.planes[1], "texture1")):
        gl.glActiveTexture(GL_TEXTURE0 + unit)
        gl.glBindTexture(GL_TEXTURE_2D, texture)
        gl.glUniform1i(uniforms[name], unit)
      gl.glUniform2f(uniforms["uCropMin"], *job.crop_min)
      gl.glUniform2f(uniforms["uCropSize"], *job.crop_size)
      gl.glUniform1i(uniforms["uFlipX"], 1 if job.invert else 0)
      gl.glUniform3f(uniforms["uGain"], *job.gains)
      gl.glUniform1f(uniforms["uSaturation"], job.saturation)
      if uniforms["uHighlight"] >= 0:
        gl.glUniform1f(uniforms["uHighlight"], 1.0 if job.highlight else 0.0)
      if uniforms["uRectSize"] >= 0:
        gl.glUniform2f(uniforms["uRectSize"], float(width), float(height))
      gl.glVertexAttribPointer(0, 2, GL_FLOAT, 0, 0, self._quad)
      gl.glEnableVertexAttribArray(0)
      gl.glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
      pixels = np.empty((height, width, 4), dtype=np.uint8)
      gl.glPixelStorei(GL_PACK_ALIGNMENT, 4)
      gl.glReadPixels(0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE, pixels.ctypes.data)  # waits for the GPU
    finally:
      gl.glBindFramebuffer(GL_FRAMEBUFFER, 0)
    error = gl.glGetError()
    if error:
      raise RuntimeError(f"PiP GPU draw failed: GL error {error:#x}")
    return pixels

  def close(self) -> None:
    if self.display and self.context:
      for target in self._targets.values():
        target.delete(self.gl)
      self._targets.clear()
      for program, _ in self._programs.values():
        self.gl.glDeleteProgram(program)
      self._programs.clear()
    if self.display:
      self.egl.eglMakeCurrent(self.display, None, None, None)
      if self.context:
        self.egl.eglDestroyContext(self.display, self.context)
      if self.surface:
        self.egl.eglDestroySurface(self.display, self.surface)
      self.egl.eglTerminate(self.display)
    self.display = self.context = self.surface = None
    if self.gbm_device:
      self.gbm.gbm_device_destroy(self.gbm_device)
      self.gbm_device = None
    if self.drm_fd is not None:
      os.close(self.drm_fd)
      self.drm_fd = None


class GpuPip:
  """Bubbles drawn on a worker thread's GLES context; close() when the PiP renderer closes.

  submit() a bubble, then collect() it when the GPU is done; one bubble in flight per slot (a side)."""

  def __init__(self):
    self._jobs: queue.SimpleQueue = queue.SimpleQueue()
    self._lock = threading.Condition()
    self._pending: dict[str, tuple[int, int]] = {}  # slot: (job id, submit time) of its bubble in flight
    self._done: dict[str, tuple] = {}               # slot: (key, pixels, submit time, finish time)
    self._error: BaseException | None = None
    self._next_id = 0
    self.ready = False  # the context is open and both shapes compiled: until then a bubble would only wait in the queue
    # The context opens and compiles both shapes on the worker: a bubble asked for meanwhile waits in the queue.
    self._thread = threading.Thread(target=self._run, name="pip_gpu", daemon=True)
    self._thread.start()

  def _run(self) -> None:
    try:
      context = _Context()
    except BaseException as error:  # reported to the caller, which falls back to the CPU
      with self._lock:
        self._error = error
        self._lock.notify_all()
      return
    try:
      for shape in ("bubble", "curved"):
        context._program(shape)
      self.ready = True
      while (job := self._jobs.get()) is not None:
        if not self._current(job):
          continue  # discarded, or its slot was reopened since: not worth GPU time
        try:
          pixels = context.draw(job)
        except BaseException as error:
          with self._lock:
            self._error = error
            self._lock.notify_all()
          break
        with self._lock:
          # Only this job's own completion clears its slot: one discarded meanwhile leaves the new job alone.
          if self._pending.get(job.slot, (None,))[0] == job.job_id:
            self._done[job.slot] = (job.key, pixels, job.submitted_ns, time.monotonic_ns())
            del self._pending[job.slot]
          self._lock.notify_all()
    finally:
      context.close()

  def _current(self, job: _Job) -> bool:
    with self._lock:
      return self._pending.get(job.slot, (None,))[0] == job.job_id

  def _raise_if_failed(self) -> None:
    if self._error is not None:
      raise RuntimeError(f"PiP GPU failed: {self._error}")

  def pending(self, slot: str) -> bool:
    with self._lock:
      return slot in self._pending

  def submit(self, slot: str, key, frame, width: int, height: int, shape: str, crop_x: float, crop_y: float, crop_size: float,
             invert: bool, gain, saturation: float, highlight: bool = False) -> None:
    """Start drawing a bubble; collect() it once the GPU is done. The frame is read before this returns.

    ValueError: this frame cannot be drawn here (the CPU can try it). RuntimeError: the GPU path failed."""
    self._raise_if_failed()
    try:
      stride, frame_width, frame_height, uv_offset = int(frame.stride), int(frame.width), int(frame.height), int(frame.uv_offset)
      data = np.frombuffer(frame.data, dtype=np.uint8)
    except (AttributeError, TypeError, ValueError) as error:
      raise ValueError(f"PiP GPU: unusable camera frame ({error})") from error
    if not 0 < frame_width <= stride or frame_height <= 0 or stride % 2 or frame_height % 2 or \
       uv_offset < stride * frame_height or data.size < uv_offset + stride * (frame_height // 2):
      raise ValueError("PiP GPU: unusable camera frame")
    # The crop and a pixel around it for the bilinear taps, on even bounds so the chroma rows line up.
    x0, y0 = max(0, int(crop_x) - 2) & ~1, max(0, int(crop_y) - 2) & ~1
    x1 = min(frame_width, (int(np.ceil(crop_x + crop_size)) + 3) & ~1)
    y1 = min(frame_height, (int(np.ceil(crop_y + crop_size)) + 3) & ~1)
    if x1 <= x0 or y1 <= y0:
      raise ValueError("PiP GPU: crop outside the camera frame")
    luma = np.ascontiguousarray(data[:stride * frame_height].reshape(frame_height, stride)[y0:y1, x0:x1])
    chroma = np.ascontiguousarray(data[uv_offset:uv_offset + stride * (frame_height // 2)].reshape(frame_height // 2, stride)
                                  [y0 // 2:y1 // 2, x0:x1])
    region_width, region_height = float(x1 - x0), float(y1 - y0)
    gains = (np.asarray(gain, dtype=np.float64) ** (1 / 1.28)).tolist()  # applied after the gamma, as on the comma's own PiP
    now = time.monotonic_ns()
    with self._lock:
      if slot in self._pending:
        raise RuntimeError("PiP GPU: previous bubble not collected")
      self._next_id += 1
      job_id = self._next_id
      self._pending[slot] = (job_id, now)
      self._done.pop(slot, None)
    self._jobs.put(_Job(slot, key, luma, chroma, width, height, shape, ((crop_x - x0) / region_width, (crop_y - y0) / region_height),
                        (crop_size / region_width, crop_size / region_height), bool(invert), (gains[0], gains[1], gains[2]),
                        float(saturation), bool(highlight), now, job_id))

  def collect(self, slot: str, timeout_ns: int = 0) -> tuple[object, np.ndarray, int, int] | None:
    """The submitted bubble's (key, premultiplied RGBA top row first, submit time, finish time) once drawn, else None.

    Waits up to timeout_ns. RuntimeError when a bubble is stuck past STUCK_NS or the GPU failed."""
    deadline = time.monotonic_ns() + timeout_ns
    with self._lock:
      while True:
        self._raise_if_failed()
        if slot in self._done:
          return self._done.pop(slot)
        if (pending := self._pending.get(slot)) is None:
          return None
        submitted, now = pending[1], time.monotonic_ns()
        if now - submitted > STUCK_NS:
          raise RuntimeError("PiP GPU: a bubble did not finish")
        if now >= deadline:
          return None
        self._lock.wait((deadline - now) / 1e9)

  def discard(self) -> None:
    """Forget every bubble in flight (the PiP was hidden): none is collected later."""
    with self._lock:
      self._pending.clear()
      self._done.clear()

  def render(self, frame, width: int, height: int, shape: str, crop_x: float, crop_y: float, crop_size: float,
             invert: bool, gain, saturation: float, highlight: bool = False) -> np.ndarray:
    """One bubble, waiting for it: the bubble's premultiplied RGBA (height x width x 4, top row first)."""
    self.submit("render", None, frame, width, height, shape, crop_x, crop_y, crop_size, invert, gain, saturation, highlight)
    done = self.collect("render", STUCK_NS)
    if done is None:
      raise RuntimeError("PiP GPU: a bubble did not finish")
    return done[1]

  def close(self, wait_s: float = 0.0) -> None:
    """Retire the worker: it closes its context on its own thread, so the caller need not wait (wait_s bounds it)."""
    self.discard()
    if self._thread.is_alive():
      self._jobs.put(None)
      if wait_s > 0:
        self._thread.join(wait_s)
