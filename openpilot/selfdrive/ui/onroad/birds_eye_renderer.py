"""Birds-eye view of the model's road, plan and leads: a 3D chase camera above and behind the car.

The road is drawn by raylib through a camera matrix (birds_eye_math.view_params): for the ground pass the camera
is raylib's modelview, so road fill, lane lines, edges, path, shadows and the ego's glow are plain 2D raylib
shapes in meters (x forward, y right) that the GPU projects onto the ground plane. Their geometry is resampled
onto one forward-distance grid, built once per model frame and replayed from cache; the camera moving (the
speed zoom gliding) changes one matrix and rebuilds nothing. Cars are low-poly bodies whose few dozen vertices
go through the same matrix on the CPU, drawn as flat-shaded fans in painter's order, so no depth buffer is used.
Labels and the speed-limit sign are ordinary 2D drawing in pixels.

The look is StarPilot's: a solid black background, no gradients, labels as outlined text like the camera's lead info,
and the overlay card in the StarPilot widget wash.

Drawing cost: a frame issues O(ribbons) C calls, not O(vertices). Each road edge, lane line and the road fill is
one single-coloured DrawTriangleStrip per valid run (each line ends at its own distance, bem.line_rows) and the
path is one strip, both ending in a hard cut; with SOFT_ENDS on (it is off) a few constant-alpha strips step
through a soft end instead. Only the per-row color modes (experimental accel tint, rainbow, color gradient) replay per-vertex
quads, for the path alone. A car is one DrawTriangleFan per face that looks toward the camera (about ten).
"""
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
import ctypes
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import chain, repeat, starmap
import math
import operator
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np

from opendbc.car.honda.camera_objects import CAMERA_TRACK_ID_BASE
from openpilot.selfdrive.ui.onroad import birds_eye_gpu as beg
from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.selfdrive.ui.onroad import birds_eye_worker as bew
from openpilot.selfdrive.ui.onroad.birds_eye_lanes import LaneGuide, LaneSplit
from openpilot.selfdrive.ui.onroad.birds_eye_objects import LeadCourses, ObjectLayer, cross_streets
from openpilot.starpilot.navigation import traffic
from openpilot.starpilot.render_objects.classes import HYDRANT, STOP_SIGN as CAMERA_STOP, TRAFFIC_LIGHT, VEHICLE
from openpilot.selfdrive.ui.onroad.birds_eye_worker import MAP_CELL, MAP_DECK_KEY, MAP_DECK_LEVELS, MAP_EDGE_KEY, \
  MAP_TUNNEL_KEY, key_order, line_keys
from openpilot.starpilot.ui.raylib import native_library_path, rl
from openpilot.system.ui.lib.shader_polygon import Gradient
from openpilot.system.ui.widgets import Widget

try:
  # The road's ribbons and the ground's triangle lists in one native pass each; the NumPy below is the fallback.
  from openpilot.starpilot.ui.native._ribbon import ground_triangles as _native_ground, ribbon_strips as _native_strips
except ImportError:
  _native_ground = _native_strips = None
try:
  from openpilot.starpilot.ui.native._ribbon import map_cells_shown as _native_cells_shown, map_tile_triangles as _native_map_tile
except ImportError:
  _native_cells_shown = _native_map_tile = None
try:
  from openpilot.starpilot.ui.native._ribbon import cars as _native_cars  # _cars' software pass in one native call
  from openpilot.starpilot.ui.native._ribbon import path_geometry as _native_path  # _build_path's rows and sides
except ImportError:
  _native_cars = _native_path = None


class _CColor(ctypes.Structure):
  _fields_ = [(channel, ctypes.c_ubyte) for channel in "rgba"]


class _CMatrix(ctypes.Structure):
  """raylib's Matrix: its 16 floats in memory order are the rows of the matrix as written on paper."""
  _fields_ = [(f"m{i}", ctypes.c_float) for i in (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15)]


class _Raw:
  """The C functions of the raylib library the UI runs on, looked up by name in that same library (as the native
  extension does), so an op replays a point buffer and a prebuilt Color with no argument conversion. The nanobind
  bindings have no rlColor4ub, back-face culling or modelview calls, and their strip and fan calls take a Python
  sequence."""

  def __init__(self, path: str):
    library = ctypes.CDLL(path)

    def bind(name: str, *argtypes, restype=None):
      function = getattr(library, name)
      function.argtypes, function.restype = argtypes, restype
      return function

    integer, color = ctypes.c_int, _CColor
    self.DrawTriangleStrip = bind("DrawTriangleStrip", ctypes.c_void_p, integer, color)
    self.DrawTriangleFan = bind("DrawTriangleFan", ctypes.c_void_p, integer, color)
    self.rlColor4ub = bind("rlColor4ub", *[ctypes.c_ubyte] * 4)
    self.rlVertex2f = bind("rlVertex2f", ctypes.c_float, ctypes.c_float)
    self.rlTexCoord2f = bind("rlTexCoord2f", ctypes.c_float, ctypes.c_float)
    self.rlBegin = bind("rlBegin", integer)
    self.rlEnd = bind("rlEnd")
    self.rlSetTexture = bind("rlSetTexture", ctypes.c_uint)
    self.rlGetTextureIdDefault = bind("rlGetTextureIdDefault", restype=ctypes.c_uint)
    self.rlDisableBackfaceCulling = bind("rlDisableBackfaceCulling")
    self.rlEnableBackfaceCulling = bind("rlEnableBackfaceCulling")
    self.rlDrawRenderBatchActive = bind("rlDrawRenderBatchActive")
    self.rlGetMatrixModelview = bind("rlGetMatrixModelview", restype=_CMatrix)
    self.rlGetMatrixTransform = bind("rlGetMatrixTransform", restype=_CMatrix)
    self.rlSetMatrixModelview = bind("rlSetMatrixModelview", _CMatrix)
    self.rlPushMatrix = bind("rlPushMatrix")
    self.rlPopMatrix = bind("rlPopMatrix")
    self.rlLoadIdentity = bind("rlLoadIdentity")
    self.rlMultMatrixf = bind("rlMultMatrixf", ctypes.POINTER(ctypes.c_float))


_raw = _Raw(native_library_path)


class _Gpu3d:
  """rlgl's vertex-buffer, shader and depth calls, for the building meshes (uploaded once, drawn in one call per
  tile with depth testing). Bound on first use; a library without them leaves the buildings out."""
  RL_FLOAT, RL_UNSIGNED_BYTE = 0x1406, 0x1401
  UNIFORM_VEC4, UNIFORM_INT = 3, 4
  GL_DEPTH_BUFFER_BIT = 0x100

  def __init__(self, path: str):
    library = ctypes.CDLL(path)
    def bind(name, *argtypes, restype=None):
      function = getattr(library, name)
      function.argtypes, function.restype = argtypes, restype
      return function
    u, i, b, p = ctypes.c_uint, ctypes.c_int, ctypes.c_bool, ctypes.c_void_p
    self.load_vao = bind("rlLoadVertexArray", restype=u)
    self.load_vbo = bind("rlLoadVertexBuffer", p, i, b, restype=u)
    self.attribute = bind("rlSetVertexAttribute", u, i, i, b, i, i)
    self.enable_attribute = bind("rlEnableVertexAttribute", u)
    self.enable_vao = bind("rlEnableVertexArray", u, restype=b)
    self.disable_vao = bind("rlDisableVertexArray")
    self.enable_vbo = bind("rlEnableVertexBuffer", u)
    self.disable_vbo = bind("rlDisableVertexBuffer")
    self.draw_arrays = bind("rlDrawVertexArray", i, i)
    self.unload_vao = bind("rlUnloadVertexArray", u)
    self.unload_vbo = bind("rlUnloadVertexBuffer", u)
    self.shader_id = bind("rlGetShaderIdDefault", restype=u)
    self.enable_shader = bind("rlEnableShader", u)
    self.disable_shader = bind("rlDisableShader")
    self.uniform_location = bind("rlGetLocationUniform", u, ctypes.c_char_p, restype=i)
    self.uniform = bind("rlSetUniform", i, p, i, i)
    self.uniform_matrix = bind("rlSetUniformMatrix", i, _CMatrix)
    self.projection = bind("rlGetMatrixProjection", restype=_CMatrix)
    self.depth_on = bind("rlEnableDepthTest")
    self.depth_off = bind("rlDisableDepthTest")
    self.texture_slot = bind("rlActiveTextureSlot", i)
    self.enable_texture = bind("rlEnableTexture", u)
    self.disable_texture = bind("rlDisableTexture")
    self.default_texture = bind("rlGetTextureIdDefault", restype=u)
    self.gl_clear = None
    import sys
    for name in (path, None, "/System/Library/Frameworks/OpenGL.framework/OpenGL", "libGLESv2.so.2", "libGLESv2.so", "libGL.so.1"):
      try:
        clear = ctypes.CDLL(name).glClear
      except (OSError, AttributeError):
        continue
      clear.argtypes, clear.restype = (u,), None
      self.gl_clear = clear
      self.gl_get_integer = ctypes.CDLL(name).glGetIntegerv
      self.gl_get_integer.argtypes, self.gl_get_integer.restype = (u, ctypes.POINTER(ctypes.c_int)), None
      break
    if self.gl_clear is None:
      raise OSError(f"no glClear on {sys.platform}")
    shader = self.shader_id()
    self.loc_mvp = self.uniform_location(shader, b"mvp")
    self.loc_color = self.uniform_location(shader, b"colDiffuse")
    self.loc_texture = self.uniform_location(shader, b"texture0")

  def depth_bits(self) -> int:
    """The bound framebuffer's depth bits, or -1 where the query is not supported (a desktop core profile)."""
    value = ctypes.c_int(-1)
    self.gl_get_integer(0x0D56, ctypes.byref(value))  # GL_DEPTH_BITS
    return value.value

  def upload(self, positions: np.ndarray, colors: np.ndarray) -> tuple:
    """(vao, position vbo, color vbo, vertex count) for a triangle list."""
    positions = np.ascontiguousarray(positions, dtype=np.float32)
    colors = np.ascontiguousarray(colors, dtype=np.uint8)
    vao = self.load_vao()
    self.enable_vao(vao)
    pos = self.load_vbo(positions.ctypes.data, positions.nbytes, False)
    self.attribute(0, 3, self.RL_FLOAT, False, 0, 0)
    self.enable_attribute(0)
    col = self.load_vbo(colors.ctypes.data, colors.nbytes, False)
    self.attribute(3, 4, self.RL_UNSIGNED_BYTE, True, 0, 0)
    self.enable_attribute(3)
    self.disable_vao()
    return vao, pos, col, len(positions)

  def bind(self, gpu) -> None:
    vao, pos, col, _ = gpu
    if vao and self.enable_vao(vao):
      return
    self.enable_vbo(pos)
    self.attribute(0, 3, self.RL_FLOAT, False, 0, 0)
    self.enable_attribute(0)
    self.enable_vbo(col)
    self.attribute(3, 4, self.RL_UNSIGNED_BYTE, True, 0, 0)
    self.enable_attribute(3)

  def release(self, gpu) -> None:
    vao, pos, col, _ = gpu
    if vao:
      self.unload_vao(vao)
    self.unload_vbo(pos)
    self.unload_vbo(col)


_gpu3d: _Gpu3d | bool | None = None  # None: not tried yet; False: unavailable


def _gpu() -> _Gpu3d | None:
  global _gpu3d
  if _gpu3d is None:
    try:
      _gpu3d = _Gpu3d(native_library_path)
    except (OSError, AttributeError):
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("3D drive render: no GPU vertex buffers, buildings off")
      _gpu3d = False
  return _gpu3d or None


GPU_RENDER = False  # prototype: True draws through birds_eye_gpu (one shader, a few draw calls a frame) where the GL context allows

_gpu_pass_state: beg.GpuPass | bool | None = None  # None: not tried yet; False: unavailable


def _gpu_pass() -> beg.GpuPass | None:
  """The shader pass, once a GL context is current (rlgl has made its default shader); None where it cannot run."""
  global _gpu_pass_state
  if _gpu_pass_state is None:
    default_shader = getattr(rl, 'rl_get_shader_id_default', None)
    if default_shader is None or not default_shader():
      return None  # no GL context (tests, or before the window opens): asked again next frame
    try:
      _gpu_pass_state = beg.GpuPass(native_library_path)
    except (OSError, AttributeError, RuntimeError):
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("3D drive render: GPU pass unavailable, drawing through raylib's batch")
      _gpu_pass_state = False
  return _gpu_pass_state or None

EGO_FRONT = 1.5      # meters from the camera to the ego front bumper
EGO_LENGTH = 4.6     # car bodies are 4.6 x 1.9 m, true to the road's scale
EGO_WIDTH = 1.9
LEAD_LENGTH = 4.6
LEAD_WIDTH = 1.9
PATH_WIDTH = 1.7
LANE_WIDTH = 0.14
EDGE_WIDTH = 0.28
MODEL_LEAD_PROB = 0.5
LEAD_TWIN_RANGE = 0.25  # share of a lead's distance by which the camera's own range for the same car may differ
SMOOTHING = 0.55     # blend toward each new model frame
LEAD_SMOOTHING = 0.5
OBJECT_CAR = (174, 178, 183)
OBJECT_CAR_ALPHA = 0.94
LEAD_POSE_STEP = 0.04     # m: lead bodies are drawn on this grid (well under a pixel at their distance)
LEAD_BRAKE_ACCEL = -1.5   # m/s^2: a radar lead decelerating harder than this lights its brake lights
STOP_LINE_RANGE = (8.0, 80.0)  # m: a planned stop shows as a road line between these distances
STOP_LINE_FRAMES = 3          # model frames a planned stop must persist before its line shows
STOP_LINE_DEPTH = 1.2         # m, the line's depth along the road
STOP_LINE_PX = 30             # its least depth on screen, so it reads far away
STOP_LINE = (240, 242, 248)
PLAN_TINT_MIN = 0.4           # m/s^2: a plan braking less than this leaves the path one color
PLAN_TINT_FULL = 2.0          # m/s^2: braking this hard turns the path fully warm
PLAN_SLOW = np.array((255, 176, 46))
NAV_ARROW = (250, 251, 255)
NAV_LANE_LENGTH = 5.5        # m, each lane-guidance arrow
NAV_LANE_SIDE = 0.23         # of its length: how far a turning arrow's stem stands off the lane's middle
NAV_BENDS = {'straight': 0.0, 'slightright': 0.6, 'right': 1.35, 'sharpright': 2.2, 'uturn': -2.8,
             'slightleft': -0.6, 'left': -1.35, 'sharpleft': -2.2}  # rad, right-positive
NAV_NO_ARROW = {'arrive', 'depart', 'notification', 'new name', 'continue'}
# Every map road is one lane wide and one quiet gray, with the car's own lane highlighted below overpasses.
MAP_ROAD = (34, 40, 50)
MAP_FILL = dict.fromkeys(range(5), MAP_ROAD)
OWN_ROAD = (70, 77, 93)
MAP_TUNNEL = dict.fromkeys(range(5), (27, 31, 40))
MAP_DECK_LIFT = 3             # a bridge deck is this much lighter than its class's ground fill, per level
# A bridge deck's edge is the ground's own color: a thin gap in the road it crosses, and nothing anywhere else. A road then
# runs on over its bridges as one ribbon, not a slab laid on top (after DECK_CONTINUOUS in trung791997's honda-hu-dash-map).
MAP_DECK_SHADOW = (20, 24, 32)
MAP_OVERPASS_ALPHA = 0.6      # a deck crossing over the car's road is this see-through, so the car's road shows under it
HORIZON_FADE = 0.16           # share of the view's height above which the map fades into the background
MAP_ALPHA = 255
BUILDING_UPLOADS_PER_FRAME = 1
MAP_LOCK_LOST_S = 4.0         # s moving without a match to the model's road before the map hides again
MAP_FADE_S = 0.6              # s for the map to fade in or out
ROUTE_ALPHA = 190             # the navigation route over the map
ROUTE_WIDTH, ROUTE_STEP, ROUTE_MARGIN = 4.0, 2.0, 0.3  # m: its width, point spacing, and how far it may tuck under the road edge
EXIT_SIGN = (0, 112, 74)      # the green of a highway exit sign
MANEUVER_LOOKAHEAD_S = 8.0
EXIT_LOOKAHEAD_S = 30.0  # s ahead an exit sign appears, within EXIT_LOOKAHEAD_M
EXIT_LOOKAHEAD_M = (300.0, 1600.0)
EXIT_OUT_S, EXIT_IN_S = 1.0, 10.0  # s for an exit sign to follow the road edge outward, and back in
EXIT_SIDE_SPEED = 3.0  # m/s it moves sideways at most
MAP_LANE_ALPHA = 0.6          # lane lines added from mapd's lane count, beside the model's: fainter, as inferred
MAP_LANE_PROB = 0.3           # a model lane line this likely counts as a lane the model already shows
MAP_LANE_AT = 20.0            # m ahead where the room between the model's outer lines and the road edges is measured
CONTROL_RANGE = (-1.0, 100.0)  # m ahead of the bumper a stop sign, traffic light or yield sign from the map is shown
CONTROL_STOPPED_NEAR = -4.0   # m: the near limit while stopped
CONTROL_STOPPED_SPEED = 0.5   # m/s
CONTROL_ON_ROAD = 3.0         # m: only those this near a map line heading the car's way (MAP_MATCH_ANGLE): a side
                              # street's stop sign sits on the side street, before the crossing
CONTROL_PATH_Y = 10.0         # m: and only this near the driving path at that distance (not a cross street or parallel road)
CONTROL_MERGE = 25.0          # m: points of one kind this close are one intersection (signals on each approach)
CONTROL_MAX = 2               # at most this many, nearest first
CONTROL_RECHECK_S = 0.5       # s: which controls are on the car's road is worked out again this often (it barely changes)
CONTROL_STOP_SNAP = 20.0      # m: a stop sign or light this near the planned stop is drawn at the stop line
LIGHT_STATE_RANGE = 60.0      # m: within this the light shows what the driving model reads it as (red: it would stop)
CONTROL_SIGN_M = 2.2          # m: a marker's width on the ground scale, kept between the pixel limits below
CONTROL_SIDE_M = 3.2          # fallback half-width when neither map nor road edges are available
MARKER_EASE_S = 0.22          # s: a detected post eases to a new spot in its row (as _sign_x eases map signs)
MARKER_TURN_YAW = 0.08        # rad/s: turning this fast, or ...
MARKER_PATH_OFF = 4.0         # m: ... with the path passing this far outside the road those posts stand along, ...
MARKER_TURN_S = 1.5           # s: ... and for this long after, posts stay where they stand instead of lining up on the path
MARKER_STEP_MIN = 2.0         # m: posts seen closer together than this are drawn as if this far apart
SIGN_APART = 6.0              # m: in a turn, stop signs closer than this are one sign seen twice
STOP_SIGN_RED = (200, 24, 32)
YIELD_RED = (210, 30, 40)
LIGHT_HOUSING = (34, 36, 40)
LIGHT_LAMPS = ((255, 52, 40), (255, 182, 30), (40, 220, 110))
MAP_MATCH_Y = 25.0            # m: the car is snapped onto a map road at most this far to either side (GPS error)
MAP_MATCH_ANGLE = math.radians(30.0)  # and only onto one heading within this of the car's
MAP_TURN_SPEED = 0.3          # m/s: slower than this the car is not turning, whatever the model's yaw rate says
MAP_LEVEL_EVERY = 1.0          # s: how often the car's own road is checked for bridges ahead (three road lookups)
MAP_LEVEL_AHEAD = (0.0, 30.0, 60.0)  # m ahead where the car's own road is checked for rising onto a bridge
MAP_SNAP_TAU = 0.35            # s: the map's road is held on the car's lane; GPS wander is taken out this quickly
MAP_SLIDE_TAU = 1.5            # s: and it glides over with this time constant when that is another road or lane:
MAP_SLIDE_JUMP = 1.5           # m: one this far from the last,
MAP_SLIDE_CATCH_UP = 3.0       # s: for this long
MAP_SLIDE_X = 5.0              # m ahead: where the map's road is put on the lane
MAP_ASIDE_X = np.arange(5.0, 66.0, 10.0)  # m ahead: over this stretch it goes over to where that road's line steps aside
MAP_MATCH_EVERY_S = 0.09       # s: how often the car's road is matched; in between, the map eases on toward the last match
MAP_TURN_X = np.arange(5.0, 51.0, 5.0)  # m ahead: where its direction is compared with the lane's, ...
MAP_TURN_SPAN = 20.0           # ... over at least this many meters of lane
MAP_TURN_NOISE = 1.2e-3        # rad^2 s: how little a look at the lane says of the map's heading
MAP_TURN_DRIFT, MAP_TURN_PER_RAD = 3e-5, 1e-2  # rad^2 per s, and per rad the car turns: how the doubt in that heading grows
MAP_TURN_DOUBT = math.radians(10.0) ** 2  # rad^2: of a heading straight from GPS
MAP_TURN_MAX = math.radians(20.0)
MAP_BIAS_MAX = 14.0            # m: GPS is off by up to this; the car's road is looked for where that leaves it
MAP_OTHER_MAX = 10.0           # m: and one further off than this doesn't replace it, or it would soon be too far off itself
MAP_NARROW_M = 11.0            # m: a road the model sees wider than this is not a ramp or an alley (one lane, as a rule) ...
MAP_WIDER_M = 9.0              # ... when a bigger road runs this close to it
MAP_FITS_M = 1.0               # m (rms): while the car's road runs this much like its lane ahead, no other road is looked for
MAP_LOST_M = 3.5               # m (rms): one that differs more than this is not explained by the map's line stepping aside
MAP_FIT_X = np.array([10.0, 20.0, 30.0, 45.0, 60.0, 75.0, 90.0])  # both compared at these m ahead ...
MAP_FITS_BETTER_M, MAP_OTHER_ROAD_M = 1.5, 20.0  # ... and one that does so this much better over this many m driven is the car's
MAP_SPLIT_FOR, MAP_SPLIT_AGAINST = 0.5, 2.0  # times that far where the car's lane leads to it, or to the road followed (LaneSplit)
MAP_SPLIT_BESIDE = 1.0         # m the two run apart before that counts
MAP_SETTLE_S = 2.0             # s: just out of a turn the map goes straight to the new road
TURN_YAW = 0.2                 # rad/s: turning this hard, or ...
TURN_YAW_CUT = 0.06            # ... this hard where the path leaves the lane within TURN_CUT_M, is a turn off the road:
TURN_CUT_M = 15.0              # the model's lanes and edges ahead then belong to neither road, and fade
TURN_FADE_S = 0.35
TURN_LANE_M = 3.6              # m: the lane drawn along the path meanwhile
LANE_ON_AT = (0.6, 0.7, 0.8, 0.9, 1.0)  # of the highlighted lane's length: the points it is continued from along the map's road
TURN_MAX_V = 13.0              # m/s: faster than this it is a bend
MAP_JUMP_M = 2.0               # m: a match this far from the last one is another road, followed only once it has stayed ...
MAP_JUMP_AGREE_M = 1.5         # ... within this of itself ...
MAP_JUMP_CONFIRM_S = 1.0       # ... for this long
SLAB_MARGIN = 0.3              # m: the car's map-colored road reaches this far past its ego lane lines
MAP_LANE_ROOM, MAP_LANE_KEEP_ROOM = 0.75, 0.45  # lane widths of room before the edge: to add a map lane, to keep it
SLAB_MAX_WIDTH = 6.5           # m: lane lines further apart than this are not one lane: no highlight there
SLAB_TURN_SLOPE = 0.35         # a path leaving the lane at more than this (20 degrees) is a turn, not a lane change
SLAB_EASE = 0.3                # its sides move this share of the way to each new model frame's
GPU_MAP_ALIGN_RATE = 0.3      # per frame: the GPU map's road catches up with the car within a few frames
MAP_NEAR, MAP_NEAR_STEP = 80.0, 20.0  # m: segments considered when lining the map up, and how often they're re-picked
MAP_BEHIND = 25.0             # m of map kept behind the camera
PREVIEW_S = 2.0           # s: the lead preview's horizon (leadsV3 points are at t = 0, 2 .. 10 s)
PREVIEW_MIN = (1.5, 0.5)  # m: the preview is drawn only once the lead moves this far ahead/behind or across
# Lines narrower than this many pixels are widened to it: what the far end of the view shows. Near the car the
# meter widths are wider anyway.
LANE_MIN_PX = 3.0
EGO_LANE_MIN_PX = 3.5
EDGE_MIN_PX = 3.5
PATH_MIN_PX = 3.0
WIDTH_REFERENCE_STEP = 8.0  # m of zoom per width reference: the minimum widths are sized for the zoom rounded up to it
TAIL_STEP = 0.5             # m between rows in a ribbon's soft end
THIN_SOFT_ENDS = True       # inside each constant-alpha strip of a soft end, keep only grid rows and its end rows
SOFT_ENDS = False           # the path ends with a hard cut: it shows how far the car will go
ROAD_SOFT_ENDS = True       # lane lines, edges and the road fill fade out where they end instead of cutting off
ROAD_MIN_REACH = 55.0       # m: lane lines and edges reach at least this far (the model reports them when stopped),
                            # though the path may end much nearer
# model_renderer.MIN/MAX_DRAW_DISTANCE (not imported: that module needs Params and the UI state at import).
MIN_DRAW_DISTANCE = 10.0
MAX_DRAW_DISTANCE = 100.0
LABEL_PAD = 6.0
LABEL_SMOOTHING = 0.5   # per frame, toward the glyph-attached label position
LABEL_SNAP_PX = 80.0    # a jump larger than this (side flip, a new lead) is taken directly
SUBLABEL_SCALE = 0.62   # curve tag, relative to the distance label

LANE_HEADING_PROB = 0.3  # an ego lane line needs this probability to steer the lead glyph's heading
LAT_ACTIVE_LANE = (52, 216, 104)  # ego lane lines while lateral control is active
LANE_CENTERING_LANE = (0, 176, 220)  # = lane_feedback.BLUE, while the lane-centering correction applies

THROTTLE = ((159, 100, 245), (193, 153, 255))
NO_THROTTLE = ((187, 166, 220), (212, 194, 237))

BACKGROUND = (12, 16, 22)
GROUND = (24, 29, 38)                 # the land under the map near the car (_ground_plane)
ROAD = (54, 57, 66)                   # the road surface between the edges
PANEL_FILL = (20, 21, 22, 235)
PANEL_RADIUS = 28                     # px, the overlay panel's corner radius
LINE_ALPHA_STEP = 0.1                 # each line's soft end: strips within +/-5 % of a linear fade
PATH_ALPHA_STEP = 0.04                # the path's stepped fade: each strip within +/-2 % of the smooth alpha
LEAD_LATERAL_GATE = 1.6               # a lead within this of the path (m) ends it 1 m short of its rear bumper
LEAD_PATH_GAP = 1.0

GHOST_PRE = (190, 198, 212)           # lane-change ghost: preLaneChange
GHOST_GO = LAT_ACTIVE_LANE            # laneChangeStarting / laneChangeFinishing
GHOST_BLOCKED = (240, 84, 72)         # the blind spot on that side is set
CURVE_CANDIDATE = (138, 156, 184)     # curve tag: a candidate only
CURVE_CEILING = (222, 228, 240)       # a ceiling the planner is not using
CURVE_CONTROLLING = (246, 184, 64)    # = bem.CAUTION_LEAD: the curve ceiling is controlling
CURVE_PIN = 25.0                      # m ahead of the front bumper: the curve bar stays here; its tag gives the distance
CURVE_SHOW_MARGIN = 1.0               # m/s: an uncontrolling curve shows only this far below the current speed
STOP_RED = (240, 64, 56)
HARD_BRAKE_HZ = 2.0
GHOST_OUTLINE = 0.12                  # m, the lane-change ghost's outline width
SHADOW_ALPHA = 70
SHADOW_LAYERS = ((0.6, 0.18), (0.38, 0.22), (0.18, 0.3), (0.0, 0.35))  # (m beyond the body, share of SHADOW_ALPHA)
EGO_BODY, EGO_GLASS = (205, 212, 233), (39, 48, 72)
EGO_LIGHT, EGO_BRAKE = (174, 43, 60), (255, 57, 39)    # the ego's tail lights: idle (dim), braking (bright)
LEAD_GLASS, LEAD_LIGHT = (64, 70, 87), (113, 37, 43)
BRAKE_LIGHT_ACCEL = -0.7              # m/s^2: the ego's tail lights also light below this measured or commanded deceleration
BLINKER = (255, 168, 28)
BLINKER_HZ = 1.5
BLINKER_RADIUS = 0.11     # m, each lamp
TIRE = (24, 26, 32)
GPU_FOG_START, GPU_FOG_END = 0.62, 1.12  # the GPU pass fades the ground into the dark between these shares of the view's reach
GPU_FLOW_BASE, GPU_FLOW_RATE = 3.0, 0.35  # m/s: the engaged path's pulse flows ahead at base + rate * speed
PATH_GLOW_SPREAD, PATH_GLOW_ALPHA = 2.4, 0.22  # the path's halo: this many times its width, at this share of its alpha
SHADOW_GROW, SHADOW_SOFT, SHADOW_RADIUS = 0.12, 0.35, 0.55  # m: a car's soft shadow beyond its body, its blur, its corners
GPU_SHADOW_ALPHA = 150
PREVIEW_ALPHA = 160
UNDERGLOW = (0.55, 0.45, 0.9, 85)  # m beyond the ego's body, its blur, its corner rounding, alpha: the path color, engaged
BRAKE_GLOW = (0.9, 0.8, 1.1, 70)   # m half length and half width of the red light a braking car throws behind it, blur, alpha
GPU_ROUTE_WIDTH, GPU_ROUTE_ALPHA = 1.3, 150  # m: a thin line like a navigation app's, see-through
GPU_ROUTE_RGB, GPU_ROUTE_CASING = (130, 185, 255), (80, 130, 215)
GPU_ROUTE_CASING_WIDTH = 0.35                 # m of darker casing either side
TRAFFIC_RGB = {traffic.UNKNOWN: (136, 152, 176), traffic.CLEAR: GPU_ROUTE_RGB, traffic.SLOW: (255, 128, 44), traffic.JAM: (232, 58, 58)}
GPU_PATH_ALPHA = 0.8                          # the path, toned down: the map is the context, the path a guide on it
ROAD_NAME_ALPHA = 200
STREET_LABEL_MAX = 3            # cross streets named on the map at once, nearest first
STREET_LABEL_RECHECK_S = 0.5    # s: which streets are named is worked out again this often; positions follow every frame
STREET_LABEL_NEAR = 4.0         # m ahead of the car where labels start
STREET_LABEL_FAR = 0.95         # share of the view's reach where they stop, under the far edge
STREET_LABEL_SIDE = (6.0, 45.0)  # m beside the car's path: a label sits off its road, but not far out in the dark
STREET_LABEL_PREFER = 14.0      # m: on a street's crossing, the label point nearest this far to the side is used
STREET_LABEL_CROSS = math.sin(math.radians(45.0))  # a street must cross the car's way at least this steeply
STREET_LABEL_FADE_S = 0.35
STREET_LABEL_RGB = (200, 208, 226)
TIRE_LENGTH, TIRE_WIDTH = 0.68, 0.26
FRONT_AXLE = EGO_FRONT - 0.95          # m: the ego's front wheels, behind its front bumper


@dataclass
class BirdsEyeLead:
  d_rel: float
  y: float            # right-positive, meters
  v_rel: float
  radar: bool = True
  braking: bool = False                       # radarState aLeadK below LEAD_BRAKE_ACCEL: its tail lights light
  ahead: tuple[float, float] | None = None    # (dx, dy) m: where the model puts it in PREVIEW_S, relative to now


@dataclass(frozen=True)
class CurveMark:
  """A fresh curve-speed observation worth showing: the speed (ceiling, else candidate) and where it binds."""
  speed_mps: float
  distance: float
  controlling: bool = False
  ceiling: bool = False


@dataclass
class BirdsEyeScene:
  grid: np.ndarray = field(default_factory=lambda: bem.sample_grid())
  path: np.ndarray | None = None          # lateral offset per grid point, NaN where absent
  path_points: np.ndarray | None = None   # the model's own (N, 2) path points: a sharp turn has no offset per distance
  path_accel: np.ndarray | None = None
  plan_accel: np.ndarray | None = None    # longitudinalPlan accels on the grid: what the planner will command
  stop_d: float | None = None             # where the model plans to stop (camera frame x), once it has persisted
  path_curvature: np.ndarray | None = None  # signed 1/m per grid point (right-positive), NaN where absent
  lanes: list[np.ndarray] = field(default_factory=list)
  lane_probs: np.ndarray = field(default_factory=lambda: np.zeros(4))
  lane_stds: np.ndarray = field(default_factory=lambda: np.zeros(4))
  edges: list[np.ndarray] = field(default_factory=list)
  edge_stds: np.ndarray = field(default_factory=lambda: np.ones(2))
  # Per-point lateral std (XYZTData.yStd) of each lane line / road edge on the grid, None where not published.
  lane_ystds: list = field(default_factory=list)
  edge_ystds: list = field(default_factory=list)
  leads: list[BirdsEyeLead] = field(default_factory=list)
  model_leads: list = field(default_factory=list)  # bem.model_lead_tracks: (x, y) at t = 0, 2 .. 10 s
  yaw_rate: float | None = None   # rad/s, right-positive: how fast the model sees the car turning now
  steering_deg: float = 0.0
  left_blinker: bool = False
  right_blinker: bool = False
  left_blindspot: bool = False
  right_blindspot: bool = False
  lane_change_state: int = 0      # bem.lane_change_code: 0 off, 1 pre, 2 starting, 3 finishing
  lane_change_direction: int = 0  # -1 left, +1 right
  hard_brake: bool = False        # modelV2.meta.hardBrakePredicted
  should_stop: bool = False       # modelV2.action.shouldStop
  curve: CurveMark | None = None
  speed_limit_mps: float | None = None
  engaged: bool = False
  experimental: bool = False
  allow_throttle: bool = True
  lat_active: bool = False        # carControl.latActive
  # lane_feedback.direction(): -1 the correction pulls toward the left line (laneLines[1]), +1 toward the right
  # line (laneLines[2]), 0 none. Only that line turns blue, as in the camera view.
  lane_centering_direction: int = 0
  v_ego: float | None = None      # carState.vEgo: drives the speed-based zoom
  braking: bool = False           # carState.brakePressed, or decelerating harder than BRAKE_LIGHT_ACCEL
  draw_distance: float = MAX_DRAW_DISTANCE  # camera-view visibility: modelV2.position.x[-1] clipped
  lead_one_d: float | None = None  # radarState.leadOne.dRel while present: where the camera view cuts the path
  valid: bool = False


def _floats(value) -> np.ndarray:
  return np.asarray(list(value), dtype=np.float64)


def _padded(values: np.ndarray, size: int, fill: float = 0.0) -> np.ndarray:
  """values (at most size of them) followed by fill up to size: np.pad's result without its per-call overhead."""
  out = np.full(size, fill)
  out[:values.size] = values
  return out


def model_lines(model, grid):
  """Resampled path, lane lines and road edges from a modelV2 message (or a duck-typed stand-in)."""
  pos = model.position
  px = _floats(pos.x)
  path = bem.resample_line(px, _floats(pos.y), grid, extend_back=False)
  path[grid < 0] = np.nan
  accel_src = _floats(model.acceleration.x) if hasattr(model, 'acceleration') else np.empty(0)
  path_accel = None
  if accel_src.size and px.size:
    n = min(accel_src.size, px.size)
    path_accel = bem.resample_line(px[:n], accel_src[:n], grid, extend_back=False)
  lanes = [bem.resample_line(_floats(line.x), _floats(line.y), grid) for line in list(model.laneLines)[:4]]
  edges = [bem.resample_line(_floats(edge.x), _floats(edge.y), grid) for edge in list(model.roadEdges)[:2]]
  probs = np.nan_to_num(_floats(model.laneLineProbs)[:4])
  stds = _floats(model.roadEdgeStds)[:2]
  return path, path_accel, lanes, _padded(probs, 4), edges, _padded(stds, 2, 1.0)


def _path_points(model) -> np.ndarray | None:
  """The model's path as (N, 2) car-frame points, None when there are too few or any is not finite."""
  x, y = _floats(model.position.x), _floats(model.position.y)
  n = min(x.size, y.size)
  points = np.stack((x[:n], y[:n]), axis=1).astype(np.float64)
  return points if n >= 2 and np.isfinite(points).all() else None


def _line_ystd(line, grid) -> np.ndarray | None:
  """XYZTData.yStd resampled on the grid like the line itself; None when not published (this fork's modeld fills
  laneLines/roadEdges without stds: fill_model_msg.py fill_xyzt(..) for them passes no y_std)."""
  try:
    std = _floats(line.yStd)
    if std.size < 2 or not (np.nan_to_num(std) > 0).any():
      return None
    xs = _floats(line.x)
  except (AttributeError, TypeError, ValueError):
    return None
  n = min(std.size, xs.size)
  if n < 2 or not (np.nan_to_num(std[:n]) > 0).any():
    return None
  return bem.resample_line(xs[:n], std[:n], grid)


@dataclass(frozen=True)
class ModelExtras:
  lane_stds: np.ndarray
  lane_ystds: list
  edge_ystds: list
  curvature: np.ndarray | None
  tracks: list
  lane_change_state: int
  lane_change_direction: int
  hard_brake: bool
  should_stop: bool


def model_extras(model, grid) -> ModelExtras:
  """Everything else the birds-eye view shows from a modelV2: lane line stds, path curvature, model lead tracks,
  lane-change intent, hardBrakePredicted and action.shouldStop. Missing fields read as absent."""
  try:
    stds = _floats(model.laneLineStds)[:4]
  except (AttributeError, TypeError, ValueError):
    stds = np.zeros(0)
  stds = _padded(stds, 4)
  profile = bem.path_curvature(model)
  curvature = bem.resample_line(*profile, grid, extend_back=False) if profile is not None else None
  meta = getattr(model, 'meta', None)
  action = getattr(model, 'action', None)
  lane_ystds = [_line_ystd(line, grid) for line in list(model.laneLines)[:4]]
  edge_ystds = [_line_ystd(edge, grid) for edge in list(model.roadEdges)[:2]]
  return ModelExtras(stds, lane_ystds, edge_ystds, curvature, bem.model_lead_tracks(getattr(model, 'leadsV3', []), MODEL_LEAD_PROB),
                     bem.lane_change_code(getattr(meta, 'laneChangeState', 0)),
                     bem.lane_change_side(getattr(meta, 'laneChangeDirection', 0)),
                     bool(getattr(meta, 'hardBrakePredicted', False)), bool(getattr(action, 'shouldStop', False)))


def camera_draw_distance(model) -> float:
  """How far the camera view draws lane lines, edges and path: modelV2.position.x[-1], clipped (model_renderer)."""
  xs = list(model.position.x)
  last = float(xs[-1]) if xs else math.nan
  return float(np.clip(last, MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE)) if math.isfinite(last) else MAX_DRAW_DISTANCE


def camera_path_end(lead_d_rel: float | None, draw_distance: float) -> float:
  """Path end with a radar leadOne present, the camera view's rule (model_renderer._update_model)."""
  if lead_d_rel is None:
    return draw_distance
  lead_d = lead_d_rel * 2.0
  return float(np.clip(lead_d - min(lead_d * 0.35, 10.0), 0.0, draw_distance))


def matched_lead(lead, camera_points, lead_ids) -> bool:
  """Whether one of the camera's cars is already this lead, by its track or by standing on it."""
  return any(int(pt.trackId) >= CAMERA_TRACK_ID_BASE and
             (int(pt.trackId) in lead_ids or (abs(pt.dRel - lead.d_rel) < 6.0 and abs(-pt.yRel - lead.y) < 2.0))
             for pt in camera_points)


def scene_leads(radar_state, model, tracks=None, camera_points=()) -> list[BirdsEyeLead]:
  """Radar leads first, then the vehicles the car's camera lists (radarTracks points from CAMERA_TRACK_ID_BASE up,
  the 2022+ Civic), then each confident model lead (leadsV3 prob >= MODEL_LEAD_PROB), each where no drawn lead is
  within 6 m / 2 m of it (the three model entries are the lead at three probability horizons, usually one car). The
  model's range drifts from the camera's far ahead, so each lead also takes the camera's nearest car in its lane within
  LEAD_TWIN_RANGE of its distance: the same car, which would otherwise be drawn twice.

  A radar (radard-fused) lead's lateral position is -yRel and nothing else: it is drawn where radard puts it,
  unclamped, so a lead changing lanes moves across the lane lines."""
  if tracks is None:
    tracks = bem.model_lead_tracks(getattr(model, 'leadsV3', []), MODEL_LEAD_PROB) if model is not None else []

  def ahead(d, y):
    """The PREVIEW_S step of the model track that starts at this lead, if one does."""
    for xs, ys in tracks:
      if xs.size >= 2 and abs(float(xs[0]) - EGO_FRONT - d) < 6.0 and abs(float(ys[0]) - y) < 2.0:
        step = (float(xs[1] - xs[0]), float(ys[1] - ys[0]))
        return step if all(math.isfinite(v) for v in step) else None
    return None

  leads: list[BirdsEyeLead] = []
  if radar_state is not None:
    for lead in (radar_state.leadOne, radar_state.leadTwo):
      if lead.present and math.isfinite(lead.dRel) and lead.dRel > 0 and math.isfinite(lead.yRel):
        # radarState yRel is left-positive.
        v_rel, y = float(lead.vRel), -float(lead.yRel)
        a_lead = getattr(lead, 'aLeadK', math.nan)
        braking = isinstance(a_lead, (int, float)) and math.isfinite(a_lead) and a_lead < LEAD_BRAKE_ACCEL
        leads.append(BirdsEyeLead(float(lead.dRel), y, v_rel if math.isfinite(v_rel) else 0.0, radar=True,
                                  braking=braking, ahead=ahead(float(lead.dRel), y)))
  lead_ids = {int(getattr(lead, 'radarTrackId', -1)) for lead in (radar_state.leadOne, radar_state.leadTwo)
              if lead.present} if radar_state is not None else set()
  cars = []
  for pt in camera_points:
    d, y, v_rel = float(pt.dRel), -float(pt.yRel), float(pt.vRel)
    if (int(pt.trackId) >= CAMERA_TRACK_ID_BASE and int(pt.trackId) not in lead_ids and math.isfinite(d) and d > 0
        and math.isfinite(y) and not any(abs(o.d_rel - d) < 6.0 and abs(o.y - y) < 2.0 for o in leads)):
      cars.append((d, y, v_rel))
  for lead in list(leads):
    twins = [car for car in cars if abs(car[1] - lead.y) < 2.0 and abs(car[0] - lead.d_rel) < LEAD_TWIN_RANGE * lead.d_rel]
    if twins and lead.radar and not matched_lead(lead, camera_points, lead_ids):
      cars.remove(min(twins, key=lambda car: abs(car[0] - lead.d_rel)))
  for d, y, v_rel in cars:
    leads.append(BirdsEyeLead(d, y, v_rel if math.isfinite(v_rel) else 0.0, radar=True, ahead=ahead(d, y)))
  for xs, ys in tracks:
    d, y = float(xs[0]) - EGO_FRONT, float(ys[0])
    if d > 0 and not any(abs(o.d_rel - d) < 6.0 and abs(o.y - y) < 2.0 for o in leads):
      # leadsV3 speed is absolute; without ego speed here the closing rate is unknown.
      leads.append(BirdsEyeLead(d, y, math.nan, radar=False, ahead=ahead(d, y)))
  return leads


def plan_accel_on_grid(plan, grid: np.ndarray) -> np.ndarray | None:
  """longitudinalPlan accels resampled onto the forward grid by the distance its speeds cover (camera frame x)."""
  try:
    from openpilot.selfdrive.modeld.constants import ModelConstants
    distances = bem.plan_distances(plan.speeds, ModelConstants.T_IDXS)
    accels = np.asarray(list(plan.accels), dtype=np.float64)
  except (AttributeError, ImportError, TypeError, ValueError):
    return None
  if distances is None or accels.size != distances.size or not np.isfinite(accels).all():
    return None
  xs = distances + EGO_FRONT
  return np.where(grid <= xs[-1], np.interp(grid, xs, accels), np.nan)


def nav_bend(direction) -> float | None:
  """A maneuver modifier or lane direction ('slight right', 'slightRight', 'uturn', ...) as a right-positive bend."""
  if not isinstance(direction, str):
    return None
  return NAV_BENDS.get(''.join(c for c in direction.lower() if c.isalpha()))


@lru_cache(maxsize=16)
def _arrow_shape(bend: float, length: float) -> tuple[np.ndarray, tuple]:
  """((n, 2) points, points per fan) of a painted road arrow from (0, 0) along x, its head turned by bend (rad,
  right-positive)."""
  w, head = 0.16 * length, 0.42 * length
  if abs(bend) < 1e-3:
    stem = 0.62 * length
    fans = [[(0, -w / 2), (stem, -w / 2), (stem, w / 2), (0, w / 2)], [(stem, -head / 2), (length, 0), (stem, head / 2)]]
  else:
    stem, arm, tip = 0.5 * length, 0.26 * length, 0.3 * length
    ux, uy = math.cos(bend), math.sin(bend)
    ex, ey = stem + ux * arm, uy * arm
    nx, ny = -uy, ux
    fans = [[(0, -w / 2), (stem, -w / 2), (stem, w / 2), (0, w / 2)],
            [(stem + w / 2 * math.cos(t), w / 2 * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 9)[:-1]],
            [(stem + nx * w / 2, ny * w / 2), (ex + nx * w / 2, ey + ny * w / 2),
             (ex - nx * w / 2, ey - ny * w / 2), (stem - nx * w / 2, -ny * w / 2)],
            [(ex + nx * head / 2, ey + ny * head / 2), (ex + ux * tip, ey + uy * tip),
             (ex - nx * head / 2, ey - ny * head / 2)]]
  shapes = []
  for points in fans:
    local = np.asarray(points, dtype=np.float64)
    if np.sum(local[:, 0] * np.roll(local[:, 1], -1) - np.roll(local[:, 0], -1) * local[:, 1]) < 0:
      local = local[::-1]  # the winding segment_quad uses
    shapes.append(local)
  return np.concatenate(shapes), tuple(len(shape) for shape in shapes)


def _arrows(arrows, length: float) -> list:
  """Fan ops of painted road arrows [(x, y, heading, bend, rgba)], each starting at (x, y); they share one buffer."""
  if not arrows:
    return []
  shapes = [_arrow_shape(bend, length) for *_, bend, _ in arrows]
  arr = np.concatenate([bem.rotate_offsets(shape, x, y, heading)
                        for (shape, _), (x, y, heading, _, _) in zip(shapes, arrows, strict=True)]).astype(np.float32)
  at, ops = arr.ctypes.data, []
  for (_, counts), arrow in zip(shapes, arrows, strict=True):
    color = _ccolor(arrow[-1])
    for n in counts:
      ops.append((_raw.DrawTriangleFan, at, n, color))
      at += n * 2 * arr.itemsize
  ops.append((_keep, arr))
  return ops


class MapCells(NamedTuple):
  centres: np.ndarray       # (K, 2) north/east of each cell's centre
  radii: np.ndarray         # (K,) reach of each cell's lines from its centre
  layers: list              # per road class, minor first: (road class, [(cell index, (vertices, count))])
  vertices: np.ndarray      # (V, 2) every strip's vertices in calls order, one buffer the collector never scans
  keep: list                # each strip's vertices, as views of that buffer
  cell_of: np.ndarray       # (N,) the cell of each entry of calls
  calls: list               # every layer's (vertices, count, layer key) flattened, in draw order
  triangles: list           # the tile's _TileTriangles once built, so it is dropped with the tile


def _map_lines(anchor) -> tuple:
  """(road class, points, flags, layer) of each of an anchor's lines (flags and layer 0 without tile data)."""
  info = anchor.info if len(getattr(anchor, 'info', ())) == len(anchor.lines) else ((0, 0),) * len(anchor.lines)
  return tuple((int(c), np.asarray(line), int(f), int(layer)) for (c, line), (f, layer) in zip(anchor.lines, info, strict=True))


def _map_cells(anchor) -> MapCells:
  """Every map line as a ribbon of its class's width, cut into MAP_CELL pieces (birds_eye_worker.map_cells_data)."""
  from openpilot.starpilot.ui.birds_eye_map import WIDTHS
  return _cells_from_data(bew.map_cells_data(_map_lines(anchor), WIDTHS))


def _map_cells_off_thread(anchor) -> MapCells:
  """_map_cells built in the geometry helper process, so the render thread keeps the interpreter meanwhile."""
  from openpilot.starpilot.ui.birds_eye_map import WIDTHS
  return _cells_from_data(bew.run('map_cells', _map_lines(anchor), WIDTHS))


def _round_tile_off_thread(tile):
  """The tile with its roads' corners rounded in the geometry helper process. The map drawn, the road the car is
  matched to and the route all come from these lines, so they agree on where a road runs."""
  from openpilot.starpilot.ui.birds_eye_map import EXTENT, WIDTHS, lat_lon, meters_per_tile
  meters = meters_per_tile(lat_lon(tile.key.x + 0.5, tile.key.y + 0.5, tile.key.z)[0], tile.key.z)
  lines, flags = bew.run('round_roads', tile.lines, tile.flags, WIDTHS, meters / EXTENT)
  return replace(tile, lines=lines, flags=flags)


def map_key_rgb(key: int) -> tuple[int, int, int]:
  """Choose a road color by class, tunnel or bridge level."""
  level, rest = divmod(key, MAP_DECK_KEY)
  if rest >= MAP_TUNNEL_KEY:
    return MAP_TUNNEL.get(rest - MAP_TUNNEL_KEY, MAP_TUNNEL[4])
  road_class = rest % MAP_EDGE_KEY
  if rest >= MAP_EDGE_KEY:
    return MAP_DECK_SHADOW
  fill = MAP_FILL.get(road_class, MAP_FILL[4])
  return tuple(min(255, v + MAP_DECK_LIFT * level) for v in fill) if level else fill


MAP_KEYS = tuple(base + c for c in range(5) for base in
                 (0, MAP_TUNNEL_KEY, *(MAP_DECK_KEY * level + part for level in range(1, MAP_DECK_LEVELS + 1)
                                                     for part in (0, MAP_EDGE_KEY))))


def _cells_from_data(data) -> MapCells:
  centres, radii, layer_data = data
  # Copied into one buffer: each array unpickled from the helper holds a memoryview that the full collection scans.
  strips = [arr for _, items in layer_data for _, arr in items]
  vertices = np.concatenate(strips).astype(np.float32, copy=False).reshape(-1, 2) if strips else np.empty((0, 2), np.float32)
  base, row = vertices.ctypes.data, vertices.strides[0]
  layers, keep, start = [], [], 0
  for road_class, items in layer_data:
    layer = []
    for i, arr in items:
      n = len(arr)
      keep.append(vertices[start:start + n])
      layer.append((i, (base + start * row, n)))
      start += n
    layers.append((road_class, layer))
  cell_of = np.array([i for _, layer in layers for i, _ in layer], dtype=np.int32)
  calls = [(ptr, n, key) for key, layer in layers for _, (ptr, n) in layer]
  return MapCells(centres, radii, layers, vertices, keep, cell_of, calls, [])


class MapMesh(NamedTuple):
  vertices: np.ndarray  # birds_eye_gpu strip of a whole tile, in its north/east frame


def _map_mesh(anchor) -> MapMesh:
  """Join roads and bridge shadows into one GPU strip per tile."""
  from openpilot.starpilot.ui.birds_eye_map import WIDTHS
  parts: dict[int, list] = {}
  for road_class, line, flags, layer in _map_lines(anchor):
    dense = _densify(np.asarray(line, dtype=np.float64), MAP_CELL / 2)
    if dense.shape[0] < 2:
      continue
    fill_key, edge_key, scale, edge = line_keys(road_class, flags, layer)
    half = WIDTHS.get(road_class, 4.0) * scale / 2
    if edge_key is not None:
      parts.setdefault(edge_key, []).append(beg.ribbon(bem.strip_points(*_ribbon(dense, half + edge)), _rgba(map_key_rgb(edge_key), 255)))
    parts.setdefault(fill_key, []).append(beg.ribbon(bem.strip_points(*_ribbon(dense, half)), _rgba(map_key_rgb(fill_key), 255)))
  # Ground fills join at crossings. Each bridge deck and its shadow are drawn above them.
  return MapMesh(beg.join([p for key in sorted(parts, key=key_order) for p in parts[key]]))


_densify, _cuts, _ribbon = bew.densify, bew.cuts, bew.ribbon


class _DefaultText:
  """gui_app fonts; screens with their own bitmap fonts pass a drawer instead."""
  def measure(self, text: str, size: float) -> tuple[float, float]:
    from openpilot.system.ui.lib.application import FontWeight, gui_app
    from openpilot.system.ui.lib.text_measure import measure_text_cached
    measured = measure_text_cached(gui_app.font(FontWeight.SEMI_BOLD), text, int(size))
    return measured.x, measured.y

  def draw(self, text: str, size: float, x: float, y: float, color: rl.Color) -> None:
    from openpilot.system.ui.lib.application import FontWeight, gui_app
    rl.draw_text_ex(gui_app.font(FontWeight.SEMI_BOLD), text, rl.Vector2(x, y), size, 0, color)


def _rgba(rgb, alpha) -> tuple[int, int, int, int]:
  return int(rgb[0]), int(rgb[1]), int(rgb[2]), int(max(0, min(255, alpha)))


def _color(rgb, alpha) -> rl.Color:
  return rl.Color(*_rgba(rgb, alpha))


# ---- C-call lists -------------------------------------------------------------------------------
# An op list is a ready-made list of raw raylib calls, (function, *args), replayed by _run. Strip and fan ops hold
# their float32 points as a ctypes view of the array (which keeps it alive) and a prebuilt Color struct, so a
# replay converts nothing.

_call = getattr(operator, 'call', lambda function, *args: function(*args))


def _ccolor(rgba) -> object:
  r, g, b, a = rgba
  return _ccolor_cached(int(r), int(g), int(b), int(max(0, min(255, round(a)))))


@lru_cache(maxsize=1024)
def _ccolor_cached(r: int, g: int, b: int, a: int) -> object:
  """A Color struct, shared: ops only read it."""
  return _CColor(r, g, b, a)


def _points(pts: np.ndarray):
  arr = np.require(pts, dtype=np.float32, requirements=('C', 'W'))
  return (ctypes.c_float * arr.size).from_buffer(arr), arr.shape[0]


def _strip(pts: np.ndarray, rgba) -> tuple:
  """One DrawTriangleStrip call: interleaved [L0, R0, L1, R1, ..] points in one color."""
  ptr, n = _points(pts)
  return _raw.DrawTriangleStrip, ptr, n, _ccolor(rgba)


def _fan(pts: np.ndarray, rgba) -> tuple:
  """One DrawTriangleFan call: a convex polygon in one color."""
  ptr, n = _points(pts)
  return _raw.DrawTriangleFan, ptr, n, _ccolor(rgba)


def _strips(points: np.ndarray, runs, colors) -> list:
  """DrawTriangleStrip ops over row runs [(lo, hi)] of one ribbon's interleaved points (bem.strip_points), each in
  its own color. All share one buffer: each op's pointer is an offset into it, and the buffer itself rides along
  as a trailing no-op entry so the pointers stay valid as long as the op list lives."""
  if not runs:
    return []
  arr = np.require(points, dtype=np.float32, requirements=('C', 'W'))
  base, vector2 = arr.ctypes.data, 2 * arr.itemsize
  ops: list = [(_raw.DrawTriangleStrip, base + 2 * lo * vector2, 2 * (hi - lo), _ccolor(rgba)) for (lo, hi), rgba in zip(runs, colors, strict=True)]
  ops.append((_keep, arr))
  return ops


def _cpu_polygon(points: np.ndarray, colors: np.ndarray) -> None:
  rl.cpu.target_raylib()
  rl.cpu.polygon(points, colors)


def _cpu_triangles(points: np.ndarray, colors: np.ndarray) -> None:
  """A screen-space triangle list with packed ABGR per vertex, filled by Raylib's CPU triangles in one call."""
  rl.cpu.target_raylib()
  rl.cpu.triangles(points, colors, rl.cpu.TRIANGLE_LIST)


def _cpu_fan(points: np.ndarray, rgba) -> tuple:
  """A screen-space convex polygon in one color, filled by Raylib's CPU span filler (software renderer only)."""
  r, g, b = (int(v) for v in rgba[:3])  # as _ccolor rounds
  a = int(max(0, min(255, round(rgba[3]))))
  return _cpu_polygon, points, _solid((a << 24) | (b << 16) | (g << 8) | r)


@lru_cache(maxsize=1024)
def _solid(packed: int) -> np.ndarray:
  """A one-entry color ramp: with no gradient rl.cpu.polygon fills with its first color. Shared: polygon only reads it."""
  return np.array([packed], dtype=np.uint32)


def _abgr(rgba: np.ndarray) -> np.ndarray:
  """Packed ABGR (uint32) per row of (N, 4) colors, rounded as _ccolor and _cpu_fan round them."""
  rgb = rgba[:, :3].astype(np.uint32)
  alpha = np.clip(np.round(rgba[:, 3]), 0, 255).astype(np.uint32)
  return (alpha << 24) | (rgb[:, 2] << 16) | (rgb[:, 1] << 8) | rgb[:, 0]


def _packed(rgba: np.ndarray) -> list[int]:
  """_abgr as Python ints."""
  return _abgr(rgba).tolist()


def _keep(*_args) -> None:
  """The no-op an op list ends with to hold its shared point buffer."""


def _run(ops) -> None:
  if ops:
    any(starmap(_call, ops))  # every call returns None, so any() just drains the iterator in C


# Per-vertex quads, kept for the path's per-row color modes only. Each quad is color0, vertex0, vertex1, color1,
# vertex2, vertex3, so a ribbon row fades along its length.
Layer = list
EMPTY: Layer = []


def _layer(cols, verts) -> Layer:
  """Quads from per-quad colors (Q, 8) [r0, g0, b0, a0, r1, g1, b1, a1] and vertices (Q, 8) [x0, y0 .. x3, y3].

  Built with C-level zips: no Python bytecode runs per vertex, here or in _emit."""
  cols = np.asarray(cols, dtype=np.int32).reshape(-1, 8)
  if not cols.shape[0]:
    return []
  c = cols.T.tolist()
  v = np.asarray(verts, dtype=np.float64).reshape(-1, 8).T.tolist()
  color, vertex = _raw.rlColor4ub, _raw.rlVertex2f

  def calls(function, *columns):  # (function, *args) per quad; repeat() is endless, so not strict
    return zip(repeat(function), *columns, strict=False)

  quads = zip(calls(color, *c[:4]), calls(vertex, *v[0:2]), calls(vertex, *v[2:4]),
              calls(color, *c[4:]), calls(vertex, *v[4:6]), calls(vertex, *v[6:8]), strict=True)
  return list(chain.from_iterable(quads))


def _emit(*layers: Layer) -> None:
  """All quads of the given layers in one rlBegin/rlEnd, through the raw C functions (no binding wrappers)."""
  if not any(layers):
    return
  # Bind the 1x1 white texture the way raylib's own shapes do: a quad batch opened right after text would
  # otherwise continue the font's draw call and sample its atlas.
  _raw.rlSetTexture(_raw.rlGetTextureIdDefault())
  _raw.rlBegin(rl.RL_QUADS)
  for layer in layers:
    any(starmap(_call, layer))
  _raw.rlEnd()
  _raw.rlSetTexture(0)


def _ribbon_quads(left: np.ndarray, right: np.ndarray, rows: np.ndarray, valid: np.ndarray) -> Layer:
  """Quads between consecutive valid rows of (N, 2) ribbon sides with one RGBA per row.

  Rows fully transparent at both ends are dropped."""
  rgba = np.clip(rows, 0, 255).astype(np.int32)
  verts = np.concatenate((left[:-1], right[:-1], right[1:], left[1:]), axis=-1)
  keep = valid[:-1] & valid[1:] & ((rgba[:-1, 3] > 0) | (rgba[1:, 3] > 0))
  cols = np.concatenate((rgba[:-1], rgba[1:]), axis=-1)
  return _layer(cols[keep], verts[keep])


# ---- op lists as GPU vertices ------------------------------------------------------------------
# The GPU pass draws the same op lists: each strip or fan becomes a birds_eye_gpu vertex array once, the first time the
# list is seen, and the frame's arrays are joined into one strip.

def _op_array(op) -> np.ndarray:
  """(n, 2) float32 view of a strip or fan op's points (a ctypes array, or an address into a shared buffer)."""
  pointer, n = op[1], op[2]
  buffer = (ctypes.c_float * (2 * n)).from_address(pointer) if isinstance(pointer, int) else pointer
  return np.frombuffer(buffer, dtype=np.float32, count=2 * n).reshape(n, 2)


def _op_vertices(ops, kind: float = beg.FLAT, parameter: float = 0.0) -> list:
  """The strip and fan ops of an op list as vertex arrays; a strip keeps its sides for the anti-aliased edges."""
  parts = []
  for op in ops or ():
    function = op[0]
    if function is _raw.DrawTriangleStrip or function is _raw.DrawTriangleFan:
      color = op[3]
      rgba = (color.r, color.g, color.b, color.a)
      points = _op_array(op)
      parts.append(beg.ribbon(points, rgba, kind, parameter) if function is _raw.DrawTriangleStrip else beg.fan(points, rgba))
  return parts


def _gpu_ribbon(left: np.ndarray, right: np.ndarray, valid: np.ndarray, rgb, alpha, kind: float = beg.FLAT,
                spread: float = 1.0) -> list:
  """A ribbon's unbroken runs as vertex arrays, its alpha (scalar or per row) and color (rgb (3,) or per row (N, 3))
  interpolated smoothly along it on the GPU, so a soft end is one strip instead of stepped constant-alpha pieces.
  spread > 1 widens it about its middle (the path's halo)."""
  n = left.shape[0]
  rows = np.empty((n, 4))
  rows[:, :3] = rgb
  rows[:, 3] = alpha
  ok = valid & np.isfinite(left).all(axis=1) & np.isfinite(right).all(axis=1) & (rows[:, 3] > 0.0)
  if spread != 1.0:
    centre, half = (left + right) / 2, (right - left) / 2 * spread
    left, right = centre - half, centre + half
  parts = []
  for lo, hi in bem.valid_runs(ok):
    if hi - lo >= 2:
      colors = np.repeat(rows[lo:hi], 2, axis=0)
      parts.append(beg.ribbon(bem.strip_points(left[lo:hi], right[lo:hi]), colors, kind))
  return parts


# ---- the ground pass ----------------------------------------------------------------------------

def _matrix_array(matrix: _CMatrix) -> np.ndarray:
  return np.frombuffer(matrix, dtype=np.float32).reshape(4, 4).astype(np.float64)


def _begin_ground(view: bem.ViewParams) -> _CMatrix | None:
  """Make raylib project the ground plane: until _end_ground, every 2D shape drawn (in meters, x forward, y right)
  lands on the road as the camera sees it. Returns the modelview to restore.

  raylib applies a pushed matrix to each vertex on the CPU as an affine transform, which cannot carry the
  perspective divide, so the camera goes into the modelview (the GPU's matrix, as in raylib's own 3D mode) with
  the caller's pushed transform folded in ahead of it, and the CPU transform is identity for the pass. With no
  matrix pushed, rlgl's transform slot holds a copy of the modelview and is not applied, so it is left out."""
  _raw.rlDrawRenderBatchActive()
  if _software():
    return None  # the software renderer's pass goes through _run_ground and _software_ground instead
  saved = _raw.rlGetMatrixModelview()
  modelview, outer = _matrix_array(saved), _matrix_array(_raw.rlGetMatrixTransform())
  if np.allclose(outer, modelview):
    outer = np.eye(4)
  _raw.rlPushMatrix()
  _raw.rlLoadIdentity()
  camera = modelview @ outer @ bem.ground_matrix(view)
  _raw.rlSetMatrixModelview(_CMatrix(*camera.astype(np.float32).ravel().tolist()))
  return saved


def _end_ground(saved: _CMatrix | None) -> None:
  _raw.rlDrawRenderBatchActive()
  if saved is not None:
    _raw.rlSetMatrixModelview(saved)
    _raw.rlPopMatrix()


@contextmanager
def _software_ground(view: bem.ViewParams):
  """The ground camera on the software renderer's own matrix stack, for ground ops _run_ground does not fill itself.

  Raylib's software renderer keeps OpenGL 1.1's matrix stack: pushes and scales already went into its modelview,
  and rlSetMatrixModelview (the GPU batch's matrix) never reaches it, so the ground matrix is multiplied on."""
  _raw.rlPushMatrix()
  ground = bem.ground_matrix(view).T.astype(np.float32).ravel()  # column-major, as rlMultMatrixf reads it
  _raw.rlMultMatrixf(ground.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
  try:
    yield
  finally:
    _raw.rlDrawRenderBatchActive()
    _raw.rlPopMatrix()


class _CpuFill:
  """Strips and fans in screen pixels, gathered in draw order and filled as one triangle list by Raylib's CPU
  triangles: far faster than its rasterizer, and one call instead of one per op."""

  def __init__(self):
    self.points: list = []
    self.colors: list = []

  def add(self, pixels: np.ndarray, strip: bool, color) -> None:
    order = _strip_order(len(pixels)) if strip else _fan_order(len(pixels))
    self.points.append(pixels[order])
    self.colors.append(_fill(color.r, color.g, color.b, color.a, len(order)))

  def flush(self) -> None:
    if self.points:
      rl.cpu.target_raylib()
      rl.cpu.triangles(np.ascontiguousarray(np.concatenate(self.points), dtype=np.float32), np.concatenate(self.colors),
                       rl.cpu.TRIANGLE_LIST)
      self.points.clear()
      self.colors.clear()


def _ground_screen(matrix: np.ndarray, world: np.ndarray) -> np.ndarray:
  """Ground points (N, 2) in meters to pixels through a camera matrix (4x4, as view.matrix), clamped at the near plane."""
  m = matrix[[0, 1, 3]][:, [0, 1, 3]]  # ground points: z = 0
  pixels = world @ m[:, :2].T + m[:, 2]
  np.maximum(pixels[:, 2], bem.NEAR_DEPTH, out=pixels[:, 2])
  return pixels[:, :2] / pixels[:, 2:]


def _run_ground(ops, view: bem.ViewParams) -> None:
  """Software renderer: replay ground ops (meters) with their strips and fans projected on the CPU, as the cars are,
  and filled by Raylib's CPU triangles (_CpuFill). Its rasterizer, with the camera on its matrix stack, takes three
  times as long for the same pixels. Every strip and fan's points are joined and projected in one product (each
  shared buffer, the trailing _keep entry of a _strips list, once); any other op is replayed through the ground
  camera on the matrix stack."""
  if not ops:
    return
  strip, fan = _raw.DrawTriangleStrip, _raw.DrawTriangleFan
  shared = {op[1].ctypes.data: op[1] for op in ops if op[0] is _keep}
  sources: list = []
  joined: dict = {}  # shared buffer address -> its first row in the joined points
  rows = 0
  starts: list = []  # each op's first row in the joined points, or None
  for op in ops:
    function = op[0]
    if (function is not strip and function is not fan) or op[2] < 3:
      starts.append(None)
      continue
    pointer = op[1]
    if isinstance(pointer, int):  # an offset into a shared buffer
      base = next(address for address, array in shared.items() if address <= pointer < address + array.nbytes)
      if base not in joined:
        joined[base] = rows
        sources.append(shared[base].reshape(-1, 2))
        rows += len(sources[-1])
      starts.append(joined[base] + (pointer - base) // 8)
    else:  # its own ctypes view of the points
      starts.append(rows)
      sources.append(np.frombuffer(pointer, dtype=np.float32, count=2 * op[2]).reshape(-1, 2))
      rows += op[2]
  if _native_ground is not None:
    _fill_ground(ops, starts, np.concatenate(sources) if sources else np.empty((0, 2), np.float32), view)
    return
  pixels = _ground_screen(view.matrix, np.concatenate(sources)) if sources else np.empty((0, 2))
  other: list = []
  fill = _CpuFill()
  for op, start in zip(ops, starts, strict=True):
    function = op[0]
    if function is not strip and function is not fan:
      if function is not _keep:
        other.append(op)
      continue
    if other:
      fill.flush()
      with _software_ground(view):
        _run(other)
      other = []
    if start is not None:
      fill.add(pixels[start:start + op[2]], function is strip, op[3])
  fill.flush()
  if other:
    with _software_ground(view):
      _run(other)


def _fill_ground(ops, starts: list, world: np.ndarray, view: bem.ViewParams) -> None:
  """_run_ground's fill with every strip and fan projected and triangulated in one native pass: the triangles of
  consecutive ops are filled in one call, and other ops replay through the ground camera between them, in order."""
  strip, fan = _raw.DrawTriangleStrip, _raw.DrawTriangleFan
  drawn = [(op, start) for op, start in zip(ops, starts, strict=True) if start is not None]
  points, colors, ends = _native_ground(
    np.ascontiguousarray(world, dtype=np.float32), np.ascontiguousarray(view.matrix, dtype=np.float64),
    np.array([start for _, start in drawn], dtype=np.intp), np.array([op[2] for op, _ in drawn], dtype=np.intp),
    np.array([op[0] is strip for op, _ in drawn], dtype=np.uint8),
    np.array([_packed_color(op[3]) for op, _ in drawn], dtype=np.uint32))
  ends = ends.tolist()
  lo = hi = 0  # the vertices waiting to be filled
  other: list = []
  k = 0
  for op, start in zip(ops, starts, strict=True):
    function = op[0]
    if function is not strip and function is not fan:
      if function is not _keep:
        other.append(op)
      continue
    if other:
      if hi > lo:
        rl.cpu.target_raylib()
        rl.cpu.triangles(points[lo:hi], colors[lo:hi], rl.cpu.TRIANGLE_LIST)
        lo = hi
      with _software_ground(view):
        _run(other)
      other = []
    if start is not None:
      hi = ends[k]
      k += 1
  if hi > lo:
    rl.cpu.target_raylib()
    rl.cpu.triangles(points[lo:hi], colors[lo:hi], rl.cpu.TRIANGLE_LIST)
  if other:
    with _software_ground(view):
      _run(other)


class _TileTriangles(NamedTuple):
  """A map tile's draw calls as one triangle list, built once per tile for the software pass."""
  flat: np.ndarray      # (N, 2) every vertex of the tile
  row_cell: np.ndarray  # (N,) the cell of each vertex
  index: np.ndarray     # (T,) the triangle list: every strip of 3+ vertices in draw order, as rows of flat
  cell: np.ndarray      # (T,) the cell of each entry of index
  key: np.ndarray       # (T,) the color of each entry of index, as a position in keys
  keys: tuple           # the layer keys the colors are looked up by
  picks: dict           # shown cells (bytes) -> (vertices of those cells, the triangle list as rows of them, color keys)


def _cells_triangles(cells) -> _TileTriangles:
  """A tile's vertex buffers joined and its strips laid out as one triangle list, once, so a frame only projects the
  vertices of the cells in view and picks their triangles by mask instead of one strip at a time."""
  if cells.triangles:
    return cells.triangles[0]
  sizes = np.fromiter((n for _, n, _ in cells.calls), np.intp, len(cells.calls))
  starts = np.cumsum(sizes) - sizes
  cell_of = np.asarray(cells.cell_of, np.int32)
  row_cell = np.repeat(cell_of, sizes)
  strips = np.flatnonzero(sizes >= 3)
  # every strip's triangles (0 1 2) (1 2 3) .. at once
  tris = sizes[strips] - 2
  first = np.repeat(starts[strips] - (np.cumsum(tris) - tris), tris) + np.arange(int(tris.sum()))
  index = (first[:, None] + np.arange(3)).ravel()
  layers = np.fromiter((cells.calls[i][2] for i in strips.tolist()), np.int64, len(strips))
  found, seen, which = np.unique(layers, return_index=True, return_inverse=True)
  rank = np.empty(len(found), np.int16)
  rank[np.argsort(seen)] = np.arange(len(found))  # layer keys numbered in order of first appearance
  key = np.repeat(rank[which.ravel()], tris * 3)
  cell = np.repeat(cell_of[strips], tris * 3)
  keys = tuple(found[np.argsort(seen)].tolist())
  entry = _TileTriangles(cells.vertices, row_cell, index.astype(np.intp), cell, key, keys, {})
  cells.triangles.append(entry)
  return entry


def _tile_pick(tile: _TileTriangles, shown: np.ndarray) -> tuple:
  """(vertices, triangle list as rows of them, color keys) of a tile's cells in view. The cells in view change only
  as the car moves on, so the pick is kept per set of cells (a few, the newest last) and a frame only projects."""
  mask = shown.tobytes()
  pick = tile.picks.get(mask)
  if pick is None:
    picked = shown[tile.cell]
    rows = np.flatnonzero(shown[tile.row_cell])
    compact = np.full(len(tile.flat), -1, np.intp)
    compact[rows] = np.arange(len(rows))
    pick = (np.ascontiguousarray(tile.flat[rows]), compact[tile.index[picked]], tile.key[picked])
    if len(tile.picks) >= 4:
      tile.picks.pop(next(iter(tile.picks)))
    tile.picks[mask] = pick
  return pick


_tile_palettes: dict = {}  # (tile layer keys, id(colors), above) -> (colors, palette, deck flags, deck palette)


def _tile_palette(keys: tuple, colors: dict, fallback, above: int) -> tuple:
  """A tile's packed colors per layer key, which keys are bridge decks above level `above`, and their see-through
  colors. The colors dict is rebuilt whenever the map's alpha changes, so a palette is kept until then."""
  slot = (keys, id(colors), above)
  held = _tile_palettes.get(slot)
  if held is None or held[0] is not colors:
    if len(_tile_palettes) >= 64:
      _tile_palettes.clear()
    palette = np.array([_packed_color(colors.get(key, fallback)) for key in keys], np.uint32)
    alpha = (palette >> 24) * MAP_OVERPASS_ALPHA
    see_through = (palette & 0xFFFFFF) | (alpha.astype(np.uint32) << 24)
    over = np.array([key // MAP_DECK_KEY > above for key in keys], np.uint8)
    held = _tile_palettes[slot] = (colors, palette, over, see_through)
  return held[1:]


def _on_screen(pixels: np.ndarray, index: np.ndarray, keys: np.ndarray, clip: tuple) -> tuple:
  """A triangle list (index: rows of pixels, three per triangle; keys parallel to it) less the triangles whose three
  corners are all past the same edge of clip (left, top, right, bottom): those cover no pixel inside it."""
  left, top, right, bottom = clip
  x, y = pixels[:, 0], pixels[:, 1]
  code = (x < left).view(np.uint8) | ((x > right).view(np.uint8) << 1) | ((y < top).view(np.uint8) << 2) | \
    ((y > bottom).view(np.uint8) << 3)
  corners = code[index].reshape(-1, 3)
  keep = (corners[:, 0] & corners[:, 1] & corners[:, 2]) == 0
  if keep.all():
    return index, keys
  keep = np.repeat(keep, 3)
  return index[keep], keys[keep]


def _packed_color(color) -> int:
  """A Color struct as rl.cpu.triangles' packed ABGR."""
  return (color.a << 24) | (color.b << 16) | (color.g << 8) | color.r


@lru_cache(maxsize=256)
def _strip_order(count: int) -> np.ndarray:
  """Triangle-list vertex order of a count-vertex strip: (0 1 2) (1 2 3) .."""
  order = (np.arange(count - 2)[:, None] + np.arange(3)).ravel()
  order.flags.writeable = False
  return order


@lru_cache(maxsize=256)
def _fan_order(count: int) -> np.ndarray:
  """Triangle-list vertex order of a count-vertex fan: (0 1 2) (0 2 3) .."""
  i = np.arange(1, count - 1)
  order = np.stack((np.zeros_like(i), i, i + 1), 1).ravel()
  order.flags.writeable = False
  return order


def _fill(r: int, g: int, b: int, a: int, count: int) -> np.ndarray:
  """Per-vertex packed ABGR for rl.cpu.triangles: one shared array per color, sliced to the vertex count."""
  colors = _fill_cached(r, g, b, a)
  if len(colors) < count:
    colors = np.full(count, colors[0], np.uint32)
  return colors[:count]


@lru_cache(maxsize=256)
def _fill_cached(r: int, g: int, b: int, a: int) -> np.ndarray:
  colors = np.full(4096, (a << 24) | (b << 16) | (g << 8) | r, np.uint32)
  colors.flags.writeable = False
  return colors


def _software() -> bool:
  return bool(getattr(getattr(rl, "cpu", None), "software", False))


# ---- car bodies ---------------------------------------------------------------------------------

SKIRT, ROOF_HEIGHT = 0.3, 1.42  # meters above the road: the sills and the roof
DECK_NOSE, DECK_COWL, DECK_REAR, DECK_TAIL = 0.66, 0.86, 0.9, 0.78  # the deck's height: nose, windscreen, rear window, tail
BODY, GLASS, LIGHT = 0, 1, 2                  # a face's part: which palette entry colors it
AMBIENT, DIFFUSE = 0.56, 0.5                  # flat shading: a face is AMBIENT + DIFFUSE * max(0, normal . light)
LIGHT_DIRECTION = np.array([-0.35, -0.3, 0.9]) / np.linalg.norm([-0.35, -0.3, 0.9])  # toward the light: above, behind, left


class CarMesh(NamedTuple):
  """A low-poly car centered at the origin (x forward, y right, z up), faces in painter order for a camera above:
  body walls, tail lights, deck, cabin walls, roof. Every face is a convex polygon."""
  vertices: np.ndarray   # (V, 3)
  parts: tuple           # per face: BODY, GLASS or LIGHT
  normals: np.ndarray    # (F, 3), outward
  centres: np.ndarray    # (F, 3)
  face_offsets: np.ndarray  # normal dot centre, for backface culling
  index: np.ndarray      # the faces' vertex indices, concatenated
  starts: tuple          # (F + 1,) offsets of each face in index


def _car_width(u, hw: float):
  """Half width at u (-1 tail .. 1 nose): a superellipse plan, rounded at the corners, a little narrower at the nose,
  and pinched at the doors so the wheel arches stand out."""
  u = np.asarray(u, dtype=np.float64)
  waist = 1.0 - 0.05 * np.exp(-((u + 0.05) / 0.24) ** 2)
  return hw * (1.0 - np.abs(0.985 * u) ** 5) ** 0.2 * (1.0 - 0.06 * np.clip(u, 0.0, None)) * waist


def _car_deck(u):
  """The body's top line at u: it dips to the nose, runs level past the cabin and drops a little to the tail."""
  u = np.asarray(u, dtype=np.float64)
  cowl, tail = 0.3, -0.74
  nose = DECK_COWL - (DECK_COWL - DECK_NOSE) * (np.clip(u - cowl, 0.0, None) / (1 - cowl)) ** 1.6
  rear = DECK_REAR - (DECK_REAR - DECK_TAIL) * (np.clip(tail - u, 0.0, None) / (1 + tail)) ** 2
  middle = DECK_REAR + (DECK_COWL - DECK_REAR) * np.clip((u - tail) / (cowl - tail), 0.0, 1.0)
  return np.where(u > cowl, nose, np.where(u < tail, rear, middle))


@lru_cache(maxsize=8)
def _car_plan(length: float, width: float) -> np.ndarray:
  """The rounded footprint (N, 2), centered, in car_outline's vertex order: nose, left flank, tail, right flank."""
  u = np.sin(np.linspace(1.0, -1.0, 12) * math.pi / 2)
  w = _car_width(u, width / 2)
  return np.concatenate((np.column_stack((u * length / 2, -w)), np.column_stack((u[::-1] * length / 2, w[::-1]))))


@lru_cache(maxsize=4)
def _shadow_plans(length: float, width: float) -> tuple[np.ndarray, int]:
  """One car's closed shadow strips followed by the central fan, ready to rotate as a single buffer."""
  plans = np.stack([_car_plan(length + grow, width + grow) for grow, _ in SHADOW_LAYERS])
  pairs = np.stack((plans[:-1], plans[1:]), axis=2)
  rings = np.concatenate((pairs, pairs[:, :1]), axis=1)
  return np.concatenate((rings.reshape(-1, 2), plans[-1])), 2 * rings.shape[1]


@lru_cache(maxsize=8)
def _mesh_triangles(starts: tuple) -> tuple[np.ndarray, np.ndarray]:
  """Every face of a mesh (face f is index rows starts[f]..starts[f + 1], a convex polygon) as fan triangles, in face
  order: (T, 3) rows of the face-ordered vertices, and the face of each triangle (T,)."""
  bounds = np.asarray(starts)
  sizes = np.diff(bounds) - 2  # triangles per face
  face = np.repeat(np.arange(sizes.size), np.maximum(sizes, 0))
  first = bounds[:-1][face]
  step = np.arange(face.size) - np.repeat(np.cumsum(np.maximum(sizes, 0)) - np.maximum(sizes, 0), np.maximum(sizes, 0))
  triangles = np.stack((first, first + step + 1, first + step + 2), axis=1)
  triangles.flags.writeable = False
  face.flags.writeable = False
  return triangles, face


def car_plan(x: float, y: float, heading: float, length: float, width: float) -> np.ndarray:
  return bem.rotate_offsets(_car_plan(length, width), x, y, heading)


def _loft(rings: np.ndarray, parts) -> list:
  """Quads between consecutive (stations, P, 3) rings; parts(station, band) picks each one's palette entry."""
  stations, points = rings.shape[:2]
  return [(rings[i, b], rings[i + 1, b], rings[i + 1, b + 1], rings[i, b + 1], parts(i, b))
          for b in range(points - 1) for i in range(stations - 1)]


def _mesh_arrays(mesh: CarMesh) -> tuple:
  """A mesh's arrays in the layout _ribbon.cars reads, kept per mesh (_car_mesh caches the meshes)."""
  held = _MESH_ARRAYS.get(id(mesh))
  if held is None or held[0] is not mesh:
    held = _MESH_ARRAYS[id(mesh)] = (mesh, (
      np.ascontiguousarray(mesh.vertices, dtype=np.float64), np.ascontiguousarray(mesh.normals, dtype=np.float64),
      np.ascontiguousarray(mesh.face_offsets, dtype=np.float64), np.ascontiguousarray(mesh.parts, dtype=np.int64),
      np.ascontiguousarray(mesh.starts, dtype=np.int64)))
  return held[1]


_MESH_ARRAYS: dict = {}


@lru_cache(maxsize=8)
def _car_mesh(length: float, width: float, fine: bool = True) -> CarMesh:
  """A rounded low-poly car: a lofted body with a crowned top and flat bumpers, a narrower glass cabin on top with a
  raked windscreen and a body-colour roof, and a tail-light bar. Faces are in painter's order for a camera above:
  the body (convex, so any order), the lights on its tail, then the cabin."""
  hl, hw = length / 2, width / 2
  t = np.linspace(-1.0, 1.0, 11 if fine else 7)
  u = np.sin(t * math.pi / 2)  # stations bunch up at the rounded ends
  x, w, deck = u * hl, _car_width(u, hw), _car_deck(u)
  sill = SKIRT + 0.1 * np.abs(u) ** 4
  crown = (1.0, 0.92, 0.66, 0.3, 0.0) if fine else (1.0, 0.6, 0.0)
  lift = (0.0, 0.018, 0.038, 0.048, 0.05) if fine else (0.0, 0.035, 0.05)
  # (width share, height share of sill..deck) up the flank
  side = [(0.93, 0.0), (1.0, 0.42), (0.98, 0.78)] if fine else [(0.94, 0.0), (1.0, 0.55)]

  def body_ring(i):
    half = [(f * w[i], sill[i] + h * (deck[i] - sill[i])) for f, h in side]
    half += [(c * 0.92 * w[i], deck[i] + d) for c, d in zip(crown, lift, strict=True)]
    ys = [-y for y, _ in half] + [y for y, _ in half[-2::-1]]
    zs = [z for _, z in half] + [z for _, z in half[-2::-1]]
    return np.column_stack((np.full(len(ys), x[i]), ys, zs))
  body = np.array([body_ring(i) for i in range(len(u))])
  faces = _loft(body, lambda i, b: BODY)
  faces += [(*body[0][::-1], BODY), (*body[-1], BODY)]

  back, end = x[0] - 0.01, w[0]
  bar = [(back, -0.82 * end, 0.6), (back, 0.82 * end, 0.6), (back, 0.82 * end, 0.67), (back, -0.82 * end, 0.67)]
  faces.append((*bar, LIGHT))
  for sign in (-1, 1):
    inner, outer = sign * 0.5 * end, sign * 0.86 * end
    faces.append(((back, inner, 0.56), (back, outer, 0.56), (back, outer, 0.71), (back, inner, 0.71), LIGHT))

  front, roof_front, roof_back, rear = 0.27, -0.02, -0.5, -0.76
  sweep = 0.4 * length / 4.6  # m the cabin's corners are pulled in: an arched windscreen and a rounded roof
  cu = np.concatenate((np.linspace(front, roof_front, 4 if fine else 3), np.linspace(roof_front, roof_back, 4 if fine else 2)[1:],
                       np.linspace(roof_back, rear, 4 if fine else 3)[1:]))
  windscreen = np.sin(np.clip((front - cu) / (front - roof_front), 0.0, 1.0) * math.pi / 2) ** 0.8
  back_glass = np.sin(np.clip((cu - rear) / (roof_back - rear), 0.0, 1.0) * math.pi / 2) ** 0.7
  rise = np.where(cu > roof_front, windscreen, np.where(cu < roof_back, back_glass, 1.0))
  cdeck, cw = _car_deck(cu), _car_width(cu, hw)
  top = cdeck + 0.02 + (ROOF_HEIGHT - cdeck) * rise
  roof_crown = (1.0, 0.6, 0.0) if fine else (1.0, 0.5, 0.0)
  roof_lift = (0.0, 0.04, 0.055) if fine else (0.0, 0.04, 0.055)

  def cabin_ring(i):
    base, edge = 0.8 * cw[i], (0.8 - 0.22 * rise[i]) * cw[i]
    half = [(base, cdeck[i] - 0.02)] + [(c * edge, top[i] - 0.055 * rise[i] + d * rise[i])
                                        for c, d in zip(roof_crown, roof_lift, strict=True)]
    ys = np.array([-y for y, _ in half] + [y for y, _ in half[-2::-1]])
    zs = [z for _, z in half] + [z for _, z in half[-2::-1]]
    toward_middle = -1.0 if cu[i] > (roof_front + roof_back) / 2 else 1.0
    return np.column_stack((cu[i] * hl + toward_middle * sweep * (ys / hw) ** 2, ys, zs))
  cabin = np.array([cabin_ring(i) for i in range(len(cu))])
  on_roof = (cu <= roof_front + 1e-9) & (cu >= roof_back - 1e-9)
  faces += _loft(cabin, lambda i, b: BODY if 0 < b < cabin.shape[1] - 2 and on_roof[i] and on_roof[i + 1] else GLASS)
  if fine:
    mx, mz = front * hl - 0.2, _car_deck(front) + 0.16
    for sign in (-1, 1):
      root = 0.78 * float(_car_width(front, hw))
      faces.append(((mx + 0.06, sign * root, mz), (mx - 0.12, sign * (hw + 0.07), mz + 0.03), (mx - 0.2, sign * root, mz), BODY))

  vertices, index, parts, normals, centres, starts = [], [], [], [], [], [0]
  for face in faces:
    points, part = np.array(face[:-1], dtype=np.float64), face[-1]
    index.extend(range(len(vertices), len(vertices) + len(points)))
    vertices.extend(points)
    starts.append(starts[-1] + len(points))
    centre = points.mean(axis=0)
    normal = np.cross(points[2] - points[0], points[3] - points[1] if len(points) > 3 else points[1] - points[0])
    norm = np.linalg.norm(normal)
    normal = normal / norm if norm > 1e-12 else np.array([0.0, 0.0, 1.0])
    normals.append(normal if normal @ (centre - (0.0, 0.0, 0.6)) > 0 else -normal)
    centres.append(centre)
    parts.append(part)
  return CarMesh(np.array(vertices), tuple(parts), np.array(normals), np.array(centres),
                 np.einsum('ij,ij->i', normals, centres), np.array(index), tuple(starts))


class ManeuverProgress(NamedTuple):
  key: tuple
  at: float
  observed: float
  distance: float
  target: float
  horizon: float
  exit_horizon: float = 0.0


class RoadDraw(NamedTuple):
  """Cached ops for one road geometry, in meters on the ground: the road fill, then edges + lane lines."""
  road: list
  lines: list


class PathDraw(NamedTuple):
  """Cached path ops in meters on the ground: constant-alpha strips (or per-vertex quads in a per-row color
  mode), the curvature edge, and where the path ends (car frame x, y, heading) for the stop bar."""
  strips: list
  quads: Layer
  curve_edge: list
  end: tuple[float, float, float] | None


class Reference(NamedTuple):
  """The camera that line widths are sized against: the view's height and config at the zoom rounded up to
  WIDTH_REFERENCE_STEP, so road geometry is rebuilt only when the zoom crosses a step, never as it glides."""
  key: tuple
  view: bem.ViewParams


NO_ROAD = RoadDraw([], [])
NO_PATH = PathDraw([], EMPTY, [], None)
_UNSET = object()



def _class_level(anchor) -> tuple[np.ndarray, np.ndarray]:
  """Per segment of an anchor: (road class, bridge deck level), -1 and 0 where the anchor has none (the route's)."""
  get = getattr(anchor, 'class_level', None)
  n = len(anchor.segments)
  return get() if get is not None else (np.full(n, -1, np.int8), np.zeros(n, np.int8))


def _oneway(anchor) -> np.ndarray:
  """Per segment of an anchor: on a one-way road (False for anchors without the flags, such as the route's)."""
  mask = getattr(anchor, 'oneway_mask', None)
  return mask() if mask is not None else np.zeros(len(anchor.segments), bool)


def point_segment_distance(points: np.ndarray, segments: np.ndarray) -> np.ndarray:
  """(P,) distance from each point (P, 2) to the nearest of the segments (S, 2, 2)."""
  a, b = segments[None, :, 0], segments[None, :, 1]
  ab = b - a
  t = np.clip(np.sum((points[:, None] - a) * ab, axis=2) / np.maximum(np.sum(ab * ab, axis=2), 1e-9), 0.0, 1.0)
  closest = a + t[..., None] * ab
  return np.min(np.hypot(*(points[:, None] - closest).transpose(2, 0, 1)), axis=1)

class BirdsEyeRenderer(Widget):
  """3D chase view. Feed it with poll(sm, started_frame) or ingest(...), then render(rect).

  panel=True draws a rounded translucent card (overlay); panel=False fills the rect edge to edge.

  Geometry that only changes with the settings, the lateral state or a new model frame (road, lane lines, path)
  is built once in meters and replayed from cache whatever the camera does. Scene arrays are treated as
  immutable: ingest() replaces them, and the cache keys on their identity.
  """

  def __init__(self, config: bem.BirdsEyeConfig | None = None, text=None,
               source: Callable[[], tuple] | None = None):
    super().__init__()
    self.config = config or bem.BirdsEyeConfig()
    self.text = text or _DefaultText()
    # Returns (sm, started_frame); None means the caller ingests data itself.
    self.source = source
    self.road_fill = True
    self.panel = True
    self.opacity = 1.0
    self.road_style: dict = {}
    self.metric = True
    self.long_control = True
    self.speed_limit_sign = True  # off when the layout's own speed-limit widget draws above the view
    self._maneuver = None
    self._lane_guide = LaneGuide()
    self._lane_split = LaneSplit()
    self._maneuver_pin = None
    self._exit_foot = None
    self._exit_y = None  # (at, lateral place (m)) of the exit sign
    self._turn_position = None
    self.navigation = None        # the screen's NavigationDisplay, set by the caller each frame
    self.map_underlay = None      # starpilot.ui.birds_eye_map.MapUnderlay, from the screen that owns one
    self._map_shift = (0.0, 0.0)  # (lateral m, turn rad) that lays the GPS map on the model's road
    self._map_near: dict = {}
    self._map_locked = False      # the map has been lined up with the model's road: only then is it shown
    self._map_segments = np.empty((0, 2, 2))
    self._map_kinds = np.empty((0, 2), np.int8)
    self._map_lane_count = 0  # this frame's map segments near the car, car frame before alignment
    self._map_lock_at = -math.inf
    self._map_slide_at = -math.inf     # when _map_alignment last ran (the slide's time step)
    self._slab_sides: list | None = None
    self._lane_seen = None             # (grid, left, right, end): the highlighted lane, for _own_road (_build_road)
    self._own_road = None              # OwnRoad: the map road the car is on
    self._map_toward, self._map_matched_at = None, -math.inf  # the last match's (lateral, turn), and when it was made
    self._map_carry = None             # (the map's lateral when a turn began, rad turned since) (_carry_map)
    self._map_heading: tuple | None = None  # (GPS bearing, when) the map was last turned by (_hold_heading)
    self._map_turn_doubt = MAP_TURN_DOUBT   # rad^2: variance of the map's turn
    self._turn_out = math.inf          # m ahead: where the path leaves the highlighted lane (_road_pair)
    self._turning, self._turned_at, self._turn_fade = False, -math.inf, 1.0  # a turn off the road (_watch_turn)
    self._turn_clock: float | None = None
    self._map_lane_shown = (0, 0)      # extra map lane lines shown left and right (_map_lane_lines)
    self._map_slide_target = 0.0       # the lateral it last slid toward
    self._map_catch_up = -math.inf     # until when the slide's speed cap is lifted
    self._map_jump: tuple | None = None  # (lateral, since) of a match on another road, waiting to be believed
    self._map_other: tuple | None = None  # (Road, how sure 0-1) of a road off the car's own that fits the lane better (_other_road)
    self._map_branches: tuple = (None, {})  # (the car's Road, (id of a tile's Anchor, its line) -> the Road through it)
    self._map_other_at = -math.inf
    self._map_vis = 0.0
    self._map_clock: float | None = None
    self._map_colours: tuple = (None, {})  # (alpha, layer key -> Color) of the map tiles
    self._map_placed: list = []   # this frame's [(anchor, pose)] of the map tiles
    self._map_matched = False
    self._map_road: tuple | None = None  # (class, deck level) of the map road the car was last matched to
    self._map_level_at = -math.inf  # when _own_level last ran (MAP_LEVEL_EVERY)
    self._map_level = 0           # the highest deck level of that road just ahead (_own_level)
    self._map_decks = None        # _CpuFill of the bridge decks above the car, filled after its road
    self._ground_clip = None      # (left, top, right, bottom) of the software ground pass's scissor, in its pixels
    self._street_names: list = []       # [(name, anchor, point index, shown since)] of the streets named on the map
    self._street_names_at = -math.inf
    self._building_gpu: dict = {}  # id(BuildingMesh) -> its uploaded buffers
    self.gpu_render = GPU_RENDER  # draw through the GPU pass where it runs (see _gpu_pass)
    self._gpu_parts: dict = {}    # name -> (the op list it was made from, its vertices)
    self._map_gpu: dict = {}      # id(Anchor) -> (anchor, its uploaded MapMesh)
    self._markers = self._marker_pixels = None
    self.objects = ObjectLayer()
    self._lead_courses = LeadCourses()
    self._object_cars = []
    self._car_gpu: dict = {}      # 'ego' / 'lead' -> uploaded car mesh
    self._gpu_route: list = []    # this frame's route ops, for the GPU pass's ground strip
    self._sign_positions: dict = {}
    self._marker_offsets: dict = {}  # (class, track id) -> (drawn x, y, time, drawn minus seen x, y) of each post
    self._marker_turns: dict = {}    # (class, track id) -> when it last stood beside a turn (_posts_stay)
    self._route_approximate = False
    self._map_retry_at = 0.0
    self._control_masks: dict = {}  # id(BuildingMesh) -> (mesh, when, which of its controls are on the car's road)
    self._route_dense: tuple = (None, [])
    self._route_drives: tuple = (None, (), [])  # (the pieces of _route_dense, the traffic, _route_traffic's answer)
    self._route_jobs: bew.LatestJob | None = None
    self._route_lock = 0.0          # m: the route shifted sideways near the car onto the car's lane
    self._route_lock_at: float | None = None
    self.parent_clip: rl.Rectangle | None = None
    self.clock = time.monotonic
    self.clock_ns = time.monotonic_ns  # the logMonoTime clock lane-centering freshness is judged against
    self.scene = BirdsEyeScene(grid=bem.sample_grid(bem.zoomed_config(self.config, bem.far_x_max(self.config))))
    self._throttle_blend = 1.0
    self._last_model_frame = -1
    self._rainbow = None
    self._car_fresh = False  # the last poll read a current carState (the rainbow path scrolls with its speed)
    self._lead_model = None
    self._camera_points: tuple = ()  # radarTracks points from the car's camera, drawn as extra vehicles
    self._cache: dict[str, tuple] = {}
    self._zoom = bem.ZoomFilter(self.config)
    self._zoom_clock: float | None = None
    self.speed_zoom = False       # fixed camera by default; True restores the speed/lead zoom
    self._labels: list[tuple[float, float]] = []  # last drawn label positions, for the jitter filter
    self._limit_frame: tuple[tuple, float | None] | None = None
    self._stop_frames = 0
    self._camera_yaw = 0.0
    self._camera_time = None
    self._profile_file = os.getenv('BIRDS_EYE_PROFILE')
    self._frame_times = []
    if self._profile_file:
      import cProfile
      self._profiler = cProfile.Profile()

  def close(self) -> None:
    """Release buffers owned by this view while its GL context is current."""
    self._marker_pixels = None
    if self._markers is not None:
      rl.unload_texture(self._markers)
      self._markers = None
    if self._route_jobs is not None:
      self._route_jobs.close()
      self._route_jobs = None
    self._route_dense = (None, [])
    if self._map_gpu or self._car_gpu:
      gp = _gpu_pass()
      for _, mesh in self._map_gpu.values():
        gp.release(mesh)
      for mesh in self._car_gpu.values():
        gp.release(mesh)
      self._map_gpu.clear()
      self._car_gpu.clear()
    if self._building_gpu:
      gpu = _gpu()
      for buffers in self._building_gpu.values():
        gpu.release(buffers)
      self._building_gpu.clear()
    self._cache.clear()
    self._gpu_parts.clear()

  # ---- data -------------------------------------------------------------------------------------

  def ingest(self, model=None, radar_state=None, car_state=None, *, engaged=None, experimental=None,
             allow_throttle=None, lat_active=None, lane_centering_direction=None, curve=_UNSET, speed_limit=_UNSET,
             plan=None, op_accel=None, camera_points=None) -> None:
    """Accept one observation. model=None keeps the last good road geometry.

    camera_points (radarTracks points) replace the camera-listed vehicles when given.

    lane_centering_direction is lane_feedback.direction(): -1, 0 or +1 (the side whose line turns blue).
    curve (CurveMark or None) and speed_limit (m/s or None) replace the last value when given."""
    scene = self.scene
    tracks = None
    if model is not None:
      path, accel, lanes, probs, edges, stds = model_lines(model, scene.grid)
      scene.path = bem.smooth(scene.path, path, SMOOTHING) if scene.valid else path
      points = _path_points(model)
      scene.path_points = bem.smooth(scene.path_points, points, SMOOTHING) if scene.valid and points is not None else points
      scene.path_accel = accel
      scene.lanes = [bem.smooth(old, new, SMOOTHING) for old, new in zip(scene.lanes, lanes, strict=False)] \
        if scene.valid and len(scene.lanes) == len(lanes) else lanes
      scene.edges = [bem.smooth(old, new, SMOOTHING) for old, new in zip(scene.edges, edges, strict=False)] \
        if scene.valid and len(scene.edges) == len(edges) else edges
      scene.lane_probs, scene.edge_stds = probs, stds
      scene.draw_distance = camera_draw_distance(model)
      self._ingest_stop(model, radar_state)
      scene.valid = bool(np.isfinite(path).any() or any(np.isfinite(lane).any() for lane in lanes))
      extras = model_extras(model, scene.grid)
      if not np.array_equal(extras.lane_stds, scene.lane_stds):
        scene.lane_stds = extras.lane_stds
      scene.path_curvature = extras.curvature
      scene.yaw_rate = bem.yaw_rate(model)
      scene.lane_ystds, scene.edge_ystds = extras.lane_ystds, extras.edge_ystds
      scene.model_leads = tracks = extras.tracks
      scene.lane_change_state, scene.lane_change_direction = extras.lane_change_state, extras.lane_change_direction
      scene.hard_brake, scene.should_stop = extras.hard_brake, extras.should_stop
      self._lead_model = model
    if radar_state is not None:
      one = radar_state.leadOne
      scene.lead_one_d = float(one.dRel) if one.present and math.isfinite(one.dRel) else None
    if camera_points is not None:
      self._camera_points = tuple(camera_points)
    if radar_state is not None or model is not None:
      scene.leads = self._smooth_leads(scene.leads, scene_leads(radar_state, self._lead_model,
                                                                scene.model_leads if tracks is None else tracks,
                                                                self._camera_points))
    if car_state is not None:
      scene.steering_deg = float(car_state.steeringAngleDeg)
      scene.left_blinker, scene.right_blinker = bool(car_state.leftBlinker), bool(car_state.rightBlinker)
      scene.left_blindspot = bool(getattr(car_state, 'leftBlindspot', False))
      scene.right_blindspot = bool(getattr(car_state, 'rightBlindspot', False))
      v_ego = getattr(car_state, 'vEgo', None)
      scene.v_ego = float(v_ego) if v_ego is not None and math.isfinite(v_ego) else scene.v_ego
      a_ego = getattr(car_state, 'aEgo', None)
      scene.braking = bool(getattr(car_state, 'brakePressed', False)) or any(
        isinstance(a, (int, float)) and math.isfinite(a) and a < BRAKE_LIGHT_ACCEL for a in (a_ego, op_accel))
    if engaged is not None:
      scene.engaged = bool(engaged)
    if experimental is not None:
      scene.experimental = bool(experimental)
    if allow_throttle is not None:
      scene.allow_throttle = bool(allow_throttle)
    if lat_active is not None:
      scene.lat_active = bool(lat_active)
    if lane_centering_direction is not None:
      scene.lane_centering_direction = int(np.sign(lane_centering_direction))
    if curve is not _UNSET:
      scene.curve = curve
    if plan is not None:
      scene.plan_accel = plan_accel_on_grid(plan, scene.grid)
    if speed_limit is not _UNSET:
      scene.speed_limit_mps = float(speed_limit) if speed_limit is not None and math.isfinite(speed_limit) and speed_limit > 0 else None

  def _ingest_stop(self, model, radar_state) -> None:
    """A planned stop with no lead to stop behind (a stop sign or red light), shown once it persists."""
    try:
      d = bem.planned_stop(model.velocity.x, model.position.x)
    except AttributeError:
      d = None
    if d is not None and radar_state is not None:
      for lead in (radar_state.leadOne, radar_state.leadTwo):
        if lead.present and math.isfinite(lead.dRel) and lead.dRel + EGO_FRONT < d + 15.0:
          d = None  # the lead is what it is stopping for
          break
    if d is None or not STOP_LINE_RANGE[0] < d < STOP_LINE_RANGE[1]:
      self._stop_frames = 0
      self.scene.stop_d = None
      return
    self._stop_frames += 1
    previous = self.scene.stop_d
    smoothed = d if previous is None else previous + 0.3 * (d - previous)
    self.scene.stop_d = smoothed if self._stop_frames >= STOP_LINE_FRAMES else None

  @staticmethod
  def _smooth_leads(previous, current):
    out = []
    for lead in current:
      match = next((p for p in previous if p.radar == lead.radar and abs(p.d_rel - lead.d_rel) < 5 and abs(p.y - lead.y) < 1.5), None)
      if match is not None:
        lead = replace(lead, d_rel=match.d_rel + (lead.d_rel - match.d_rel) * LEAD_SMOOTHING,
                       y=match.y + (lead.y - match.y) * LEAD_SMOOTHING)
      out.append(lead)
    return out

  def poll(self, sm, started_frame: int) -> None:
    """Read SubMaster services; road geometry changes only on a fresh modelV2."""
    def fresh(name):
      return bool(sm.valid.get(name, False) if hasattr(sm.valid, 'get') else sm.valid[name]) and sm.recv_frame[name] >= started_frame

    model = None
    if fresh('modelV2') and sm.updated['modelV2'] and sm.recv_frame['modelV2'] != self._last_model_frame:
      model = sm['modelV2']
      self._last_model_frame = sm.recv_frame['modelV2']
    alive, received = getattr(sm, 'alive', None), sm.recv_frame
    model_frame = received.get('modelV2', started_frame) if hasattr(received, 'get') else received['modelV2']
    if model_frame < started_frame or (hasattr(alive, 'get') and alive.get('modelV2') is False):
      # The model is from an earlier drive or has stopped: its road and leads are not drawn as if they were live.
      self.scene.valid = False
      self.scene.model_leads, self._lead_model = [], None
      self.scene.leads = [lead for lead in self.scene.leads if lead.radar]
    radar = sm['radarState'] if fresh('radarState') else None
    if radar is None:
      # No current radarState: its leads go, and the zoom and the path's end stop following the last one.
      self.scene.lead_one_d = None
      self.scene.leads = [lead for lead in self.scene.leads if not lead.radar]
    camera_points = ()
    if 'radarTracks' in getattr(sm, 'data', {}) and fresh('radarTracks'):
      camera_points = sm['radarTracks'].points
    car = sm['carState'] if fresh('carState') else None
    self._car_fresh = car is not None
    engaged = experimental = allow = None
    if fresh('selfdriveState'):
      engaged = sm['selfdriveState'].enabled
      experimental = sm['selfdriveState'].experimentalMode
    plan = None
    if fresh('longitudinalPlan'):
      allow = sm['longitudinalPlan'].allowThrottle or not self.long_control
      if self.long_control and sm.updated['longitudinalPlan']:
        plan = sm['longitudinalPlan']
    lat_active = bool(fresh('carControl') and sm['carControl'].latActive)
    op_accel = None
    if fresh('carControl') and getattr(sm['carControl'], 'longActive', False):
      op_accel = float(sm['carControl'].actuators.accel)
    # Blue only while the fork's own freshness and consistency rules say the correction applies, on its side.
    lane_dir = self._lane_centering_direction(sm, started_frame) if lat_active else 0
    now_ns = self.clock_ns()
    # Between modelV2 messages the road keeps its last good frame; leads, wheel and blinkers still follow.
    self.ingest(model, radar, car, engaged=engaged, experimental=experimental, allow_throttle=allow,
                lat_active=lat_active, lane_centering_direction=lane_dir,
                curve=read_curve(sm, now_ns, started_frame), speed_limit=self._read_speed_limit(sm, now_ns, started_frame),
                plan=plan, op_accel=op_accel, camera_points=camera_points)

  def _lane_centering_direction(self, sm, started_frame: int) -> int:
    try:
      from openpilot.starpilot.lateral.lane_feedback import direction
    except ImportError:
      return 0
    return direction(sm, self.clock_ns(), started_frame)

  def _read_speed_limit(self, sm, now_ns: int, started_frame: int) -> float | None:
    """The valid SLC speed limit (m/s) through the UI's own qualified readers; decoded once per slcState frame."""
    try:
      from openpilot.starpilot.ui.runtime_snapshot import display_message
      from openpilot.starpilot.ui.onroad_state import ObservationKind, speed_limit_from_message
    except ImportError:
      return None
    message = display_message(sm, 'slcState', now_ns, after_frame=started_frame)
    if message is None:
      return None
    frame = (int(sm.recv_frame['slcState']), id(message))
    if self._limit_frame is None or self._limit_frame[0] != frame:
      observation = speed_limit_from_message(message)
      value = observation.speed_limit_mps if observation.kind == ObservationKind.VALID else None
      # The message is kept so its id in the key cannot be reused by a later one.
      self._limit_frame = (frame, float(value) if value is not None and math.isfinite(value) and value > 0 else None, message)
    return self._limit_frame[1]

  # ---- caching ----------------------------------------------------------------------------------

  def _cached(self, name: str, key, build, keep=None):
    """build() once per key. keep holds the objects whose ids are in the key, so those ids stay unique."""
    hit = self._cache.get(name)
    if hit is not None and hit[0] == key:
      return hit[1]
    value = build()
    self._cache[name] = (key, value, keep)
    return value

  # ---- drawing ----------------------------------------------------------------------------------

  def _render(self, rect: rl.Rectangle):
    if self._profile_file:
      start = time.perf_counter()
      self._profiler.runcall(self._render_frame, rect)
      self._frame_times.append((time.perf_counter() - start) * 1000)
      if len(self._frame_times) == 240:
        from openpilot.common.swaglog import cloudlog
        p95, p99 = np.percentile(self._frame_times, [95, 99])
        cloudlog.info(f'birds-eye profiled frame ms p95={p95:.1f} p99={p99:.1f} GPU pass={bool(self.gpu_render and _gpu_pass_state)}')
        self._profiler.dump_stats(self._profile_file)
        self._profiler.clear()
        self._frame_times.clear()
    else:
      self._render_frame(rect)

  def _render_frame(self, rect):
    if self.source is not None:
      load = getattr(self, 'projection_load', None)
      if load:
        began = time.thread_time()
      sm, started_frame = self.source()
      self.poll(sm, started_frame)
      if load:
        load.add("poll", began)
    self.draw(rect)

  def view_config(self) -> bem.BirdsEyeConfig:
    """self.config zoomed for the current speed, widened to keep a radar leadOne on screen (filtered and quantized: see
    bem.ZoomFilter). Calling it advances the zoom filter by the time since the last call."""
    if self._zoom.cfg is not self.config:
      self._zoom = bem.ZoomFilter(self.config)
    now = self.clock()
    dt = 0.0 if self._zoom_clock is None else now - self._zoom_clock
    self._zoom_clock = now
    lead = self.scene.lead_one_d
    lead_front = lead + EGO_FRONT + LEAD_LENGTH if lead is not None else None
    if not self.speed_zoom:
      self._zoom.value = self._zoom.x_max = self.config.x_max
      return self.config
    return bem.zoomed_config(self.config, self._zoom.update(self.scene.v_ego, dt, lead_front))

  def _views(self, rect, cfg: bem.BirdsEyeConfig) -> tuple[bem.ViewParams, Reference]:
    """The camera for this frame and the reference that line widths are sized against.

    The camera follows the zoom filter's unquantized value, so it glides; only the matrix changes with it."""
    value = self._zoom.value
    x_max = cfg.x_max if value is None else round(min(value, bem.far_x_max(self.config)), 2)
    now = self.clock()
    dt = 0.0 if self._camera_time is None else min(0.1, max(0.0, now - self._camera_time))
    self._camera_time = now
    target = max(-0.03, min(0.03, 0.18 * self._heading_at(self.scene, min(35.0, 0.4 * x_max)))) if self.scene.valid else 0.0
    self._camera_yaw += (target - self._camera_yaw) * -math.expm1(-dt / 1.0)
    yaw = round(self._camera_yaw, 3)
    key = (float(rect.x), float(rect.y), float(rect.width), float(rect.height), x_max, self.config, yaw)
    view = self._cached('view', key, lambda: bem.view_params(rect, bem.zoomed_config(self.config, x_max), yaw=yaw))
    return view, self._reference(rect.height, x_max)

  def _reference(self, height: float, x_max: float) -> Reference:
    step = math.ceil(x_max / WIDTH_REFERENCE_STEP - 1e-9) * WIDTH_REFERENCE_STEP
    key = (float(height), step, self.config)

    def build():
      square = SimpleNamespace(x=0.0, y=0.0, width=float(height), height=float(height))
      return Reference(key, bem.view_params(square, bem.zoomed_config(self.config, step)))
    return self._cached('reference', key, build)

  def draw(self, rect: rl.Rectangle) -> None:
    from openpilot.starpilot.ui import clip
    view, reference = self._views(rect, self.view_config())
    self._turn_position = None
    self._advance_maneuver()
    self._guide_lanes()
    # The software ground pass covers everything below the far edge with _ground_plane: the panel is filled above it only.
    background = getattr(self, 'projection_background', None)
    field = bem.far_edge_y(rect, self.config) if not self.gpu_render else None
    composed = field is not None and not self.panel and background is not None and background(rect, field, BACKGROUND, GROUND)
    if not composed:
      self._background(rect, field)
    clip.begin_scissor_mode(rect.x, rect.y, rect.width, rect.height)
    _raw.rlDisableBackfaceCulling()
    try:
      scene = self.scene
      leads = self._lead_poses(scene, view)
      load = getattr(self, 'projection_load', None)
      gp = _gpu_pass() if self.gpu_render else None
      if gp is not None:
        self._draw_gpu(gp, scene, rect, view, reference, leads)
        self._route_status(rect)
        return
      # The ground stops at the far edge (bem.far_edge_y): map tiles reaching past x_max stay out of the band above.
      field = bem.far_edge_y(rect, self.config)
      clip.begin_scissor_mode(rect.x, field, rect.width, rect.y + rect.height - field)
      self._ground_clip = (rect.x, field, rect.x + rect.width, rect.y + rect.height)
      if not composed:
        self._ground_plane(rect, field)
      saved = _begin_ground(view)
      ground: list = []
      run = _run if saved is not None else ground.extend

      def flush_ground():
        if ground:
          _run_ground(ground, view)
          ground.clear()

      try:
        if load:
          began = time.thread_time()
        route = self._map(scene, view.x_max, tiles=True, ground=view if saved is None else None)
        if load:
          load.add("map", began)
        self._update_objects(scene, view, leads)
        if load:
          began = time.thread_time()
        road = None
        if scene.valid:
          self._update_throttle(scene)
          self._watch_turn(scene)
          road = self._road_draw(scene, reference)
          own = self._own_road_ops(scene)
          if load:
            load.add("road", began)
          run(own)
          run(road.road)
        if self._map_decks is not None:  # overpasses cross over the car's road, under its lane lines and path
          flush_ground()
          self._map_decks.flush()
          self._map_decks = None
        if road is not None:
          run(road.lines)
        run(route)
        if scene.valid:
          path = self._path_draw(scene, reference)
          run(path.strips)
          if path.quads:
            flush_ground()
            with _software_ground(view) if saved is None else nullcontext():
              _emit(path.quads)
          run(path.curve_edge)
          run(self._marks(scene, reference, path))
        run(self._lane_change_ghost(scene))
        run(self._lead_previews(scene, leads))
        run(self._shadows([pose for _, pose in leads]))
        self._ego_ground(run)
        flush_ground()
        if load:
          load.add("ground", began)
      finally:
        _end_ground(saved)
        clip.begin_scissor_mode(rect.x, rect.y, rect.width, rect.height)
      if load:
        began = time.thread_time()
      self._horizon(rect, field)
      self._street_labels(rect, view)
      if scene.valid:
        self._traffic_controls(scene, rect, view)
        self._curve_label(scene, rect, view)
      self._turn_chevrons(rect, view)
      self._exit_sign(scene, rect, view)
      self._leads(scene, rect, view, leads)
      self._ego(scene, view)
      self._route_status(rect)
      self._speed_limit_sign(scene, rect)
      if load:
        load.add("overlays", began)
    finally:
      rl.rl_draw_render_batch_active()
      _raw.rlEnableBackfaceCulling()
      if self.parent_clip is not None:
        clip.begin_scissor_mode(self.parent_clip.x, self.parent_clip.y, self.parent_clip.width, self.parent_clip.height)
      else:
        clip.end_scissor_mode()

  def _update_throttle(self, scene) -> None:
    if scene.path is not None:
      target = 1.0 if scene.allow_throttle else 0.0
      self._throttle_blend += (target - self._throttle_blend) * 0.2
      if abs(target - self._throttle_blend) < 0.01:  # settle, so the cached path stops being rebuilt
        self._throttle_blend = target

  def _cross_streets(self):
    if self.map_underlay is None or not self._map_locked or not self._map_matched or self._map_road is None:
      return []
    # Ignore route-only segments and roads crossing on another bridge deck.
    kinds = self._map_kinds
    same_level = (kinds[:, 0] >= 0) & (kinds[:, 1] == self._map_road[1])
    return cross_streets(self._map_segments[same_level], self._map_shift)

  def _update_objects(self, scene, view, leads):
    # Both renderers have now placed this frame's map in the car frame.
    load = getattr(self, 'projection_load', None)
    if load:
      started = time.thread_time()
    self._object_cars = self.objects.update(scene.v_ego, scene.valid, leads, view.x_max, LEAD_LENGTH,
                                            lambda x: self._road_heading(scene, x) if x > 0 else 0.,
                                            scene, self._cross_streets)
    if load:
      load.add("objects", started)

  # ---- the GPU pass ------------------------------------------------------------------------------

  def _draw_gpu(self, gp: beg.GpuPass, scene, rect, view, reference, leads) -> None:
    """Draw the model road, navigation guidance and cars, then the screen-space signs."""
    self._gpu_route = self._map(scene, view.x_max)
    self._update_objects(scene, view, leads)
    modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
    if np.allclose(outer, modelview):
      outer = np.eye(4)
    camera = _matrix_array(gp.projection()) @ modelview @ outer @ bem.depth_matrix(view)
    speed = scene.v_ego if math.isfinite(scene.v_ego) else 0.0
    gp.begin(camera, view.position, self.clock(), (GPU_FOG_START * view.x_max, GPU_FOG_END * view.x_max),
             (EGO_FRONT - EGO_LENGTH / 2, 0.0), GPU_FLOW_BASE + GPU_FLOW_RATE * speed, 1.0 if scene.engaged else 0.0,
             EGO_FRONT - 0.5)
    cars = False
    try:
      gp.mode(beg.MODE_GROUND)
      gp.shape(0.0, 0.0, 0.0, GHOST_OUTLINE)
      gp.draw(self._gpu_ground(gp, scene, reference, leads))
      if gp.depth_bits() != 0:
        gp.depth(True, clear=True)
        self._gpu_cars(gp, scene, leads)
        cars = True
    finally:
      gp.end()
    self._street_labels(rect, view)
    if scene.valid:
      self._traffic_controls(scene, rect, view)
      self._curve_label(scene, rect, view)
    self._turn_chevrons(rect, view)
    self._exit_sign(scene, rect, view)
    self._road_name(rect)
    if cars:
      self._gpu_lead_label(scene, rect, view, leads)
      self._blinkers(scene, view)
    else:  # no depth buffer on this target: the classic painter's-order bodies
      self._leads(scene, rect, view, leads)
      self._ego(scene, view)
    self._speed_limit_sign(scene, rect)

  def _gpu_road(self, scene, reference: Reference) -> np.ndarray:
    """The road fill, edges and lane lines as one strip piece, on the same cache key as _road_draw."""
    reach = round(max(scene.draw_distance, ROAD_MIN_REACH) * 2) / 2
    self._map_lane_count = self._map_lanes()
    style = self.road_style
    arrays = (scene.grid, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds,
              *scene.lane_ystds, *scene.edge_ystds)
    key = (reference.key, self.opacity, self.road_fill, style.get('laneLines'), tuple(map(id, arrays)), reach,
           scene.lat_active, scene.lane_centering_direction, self._map_lane_count)
    return self._cached('gpu_road', key, lambda: self._build_gpu_road(scene, reference, reach), keep=arrays)

  def _build_gpu_road(self, scene, reference: Reference, reach: float) -> np.ndarray:
    """_build_road's ribbons, each line one strip whose soft end fades per vertex."""
    grid = scene.grid
    start, top = self.config.x_min, reference.view.x_max if SOFT_ENDS or ROAD_SOFT_ENDS else -math.inf
    parts: list = []
    pair = self._road_pair(scene)
    if pair:
      (a, a_std), (b, b_std) = pair
      end = min(reach, bem.std_end(grid, a_std), bem.std_end(grid, b_std))
      rows = bem.line_rows(grid, np.where(np.isfinite(b), a, np.nan), end, start, TAIL_STEP, top)
      if rows is not None:
        xs, ya, ok, end, fade = rows
        ok_b = np.isfinite(b)
        yb = np.interp(xs, grid[ok_b], b[ok_b]) if np.count_nonzero(ok_b) >= 2 else np.full(xs.shape, np.nan)
        parts += _gpu_ribbon(np.stack((xs, ya), axis=1), np.stack((xs, yb), axis=1), ok & np.isfinite(yb), ROAD,
                             bem.taper(xs, end, fade) * 255 * self.opacity)  # opaque: no map road shows through it
    styles = self._line_styles(scene)
    rows = [bem.line_rows(grid, line[0], min(reach, bem.std_end(grid, line[5])), start, TAIL_STEP, top) for line in styles]
    batches: dict = {}
    for i, r in enumerate(rows):
      if r is not None:
        batches.setdefault((r[0].size, float(r[0][0]), r[3], r[4]), []).append(i)
    lines: dict = {}
    for members in batches.values():
      xs, _, _, end, fade = rows[members[0]]
      lateral = np.stack([rows[i][1] for i in members])
      ok = np.stack([rows[i][2] for i in members])
      centre = np.stack((np.broadcast_to(xs, lateral.shape), lateral), axis=-1)
      width_m, min_px = np.array([(styles[i][1], styles[i][2]) for i in members]).T
      half = np.maximum(width_m[:, None], min_px[:, None] * bem.meters_per_pixel(xs, reference.view)[None, :]) / 2
      left, right = bem.ribbon_sides(centre, half, ok)
      taper = bem.taper(xs, end, fade)
      for k, i in enumerate(members):
        lines[i] = _gpu_ribbon(left[k], right[k], ok[k], styles[i][3], taper * styles[i][4])
    for i in range(len(styles)):  # edges, then lane lines, as _build_road draws them
      parts += lines.get(i, [])
    return beg.join(parts)

  def _gpu_path(self, scene, reference: Reference):
    """(halo, path, curve-edge vertices, end pose) on the same cache key as _path_draw."""
    from openpilot.starpilot.ui.road_colors import path_mode
    if scene.path is None:
      return None
    end = round(self._path_end(scene, scene.draw_distance) * 4) / 4
    style = self.road_style
    mode = path_mode(style)
    build = lambda: self._build_gpu_path(scene, reference, end)  # noqa: E731
    if scene.engaged and mode == 'rainbow':
      return build()
    arrays = (scene.grid, scene.path, self._accel(scene), scene.path_curvature)
    key = (reference.key, self.opacity, tuple(map(id, arrays)), end, self._throttle_blend, scene.engaged, scene.experimental,
           mode, style.get('path'))
    return self._cached('gpu_path', key, build, keep=arrays)

  def _build_gpu_path(self, scene, reference: Reference, end: float):
    """_build_path's ribbon with its color per row and its soft end per vertex, plus its halo."""
    grid, ys_all = scene.grid, scene.path
    x0 = EGO_FRONT - 0.5
    runs = bem.valid_runs(np.isfinite(ys_all) & (grid >= x0) & (grid <= end))
    if not runs or runs[0][1] - runs[0][0] < 1:
      return None
    lo, hi = runs[0]
    gx, gy = grid[lo:hi], ys_all[lo:hi]
    if hi < grid.size and math.isfinite(ys_all[hi]) and end > gx[-1] + 0.05:
      gx = np.append(gx, end)
      gy = np.append(gy, np.interp(end, grid[hi - 1:hi + 1], ys_all[hi - 1:hi + 1]))
    if gx.size < 2:
      return None
    fade = bem.end_fade_length(gx[0], gx[-1]) if SOFT_ENDS else 0.0
    body = gx[gx < gx[-1] - fade - 1e-6]
    xs = np.concatenate((body, np.arange(gx[-1] - fade, gx[-1] - 1e-6, TAIL_STEP), [gx[-1]]))
    ys = np.interp(xs, gx, gy)
    ok = np.ones(xs.size, dtype=bool)
    left, right = bem.ribbon_sides(np.stack((xs, ys), axis=1), self._half_width(PATH_WIDTH, PATH_MIN_PX, xs, reference), ok)
    taper = bem.taper(xs, xs[-1], fade)
    if self._per_vertex_path(scene):
      accel = self._accel(scene)
      accel_rows = np.interp(xs, grid, np.nan_to_num(accel)) if accel is not None else np.empty(0)
      rows = self._path_rows(scene, (xs - xs[0]) / max(1e-3, xs[-1] - xs[0]), accel_rows)
      rgb, alpha = rows[:, :3], rows[:, 3] * taper
    else:
      rgb, alpha = self._path_rgb_alpha(scene)
      alpha = taper * alpha
    alpha = alpha * GPU_PATH_ALPHA
    halo = beg.join(_gpu_ribbon(left, right, ok, rgb, alpha * PATH_GLOW_ALPHA, beg.GLOW, PATH_GLOW_SPREAD))
    path = beg.join(_gpu_ribbon(left, right, ok, rgb, alpha, beg.PATH))
    edge = beg.join(_op_vertices(self._curve_edge(scene, xs, left, right, np.broadcast_to(alpha / 255, xs.shape))))
    heading = math.atan2(ys[-1] - ys[-2], xs[-1] - xs[-2])
    return halo, path, edge, (float(xs[-1]), float(ys[-1]), heading)

  def _horizon(self, rect, field: float) -> None:
    """The map fades into the background toward its far edge, as a navigation map meets its horizon, instead of
    stopping at a hard line: one gradient quad (two triangles; its cost is the fill of a thin band)."""
    if self._map_vis <= 0.0:
      return
    height = HORIZON_FADE * (rect.y + rect.height - field)
    a = int(255 * self.opacity * self._map_vis)
    sky = PANEL_FILL[:3] if self.panel else BACKGROUND  # what _background left above the field
    rl.draw_rectangle_gradient_v(int(rect.x), int(field), int(rect.width), int(height), rl.Color(*sky, a), rl.Color(*sky, 0))

  def _street_labels(self, rect, view) -> None:
    """The names of the cross streets ahead, on the map beside the car's path, like a navigation map's. Which streets is
    worked out every STREET_LABEL_RECHECK_S from points built with each tile; a named street keeps its label until it
    leaves the view, so labels never flicker between neighbors."""
    if self._map_vis <= 0.0 or not self._map_placed:
      self._street_names = []
      return
    from openpilot.starpilot.ui.birds_eye_map import to_car
    lateral, turn = self._map_shift
    poses = {id(anchor): pose for anchor, pose in self._map_placed}
    near, far = STREET_LABEL_NEAR, STREET_LABEL_FAR * view.x_max
    now = self.clock()
    if now - self._street_names_at >= STREET_LABEL_RECHECK_S:
      self._street_names_at = now
      self._street_names = self._pick_labels(lateral, turn, near, far, now)
    if not self._street_names:
      return
    size = self._font_size(rect) * 0.55
    alpha = 255 * self.opacity * self._map_vis
    field = bem.far_edge_y(rect, self.config)
    ceiling = field + HORIZON_FADE * (rect.y + rect.height - field)  # not in the band where the map fades out
    boxes: list = []  # labels go nearest first; a farther one that would overlap a drawn one is skipped this frame
    for name, anchor, index, since in self._street_names:
      pose = poses.get(id(anchor))
      if pose is None:
        continue
      x, y = to_car(anchor.labels.points[index:index + 1], *pose, lateral, turn)[0]
      if not near * 0.5 < x < view.x_max:
        continue
      sx, sy = bem.car_to_widget(np.array([[x, y]]), rect, self.config, view)[0]
      w, h = self.text.measure(name, size)
      left, top = round(sx - w / 2), round(sy - h * 1.1)
      if left < rect.x or left + w > rect.x + rect.width or top < ceiling:
        continue
      box = (left - 4, top - 2, left + w + 4, top + h + 2)
      if any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes):
        continue
      boxes.append(box)
      a = alpha * min(1.0, (now - since) / STREET_LABEL_FADE_S)
      self.text.draw(name, size, left + 1, top + 2, _color((0, 0, 0), a))  # one shadow pass: text costs per glyph
      self.text.draw(name, size, left, top, _color(STREET_LABEL_RGB, a))

  def _pick_labels(self, lateral: float, turn: float, near: float, far: float, now: float) -> list:
    """[(name, anchor, point index, shown since)]: for each cross street ahead, its label point nearest
    STREET_LABEL_PREFER beside the car's path; streets already named first, then the nearest, at most STREET_LABEL_MAX."""
    from openpilot.starpilot.ui.birds_eye_map import to_car
    shown = {name: since for name, _, _, since in self._street_names}
    best: dict = {}
    for anchor, pose in self._map_placed:
      labels = getattr(anchor, 'labels', None)
      if labels is None or not len(labels.points):
        continue
      x, y = to_car(labels.points, *pose, lateral, turn).T
      side = np.abs(y)
      crossing = np.abs(np.sin(labels.headings - pose[2] + turn)) >= STREET_LABEL_CROSS
      for i in np.flatnonzero((x > near) & (x < far) & (side > STREET_LABEL_SIDE[0]) & (side < STREET_LABEL_SIDE[1]) & crossing).tolist():
        name = labels.names[i]
        score = abs(side[i] - STREET_LABEL_PREFER)
        if name not in best or score < best[name][0]:
          best[name] = (score, float(x[i]), anchor, i)
    order = sorted(best, key=lambda name: (name not in shown, best[name][1]))[:STREET_LABEL_MAX]
    return [(name, best[name][2], best[name][3], shown.get(name, now)) for name in order]

  def _road_name(self, rect) -> None:
    """The name of the road the car is on (mapd), in a dark pill at the bottom centre, while the map is shown."""
    underlay = self.map_underlay
    reader = getattr(underlay, 'road_name', None) if underlay is not None else None
    try:
      name = str(reader()) if reader is not None else ''
    except Exception:
      name = ''
    if not name:
      return
    size = self._font_size(rect) * 0.7
    w, h = self.text.measure(name, size)
    pad_x, pad_y = size * 0.7, size * 0.3
    box = rl.Rectangle(rect.x + (rect.width - w) / 2 - pad_x, rect.y + rect.height - h - 2 * pad_y - 10, w + 2 * pad_x, h + 2 * pad_y)
    a = self.opacity
    rl.draw_rectangle_rounded(box, 1.0, 12, rl.Color(12, 14, 20, int(ROAD_NAME_ALPHA * a)))
    rl.draw_rectangle_rounded_lines_ex(box, 1.0, 12, 1.5, rl.Color(90, 100, 124, int(ROAD_NAME_ALPHA * a)))
    self.text.draw(name, size, round(box.x + pad_x), round(box.y + pad_y), rl.Color(236, 240, 248, int(255 * a)))

  def _gpu_part(self, name: str, ops, convert) -> np.ndarray | None:
    """convert(ops) joined into one strip piece, kept for as long as the renderer's cache hands back the same list."""
    if not ops:
      return None
    held = self._gpu_parts.get(name)
    if held is not None and held[0] is ops:
      return held[1]
    vertices = beg.join(convert(ops))
    self._gpu_parts[name] = (ops, vertices)
    return vertices

  def _gpu_ground(self, gp: beg.GpuPass, scene, reference, leads):
    """Everything on the road as one strip in the stream buffer, in painter's order: the route, the road, its
    lines, the path's halo and the path, the marks on it, the lane-change ghost, lead previews, shadows, tyres."""
    parts = [self._gpu_road(scene, reference)] if scene.valid else []
    parts.append(self._gpu_part('route', self._gpu_route, _op_vertices))
    if scene.valid:
      self._update_throttle(scene)
      path = self._gpu_path(scene, reference)
      if path is not None:
        parts += path[:3]
      parts.append(beg.join(_op_vertices(self._marks(scene, reference, SimpleNamespace(end=path[3] if path else None)))))
    parts.append(self._gpu_part('ghost', self._lane_change_ghost(scene), _op_vertices))
    a = self.opacity
    body = (LEAD_LENGTH / 2, LEAD_WIDTH / 2, SHADOW_RADIUS)
    for x, y, px, py, heading, rgb in self._preview_places(scene, leads):
      parts += [beg.fan(self._preview_link(x, y, px, py), _rgba(rgb, 90 * a)),
                beg.shape_quad(px, py, heading, body, _rgba(rgb, PREVIEW_ALPHA * a), beg.OUTLINE, reach=0.2)]
    ego = (EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0)
    if scene.engaged:  # the car floats on a glow of the path's color
      grow, blur, radius, alpha = UNDERGLOW
      rgb = self._path_rgb_alpha(scene)[0]
      parts.append(beg.shape_quad(*ego, (EGO_LENGTH / 2 + grow, EGO_WIDTH / 2 + grow, radius + grow), _rgba(rgb, alpha * a),
                                  beg.SOFT, blur, reach=2 * blur))
    braking = [pose for lead, pose in leads if lead.braking] + ([ego] if scene.braking else [])
    for x, y, heading in braking:  # tail lights on the road behind a braking car
      length, width, blur, alpha = BRAKE_GLOW
      back = LEAD_LENGTH / 2 + length * 0.7
      parts.append(beg.shape_quad(x - back * math.cos(heading), y - back * math.sin(heading), heading, (length, width, width),
                                  _rgba(EGO_BRAKE, alpha * a), beg.SOFT, blur, reach=2 * blur))
    shadow = (LEAD_LENGTH / 2 + SHADOW_GROW, LEAD_WIDTH / 2 + SHADOW_GROW, SHADOW_RADIUS)
    for x, y, heading in [pose for _, pose in leads] + [ego]:
      parts.append(beg.shape_quad(x, y, heading, shadow, (0, 0, 0, int(GPU_SHADOW_ALPHA * a)), beg.SOFT, SHADOW_SOFT,
                                  reach=2 * SHADOW_SOFT))
    parts.append(self._gpu_part('tyres', self._front_tyres(scene.steering_deg), _op_vertices))
    return gp.stream_upload(parts)

  def _gpu_map_tiles(self, gp: beg.GpuPass, tiles) -> None:
    """Each placed map tile's mesh in one call; at most one new tile is uploaded a frame, and tiles the underlay
    dropped are released."""
    underlay = self.map_underlay
    alive = {id(anchor) for anchor in getattr(underlay, 'geometry', {}).values()} if underlay is not None else set()
    for key in [k for k in self._map_gpu if k not in alive]:
      gp.release(self._map_gpu.pop(key)[1])
    uploads = 1
    for anchor, model, alpha in tiles:
      held = self._map_gpu.get(id(anchor))
      if held is None or held[0] is not anchor:
        drawn = anchor.drawn
        if uploads <= 0 or not isinstance(drawn, MapMesh) or not len(drawn.vertices):
          continue
        held = self._map_gpu[id(anchor)] = (anchor, gp.upload(drawn.vertices))
        uploads -= 1
      gp.mode(beg.MODE_GROUND, (1.0, 1.0, 1.0, alpha))
      gp.draw(held[1], model)

  def _gpu_buildings(self, gp: beg.GpuPass) -> None:
    got = self._building_tiles()
    if got is None:
      return
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix
    gpu, drawn = got
    lateral, turn = self._map_shift
    gp.mode(beg.MODE_BUILDING, (1.0, 1.0, 1.0, self.opacity * self._map_vis))
    for buffers, pose in drawn:
      gp.draw_with(lambda b=buffers: gpu.bind(b), buffers[3], pose_matrix(*pose, lateral=lateral, turn=turn))

  def _gpu_car_mesh(self, gp: beg.GpuPass, name: str, length: float, width: float):
    mesh = self._car_gpu.get(name)
    if mesh is None:
      mesh = self._car_gpu[name] = gp.upload(beg.car_vertices(_car_mesh(length, width, fine=name == 'ego')), beg.GL_TRIANGLES)
    return mesh

  def _gpu_cars(self, gp: beg.GpuPass, scene, leads) -> None:
    """The lead bodies and the ego as lit meshes, depth tested against each other and the buildings."""
    if leads or self._object_cars:
      lead_mesh = self._gpu_car_mesh(gp, 'lead', LEAD_LENGTH, LEAD_WIDTH)
    if self._object_cars:
      gp.car_colours(OBJECT_CAR, LEAD_GLASS, LEAD_LIGHT, 0.)
      for alpha, pose in self._object_cars:
        gp.mode(beg.MODE_CAR, (1., 1., 1., OBJECT_CAR_ALPHA * alpha * self.opacity))
        gp.draw(lead_mesh, beg.placement(*pose))
    for lead, pose in leads:
      rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
      lit = lead.braking or (scene.hard_brake and lead is leads[-1][0])
      gp.car_colours(rgb, LEAD_GLASS, EGO_BRAKE if lit else LEAD_LIGHT, 1.0 if lit else 0.0)
      gp.mode(beg.MODE_CAR, (1.0, 1.0, 1.0, (1.0 if lead.radar else 0.7) * self.opacity))
      gp.draw(lead_mesh, beg.placement(*pose))
    gp.car_colours(EGO_BODY, EGO_GLASS, EGO_BRAKE if scene.braking else EGO_LIGHT, 1.0 if scene.braking else 0.0)
    gp.mode(beg.MODE_CAR, (1.0, 1.0, 1.0, self.opacity))
    gp.draw(self._gpu_car_mesh(gp, 'ego', EGO_LENGTH, EGO_WIDTH), beg.placement(EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0))

  def _gpu_lead_label(self, scene, rect, view, leads) -> None:
    """The closest lead's distance, beside its body's outline on screen."""
    if not leads:
      self._labels = []
      return
    lead, (x, y, heading) = leads[-1]
    rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
    plan = car_plan(x, y, heading, LEAD_LENGTH, LEAD_WIDTH)
    corners = np.concatenate((np.column_stack((plan, np.zeros(len(plan)))), np.column_stack((plan, np.full(len(plan), ROOF_HEIGHT)))))
    screen = bem.car_to_widget(corners, None, view=view)
    previous, self._labels = self._labels, []
    self._lead_label(lead, rgb, screen, rect, self._font_size(rect), previous, scene.hard_brake)

  def _roundness(self, rect) -> float:
    return min(1.0, 2 * PANEL_RADIUS / max(1.0, min(rect.width, rect.height)))

  def _background(self, rect, field: float | None = None) -> None:
    """The panel or background; with field, only down to a little past it (the ground pass fills the rest), its
    rounded top corners kept: those of the bottom then fall under the ground, which keeps the panel's own."""
    if field is not None:
      radius = self._roundness(rect) * min(rect.width, rect.height) / 2 if self.panel else 0.0
      bottom = min(rect.y + rect.height, field + 2 * radius + 2)
      if bottom < rect.y + rect.height:
        top = rl.Rectangle(rect.x, rect.y, rect.width, bottom - rect.y)
        roundness = 2 * radius / min(top.width, top.height) if radius > 0 else 0.0
        rect = top
        if self.panel:
          rl.draw_rectangle_rounded(rect, min(1.0, roundness), 12, rl.Color(*PANEL_FILL[:3], int(PANEL_FILL[3] * self.opacity)))
          return
    if self.panel:
      rl.draw_rectangle_rounded(rect, self._roundness(rect), 12, rl.Color(*PANEL_FILL[:3], int(PANEL_FILL[3] * self.opacity)))
    else:
      rl.draw_rectangle(int(rect.x), int(rect.y), int(rect.width), int(rect.height), rl.Color(*BACKGROUND, 255))

  def _ground_plane(self, rect, field: float) -> None:
    """The land below the horizon: GROUND at the bottom, easing into the background at the far edge, so the map's
    roads, the car and its lanes stand on ground instead of floating over the empty background (Apollo Dreamview and
    Waymo's rider screen keep an off-road ground color under everything). It covers the pixels the background did."""
    sky = PANEL_FILL[:3] if self.panel else BACKGROUND
    a = int(255 * self.opacity)
    bottom = rect.y + rect.height
    radius = self._roundness(rect) * min(rect.width, rect.height) / 2 if self.panel else 0.0
    if radius > 0:  # the panel's rounded bottom corners: a rounded bar under the gradient's end
      bar = rl.Rectangle(rect.x, bottom - 2 * radius, rect.width, 2 * radius)
      rl.draw_rectangle_rounded(bar, 1.0, 12, rl.Color(*GROUND, a))
    rl.draw_rectangle_gradient_v(int(rect.x), int(field), int(rect.width), int(bottom - radius - field) + 1, rl.Color(*sky, a),
                                 rl.Color(*GROUND, a))

  def _outlined(self, text: str, size: float, x: float, y: float, rgb) -> None:
    """Text in a black outline that grows with it, as the camera's lead info is drawn, so it holds over the road."""
    a = 255 * self.opacity
    o = max(1, round(size / 30))
    for dx, dy in ((-o, -o), (0, -o), (o, -o), (-o, 0), (o, 0), (-o, o), (0, o), (o, o)):
      self.text.draw(text, size, x + dx, y + dy, _color((0, 0, 0), a))
    self.text.draw(text, size, x, y, _color(rgb, a))

  @staticmethod
  def _rows(rgb, alpha, n: int) -> np.ndarray:
    """(n, 4) per-row RGBA of one color (rgb (3,) or (n, 3)) at one alpha."""
    rows = np.empty((n, 4))
    rows[:, :3] = rgb
    rows[:, 3] = alpha
    return rows

  @staticmethod
  def _sample(gradient: Gradient, t: np.ndarray, alpha_scale: float = 1.0) -> np.ndarray:
    """CPU sample of a shader Gradient (colors[0] nearest the car) at fractions t of the path's length."""
    stops = np.asarray(gradient.stops, dtype=np.float64)
    cols = np.array([(c.r, c.g, c.b, c.a) for c in gradient.colors], dtype=np.float64)
    out = np.stack([np.interp(t, stops, cols[:, i]) for i in range(4)], axis=1)
    out[:, 3] *= alpha_scale
    return out

  @staticmethod
  def _half_width(width_m, min_px, xs: np.ndarray, reference: Reference) -> np.ndarray:
    """Half the drawn width (m) of a ribbon at each row: its real width, or min_px pixels of the reference camera
    where that is wider (far away, where a painted line would otherwise shrink below a pixel and shimmer)."""
    return np.maximum(width_m, min_px * bem.meters_per_pixel(xs, reference.view)) / 2

  # ---- road and lines ---------------------------------------------------------------------------

  def _road_draw(self, scene, reference: Reference) -> RoadDraw:
    """Road, edges and lane lines; rebuilt only when the geometry, the draw distance, the width reference or a
    setting changes. The camera is not part of the key: the ops are in meters."""
    reach = round(max(scene.draw_distance, ROAD_MIN_REACH) * 2) / 2  # 0.5 m steps steady the cache key
    self._map_lane_count = self._map_lanes()
    style = self.road_style
    arrays = (scene.grid, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds,
              *scene.lane_ystds, *scene.edge_ystds, scene.path_points)
    fill = self._own_road_fill()
    map_edges = self._map_vis >= 0.5 and self._map_matched
    fade = round(self._turn_fade * 6) / 6 if fill != (ROAD, 215) else 1.0  # in steps, so the cached road rebuilds only a few times
    key = (reference.key, self.opacity, self.road_fill, style.get('laneLines'), tuple(map(id, arrays)), reach,
           scene.lat_active, scene.lane_centering_direction, self._map_lane_count, fill, map_edges, fade)
    return self._cached('road', key, lambda: self._build_road(scene, reference, reach, fill, map_edges, fade), keep=arrays)

  def _own_road_ops(self, scene) -> list:
    """The one lane in front of the car, where the model's own lane lines don't show it: past their end it goes on along
    the map's road (OwnRoad), and in a turn, where they belong to the road being left, it follows the car's path."""
    fill, own = self._own_road_fill(), self._own_road
    if own is None or fill == (ROAD, 215) or not self._map_placed or self.gpu_render:
      return []
    alpha = 255 * min(max((fill[1] - 215) / (255 - 215), 0.0), 1.0) * self.opacity
    ops = []
    lane, fade = self._lane_seen, self._turn_fade
    if fade > 0.0:
      x, sides, joint = 0.0, None, ()
      if lane is not None and lane[3] > 1.0:
        # From inside the highlighted lane, whose far end fades out, along it to its end, and on along the map.
        grid, a, b, x = lane
        joint = [(at * x, bem.lateral_at(grid, side, at * x, math.nan)) for at in LANE_ON_AT for side in (a, b)]
        if math.isfinite(sum(y for _, y in joint)):
          (x0, left0), (_, right0), (_, left), (_, right) = joint[-4:]
          sides = left, right, (left + right - left0 - right0) / 2 / (x - x0)
        else:
          joint = ()
      road = own.beyond(self._map_placed, *self._map_shift, self.clock(), x, sides, joint)
      if road is not None:
        ops.append(_strip(road[0], _rgba(fill[0], alpha * fade * road[1])))
    if fade < 1.0 and scene.path_points is not None:
      along = bem.path_along(scene.path_points, 0.0, min(scene.draw_distance, ROAD_MIN_REACH))
      if along is not None and len(along[1]) >= 2:
        right, left = bew.ribbon(np.concatenate(([(self.config.x_min, 0.0)], along[1])), TURN_LANE_M / 2)
        ops.append(_strip(bem.strip_points(left, right), _rgba(fill[0], alpha * (1.0 - fade))))
    return ops

  def _own_road_fill(self) -> tuple:
    """(rgb, alpha) of the model's road fill: ROAD, a little see-through, without the map; while the map shows and
    the car is matched to a map road, OWN_ROAD, opaque: the road the car is on, a step lighter than the rest of the
    map. Eased in quarter steps with the map's fade, so the cached road rebuilds only a few times."""
    road = self._map_road
    # Only where the software renderer holds the overpasses back to fill them after this road (_map_tiles_cpu);
    # elsewhere an opaque road would hide them.
    vis = round(self._map_vis * 4) / 4 if road is not None and road[0] >= 0 and _software() else 0.0
    if vis <= 0.0:
      return ROAD, 215
    return tuple(int(round(a + (b - a) * vis)) for a, b in zip(ROAD, OWN_ROAD, strict=True)), 215 + (255 - 215) * vis

  def _road_pair(self, scene, fill=(ROAD, 215), map_edges: bool = False) -> list:
    """Bounds of the model road fill. Over a matched map road, the fill is limited to the ego lane highlight."""
    if map_edges or not self.road_fill:
      pair = self._steady_lane_pair(scene) if fill != (ROAD, 215) else []
      self._turn_out = self._path_leaves(scene, pair)
      return self._lane_until_turn(scene, pair, self._turn_out)
    if len(scene.edges) == 2:
      return list(zip(scene.edges, self._ystds(scene.edge_ystds, 2), strict=True))
    lanes = self._ystds(scene.lane_ystds, 4)
    return [(scene.lanes[0], lanes[0]), (scene.lanes[3], lanes[3])] if len(scene.lanes) == 4 else []

  @staticmethod
  def _lane_pair(scene) -> list:
    """The map-colored road under the car where the fill is otherwise off: the ego lane only, SLAB_MARGIN past its
    two lines and never past the road edges. Always the ego lane, however sure the model is of its lines or the
    outer ones, so the highlight never jumps out to a neighboring lane or the edges and back. Without the model's
    lane lines at all, nothing."""
    lanes = scene.lanes
    if len(lanes) != 4:
      return []
    ystds = BirdsEyeRenderer._ystds(scene.lane_ystds, 4)
    a, b = lanes[1] - SLAB_MARGIN, lanes[2] + SLAB_MARGIN
    if len(scene.edges) == 2:
      a, b = np.fmax(a, scene.edges[0]), np.fmin(b, scene.edges[1])
    return [(a, ystds[1]), (b, ystds[2])]

  def _steady_lane_pair(self, scene) -> list:
    """_lane_pair held steady from one model frame to the next: its sides ease toward each new frame's (SLAB_EASE),
    so the highlighted lane glides with the model's lines instead of shaking with them."""
    pair = self._lane_pair(scene)
    if len(pair) != 2:
      self._slab_sides = None
      return pair
    sides = [side for side, _ in pair]
    held = self._slab_sides
    if held is not None and all(h.shape == s.shape for h, s in zip(held, sides, strict=True)):
      sides = [np.where(np.isfinite(h) & np.isfinite(s), h + (s - h) * SLAB_EASE, s) for h, s in zip(held, sides, strict=True)]
    self._slab_sides = sides
    return [(sides[0], pair[0][1]), (sides[1], pair[1][1])]

  @staticmethod
  def _path_leaves(scene, pair) -> float:
    """How far ahead the car's path turns out of the highlighted lane; inf when it stays in it or changes lanes."""
    points = scene.path_points
    if len(pair) != 2 or points is None:
      return math.inf
    grid, a, b = scene.grid, pair[0][0], pair[1][0]
    ok = np.isfinite(a) & np.isfinite(b)
    if np.count_nonzero(ok) < 2:
      return math.inf
    x, y = points.T
    outside = (y < np.interp(x, grid[ok], a[ok])) | (y > np.interp(x, grid[ok], b[ok]))
    d = np.diff(points, axis=0)
    turning = np.flatnonzero(outside[1:] & (np.abs(d[:, 1]) > SLAB_TURN_SLOPE * d[:, 0]) & (np.abs(d).max(axis=1) > 0.05))
    return max(float(x[turning[0] + 1]), EGO_FRONT) if turning.size else math.inf

  @staticmethod
  def _lane_until_turn(scene, pair, leaves: float | None = None) -> list:
    """The highlighted lane, ended where the car's path turns out of it and where its lines are too far apart to be a
    lane. In a junction the model's lines run straight on or fan out, and the highlight stood across the turn."""
    if len(pair) != 2:
      return pair
    (a, a_std), (b, b_std) = pair
    grid, gone = scene.grid, b - a > SLAB_MAX_WIDTH
    leaves = BirdsEyeRenderer._path_leaves(scene, pair) if leaves is None else leaves
    if math.isfinite(leaves):
      gone |= grid >= leaves
    if not gone.any():
      return pair
    # Kept: the unbroken stretch the car stands on.
    out, ahead = np.flatnonzero(gone), int(np.searchsorted(grid, 0.0))
    first = int(np.searchsorted(out, ahead))
    a = a.copy()
    a[:out[first - 1] + 1 if first else 0] = np.nan
    a[out[first] if first < out.size else a.size:] = np.nan
    return [(a, a_std), (b, b_std)]

  @staticmethod
  def _ystds(ystds, n) -> list:
    return [ystds[i] if i < len(ystds) else None for i in range(n)]

  @staticmethod
  def _lateral_rgb(scene, i: int):
    """Ego lane line i's color for the lateral state: blue on the side lane centering pulls toward (laneLines[1]
    for -1, laneLines[2] for +1, as in the camera view), green while lateral control is active, None (the normal
    lane color) otherwise or for the outer lines."""
    if not scene.lat_active or i not in (1, 2):
      return None
    direction = scene.lane_centering_direction
    if (i == 1 and direction < 0) or (i == 2 and direction > 0):
      return LANE_CENTERING_LANE
    return LAT_ACTIVE_LANE

  def _line_styles(self, scene, map_edges: bool = False) -> list[tuple]:
    """(offsets, width m, min width px, rgb, alpha, yStd) of each road edge then lane line worth drawing.

    A lane line's alpha follows its probability and, through bem.std_alpha, its laneLineStds entry."""
    from openpilot.starpilot.ui.road_colors import lane_color
    lines = []
    edge_ystds, lane_ystds = self._ystds(scene.edge_ystds, len(scene.edges)), self._ystds(scene.lane_ystds, len(scene.lanes))
    # The matched map surface supplies the road outline. Draw only the lane markings over it.
    if not map_edges:
      for i, edge in enumerate(scene.edges):
        std = scene.edge_stds[i] if i < len(scene.edge_stds) else 1.0
        alpha = float(np.clip(1.0 - std, 0.0, 1.0))
        if alpha >= 0.05:
          lines.append((edge, EDGE_WIDTH, EDGE_MIN_PX, (150, 158, 176), 230 * alpha * self.opacity, edge_ystds[i]))
    for i, lane in enumerate(scene.lanes):
      prob = float(scene.lane_probs[i]) if i < len(scene.lane_probs) else 0.0
      certainty = bem.std_alpha(float(scene.lane_stds[i])) if i < len(scene.lane_stds) else 1.0
      alpha = float(np.clip(prob, 0.0, 0.7)) / 0.7
      if alpha < 0.05:
        continue
      lateral = self._lateral_rgb(scene, i)
      if lateral is not None:  # the ego lane's own left and right lines
        lines.append((lane, LANE_WIDTH * 1.6, EGO_LANE_MIN_PX, lateral, 245 * alpha * certainty * self.opacity, lane_ystds[i]))
        continue
      default = _color((236, 240, 248), 235 * alpha)
      color = lane_color(self.road_style, False, default, prob)
      lines.append((lane, LANE_WIDTH, LANE_MIN_PX, (color.r, color.g, color.b),
                    (color.a if color is default else min(255, color.a / 0.7)) * certainty * self.opacity, lane_ystds[i]))
    extra = self._map_lane_lines(scene, self._map_lane_count, self._map_lane_shown)
    self._map_lane_shown = (sum(outer < 2 for _, outer in extra), sum(outer >= 2 for _, outer in extra))
    for offsets, outer in extra:
      lines.append((offsets, LANE_WIDTH, LANE_MIN_PX, (236, 240, 248), 235 * MAP_LANE_ALPHA * self.opacity, lane_ystds[outer]))
    return lines

  def _map_lanes(self) -> int:
    """mapd's lane count in the car's direction while the map is shown, else 0."""
    underlay = self.map_underlay
    lanes = getattr(underlay, 'lanes', None) if underlay is not None else None
    try:
      return max(0, int(lanes())) if lanes is not None else 0
    except Exception:
      return 0

  @staticmethod
  def _map_lane_lines(scene, lanes: int, shown=(0, 0)) -> list[tuple[np.ndarray, int]]:
    """[(offsets, index of the model line it continues)] for the lanes mapd counts beyond those the model shows: lane
    lines one ego-lane width further out, on the side(s) with room before the model's road edge, cut at that edge.
    A lane already shown on a side (shown: left, right counts last frame) needs less room to stay (MAP_LANE_KEEP_ROOM)
    than a new one does to appear (MAP_LANE_ROOM), so lanes don't blink on and off as the model's edges move."""
    if lanes < 2 or len(scene.lanes) != 4 or len(scene.edges) != 2 or len(scene.lane_probs) < 4:
      return []
    probs = scene.lane_probs
    if probs[1] < 0.5 or probs[2] < 0.5:
      return []
    width = scene.lanes[2] - scene.lanes[1]
    at = int(np.argmin(np.abs(scene.grid - MAP_LANE_AT)))
    w0 = float(width[at])
    if not math.isfinite(w0) or not 2.5 < abs(w0) < 5.0:
      return []
    sign = 1.0 if w0 > 0 else -1.0
    left = 0 if probs[0] >= MAP_LANE_PROB else 1
    right = 3 if probs[3] >= MAP_LANE_PROB else 2
    extra = lanes - (right - left)
    if extra <= 0:
      return []
    room = [sign * float(scene.lanes[left][at] - scene.edges[0][at]) / abs(w0),
            sign * float(scene.edges[1][at] - scene.lanes[right][at]) / abs(w0)]
    if not all(map(math.isfinite, room)):
      return []
    count = [0, 0]
    for _ in range(extra):  # each extra lane to the side with the most room left
      side = 0 if room[0] - count[0] > room[1] - count[1] else 1
      if room[side] - count[side] < (MAP_LANE_KEEP_ROOM if count[side] < shown[side] else MAP_LANE_ROOM):
        break
      count[side] += 1
    out = []
    for side, outer, edge, step in ((0, left, scene.edges[0], -1.0), (1, right, scene.edges[1], 1.0)):
      for k in range(1, count[side] + 1):
        line = scene.lanes[outer] + step * k * width
        inside = sign * step * (edge - line) > 0.5
        out.append((np.where(inside, line, np.nan), outer))
    return out

  def _build_road(self, scene, reference: Reference, reach=MAX_DRAW_DISTANCE, fill=(ROAD, 215), map_edges: bool = False,
                  fade: float = 1.0) -> RoadDraw:
    """The road fill, edges and lane lines as ground-plane strips in meters, each ending at its own distance
    (with SOFT_ENDS off, a hard cut there: one strip per unbroken line).

    Each line stops at min(reach, where its own yStd passes bem.LINE_STD_LIMIT, its data end) and fades out over its
    last bem.end_fade_length meters as a few constant-alpha strips (LINE_ALPHA_STEP), unless that soft end starts
    beyond the reference zoom's top edge, where it could not be seen."""
    grid = scene.grid
    start, top = self.config.x_min, reference.view.x_max if SOFT_ENDS or ROAD_SOFT_ENDS else -math.inf
    road_ops: list = []
    pair = self._road_pair(scene, fill, map_edges)
    if pair:
      pair = self._uncrossed(grid, pair)
    fills = [(pair, *fill)] if pair else []
    self._lane_seen = None
    if fills and fill != (ROAD, 215) and (map_edges or not self.road_fill):
      (a, a_std), (b, b_std) = pair
      seen = grid[np.isfinite(a) & np.isfinite(b)]
      end = min(reach, float(seen[-1]) if seen.size else 0.0, bem.std_end(grid, a_std), bem.std_end(grid, b_std))
      self._lane_seen = grid, a, b, end
      fills = [(pair, fill[0], fill[1] * fade)]
    if _native_strips is not None:
      return self._native_road(scene, reference, reach, fills, self._line_styles(scene, map_edges), start, top)
    for ((a, a_std), (b, b_std)), rgb, alpha in fills:
      end = min(reach, bem.std_end(grid, a_std), bem.std_end(grid, b_std))
      rows = bem.line_rows(grid, np.where(np.isfinite(b), a, np.nan), end, start, TAIL_STEP, top)
      if rows is not None:
        xs, ya, ok, end, fade = rows
        ok_b = np.isfinite(b)
        yb = np.interp(xs, grid[ok_b], b[ok_b]) if np.count_nonzero(ok_b) >= 2 else np.full(xs.shape, np.nan)
        road_ops += self._faded_strips(np.stack((xs, ya), axis=1), np.stack((xs, yb), axis=1), ok & np.isfinite(yb),
                                       bem.alpha_groups(bem.taper(xs, end, fade), LINE_ALPHA_STEP), rgb, alpha * self.opacity,
                                       np.isin(xs, grid) if THIN_SOFT_ENDS else None)
    # Lines with the same rows (the usual case: one model frame, one end) share one ribbon pass.
    styles = self._line_styles(scene, map_edges)
    rows = [bem.line_rows(grid, line[0], min(reach, bem.std_end(grid, line[5])), start, TAIL_STEP, top) for line in styles]
    batches: dict = {}
    for i, r in enumerate(rows):
      if r is not None:
        batches.setdefault((r[0].size, float(r[0][0]), r[3], r[4]), []).append(i)
    sides: dict = {}
    for members in batches.values():
      xs, _, _, end, fade = rows[members[0]]
      lateral = np.stack([rows[i][1] for i in members])
      ok = np.stack([rows[i][2] for i in members])
      centre = np.stack((np.broadcast_to(xs, lateral.shape), lateral), axis=-1)
      width_m, min_px = np.array([(styles[i][1], styles[i][2]) for i in members]).T
      half = np.maximum(width_m[:, None], min_px[:, None] * bem.meters_per_pixel(xs, reference.view)[None, :]) / 2
      left, right = bem.ribbon_sides(centre, half, ok)
      groups = bem.alpha_groups(bem.taper(xs, end, fade), LINE_ALPHA_STEP)
      joints = np.isin(xs, grid) if THIN_SOFT_ENDS else None
      for k, i in enumerate(members):
        sides[i] = (left[k], right[k], ok[k], groups, joints)
    line_ops: list = []
    for i, line in enumerate(styles):
      if i in sides:
        left, right, ok, groups, joints = sides[i]
        line_ops += self._faded_strips(left, right, ok, groups, line[3], line[4], joints)
    return RoadDraw(road_ops, line_ops)

  @staticmethod
  def _uncrossed(grid, pair) -> list:
    """A fill's two sides up to where they cross. After edge clipping and smoothing, the sides can swap on a turn. Keep
    only the fill between the nearest crossings on either side of the car. Both renderers fade at the last finite
    pair, so leave the original lane lines and smoothing history untouched."""
    (a, a_std), (b, b_std) = pair
    crossed = np.flatnonzero(a >= b)
    if not crossed.size:
      return pair
    ahead = np.searchsorted(grid[crossed], 0.0)
    a = a.copy()
    if ahead:
      a[:crossed[ahead - 1] + 1] = np.nan
    if ahead < crossed.size:
      a[crossed[ahead]:] = np.nan
    return [(a, a_std), (b, b_std)]

  def _native_road(self, scene, reference: Reference, reach: float, fills, styles, start: float, top: float) -> RoadDraw:
    """_build_road's ops from one native pass (_ribbon.ribbon_strips): the same rows, sides, soft-end groups and
    strips, all in one shared point buffer."""
    grid = scene.grid
    ribbons, colors = [], []
    for ((a, a_std), (b, b_std)), rgb, alpha in fills:
      ribbons.append((a, b, min(reach, bem.std_end(grid, a_std), bem.std_end(grid, b_std)), 0.0, 0.0, alpha * self.opacity))
      colors.append(rgb)
    for offsets, width, min_px, rgb, alpha, ystd in styles:
      ribbons.append((offsets, None, min(reach, bem.std_end(grid, ystd)), width, min_px, alpha))
      colors.append(rgb)
    depth = reference.view.matrix[3]
    points, item, first, count, alpha = _native_strips(grid, ribbons, start, TAIL_STEP, top, depth[0], depth[3],
                                                       reference.view.focal, LINE_ALPHA_STEP, THIN_SOFT_ENDS)
    base, strip = points.ctypes.data, _raw.DrawTriangleStrip
    road_ops: list = []
    line_ops: list = []
    for i, f, n, a in zip(item.tolist(), first.tolist(), count.tolist(), alpha.tolist(), strict=True):
      (road_ops if i < len(fills) else line_ops).append((strip, base + 8 * f, n, _ccolor((*colors[i], a))))
    for ops in (road_ops, line_ops):
      if ops:
        ops.append((_keep, points))
    return RoadDraw(road_ops, line_ops)

  @staticmethod
  def _faded_strips(left, right, valid, groups, rgb, alpha, joints=None) -> list:
    """Strip ops for one ribbon: rows in the constant-alpha groups of its soft end (bem.alpha_groups), each split
    at gaps.

    joints marks the rows on the model's grid. The soft end's rows between them (every TAIL_STEP, far away about a
    pixel apart) lie on the straight chord between two grid rows, so inside one strip they add triangles but no
    shape: only the rows where a strip starts or ends are kept there."""
    runs, colors = [], []
    for s, e, f in groups:
      if f * alpha < 1.0:
        continue
      for lo, hi in ([(s, e)] if valid[s:e].all() else [(s + lo, s + hi) for lo, hi in bem.valid_runs(valid[s:e])]):
        if hi - lo >= 2:
          runs.append((lo, hi))
          colors.append((*rgb, f * alpha))
    if joints is not None and runs:
      keep = np.array(joints, dtype=bool)
      for lo, hi in runs:
        keep[lo] = keep[hi - 1] = True
      if not keep.all():
        at = np.cumsum(keep) - 1
        runs = [(int(at[lo]), int(at[hi - 1]) + 1) for lo, hi in runs]
        left, right = left[keep], right[keep]
    return _strips(bem.strip_points(left, right), runs, colors)

  # ---- path -------------------------------------------------------------------------------------

  def _path_end(self, scene, reach: float) -> float:
    """min(camera rule, reach, a lead's rear bumper - 1 m for each lead within LEAD_LATERAL_GATE of the path)."""
    end = min(camera_path_end(scene.lead_one_d, scene.draw_distance), reach)
    if scene.stop_d is not None:
      end = min(end, scene.stop_d)
    profile = self._path_profile(scene) if scene.leads else None
    for lead in scene.leads:
      x = lead.d_rel + EGO_FRONT
      lateral = lead.y if profile is None or x < profile[0][0] or x > profile[0][-1] else float(np.interp(x, profile[0], profile[1]))
      if abs(lead.y - lateral) < LEAD_LATERAL_GATE:
        end = min(end, x - LEAD_PATH_GAP)
    return end

  def _path_draw(self, scene, reference: Reference) -> PathDraw:
    from openpilot.starpilot.ui.road_colors import path_mode
    if scene.path is None:
      return NO_PATH
    end = round(self._path_end(scene, scene.draw_distance) * 4) / 4  # 0.25 m steps: a lead's jitter replays the cache
    style = self.road_style
    mode = path_mode(style)
    build = lambda: self._build_path(scene, reference, end)  # noqa: E731
    if scene.engaged and mode == 'rainbow':  # animated: rebuilt every frame
      return build()
    arrays = (scene.grid, scene.path, self._accel(scene), scene.path_curvature, scene.path_points)
    key = (reference.key, self.opacity, tuple(map(id, arrays)), end, self._throttle_blend, scene.engaged, scene.experimental,
           mode, style.get('path'))
    return self._cached('path', key, build, keep=arrays)

  def _per_vertex_path(self, scene) -> bool:
    """True in the path color modes that need a color per row: rainbow, color gradient, experimental accel tint."""
    from openpilot.starpilot.ui.road_colors import path_mode
    if not scene.engaged:
      return False
    mode = path_mode(self.road_style)
    if mode in ('rainbow', 'color'):
      return True
    accel = self._accel(scene)
    if accel is None or not np.isfinite(accel).any():
      return False
    return bool(scene.experimental or np.nanmax(np.abs(accel)) >= PLAN_TINT_MIN)

  @staticmethod
  def _accel(scene):
    """Experimental mode tints by the model's acceleration, as the camera path does; otherwise by the planner's."""
    return scene.path_accel if scene.experimental else scene.plan_accel

  def _path_rgb_alpha(self, scene) -> tuple[tuple, float]:
    """(rgb, alpha) of a single-colour path."""
    a = self.opacity
    if not scene.engaged:
      return (205, 210, 222), 150 * a
    blend = self._throttle_blend
    rgb = tuple(n + (th - n) * blend for n, th in zip(NO_THROTTLE[0], THROTTLE[0], strict=True))
    return rgb, 178 * a

  def _build_path(self, scene, reference: Reference, end: float) -> PathDraw:
    """The path from just ahead of the ego to `end` as a ground-plane ribbon in meters, ending softly over its last
    bem.end_fade_length meters.

    Single-colour modes step that fade through constant-alpha strips (rows every TAIL_STEP in the fade, so each
    strip is within PATH_ALPHA_STEP / 2 of the smooth alpha); per-row color modes keep per-vertex quads."""
    grid, ys_all = scene.grid, scene.path
    x0 = EGO_FRONT - 0.5
    heading = None
    if scene.path_points is not None and bem.turns_off(scene.path_points):
      # A sharp turn: rows along the path itself, xs being the distance driven. Only a lead or a stop cuts it short.
      along = bem.path_along(scene.path_points, x0, end if end < scene.draw_distance - 0.25 else math.inf)
      if along is None:
        return NO_PATH
      xs, centre = along
      fade = 0.0
      ok = np.ones(xs.size, dtype=bool)
      left, right = bem.ribbon_sides(centre, self._half_width(PATH_WIDTH, PATH_MIN_PX, centre[:, 0], reference), ok)
      heading = math.atan2(centre[-1, 1] - centre[-2, 1], centre[-1, 0] - centre[-2, 0])
    elif _native_path is not None and not SOFT_ENDS:  # the same rows and sides in one native pass
      view = reference.view
      rows = _native_path(grid, ys_all, x0, end, PATH_WIDTH, PATH_MIN_PX, view.matrix[3][0], view.matrix[3][3], view.focal,
                          bem.NEAR_DEPTH)
      if rows is None:
        return NO_PATH
      xs, ys, left, right = rows
      fade = 0.0
      ok = np.ones(xs.size, dtype=bool)
    else:
      runs = bem.valid_runs(np.isfinite(ys_all) & (grid >= x0) & (grid <= end))
      if not runs or runs[0][1] - runs[0][0] < 1:
        return NO_PATH
      lo, hi = runs[0]
      gx, gy = grid[lo:hi], ys_all[lo:hi]
      if hi < grid.size and math.isfinite(ys_all[hi]) and end > gx[-1] + 0.05:  # end between grid rows: cut exactly
        gx = np.append(gx, end)
        gy = np.append(gy, np.interp(end, grid[hi - 1:hi + 1], ys_all[hi - 1:hi + 1]))
      if gx.size < 2:
        return NO_PATH
      fade = bem.end_fade_length(gx[0], gx[-1]) if SOFT_ENDS else 0.0
      body = gx[gx < gx[-1] - fade - 1e-6]
      xs = np.concatenate((body, np.arange(gx[-1] - fade, gx[-1] - 1e-6, TAIL_STEP), [gx[-1]]))
      ys = np.interp(xs, gx, gy)
      ok = np.ones(xs.size, dtype=bool)
      left, right = bem.ribbon_sides(np.stack((xs, ys), axis=1), self._half_width(PATH_WIDTH, PATH_MIN_PX, xs, reference), ok)
    taper = bem.taper(xs, xs[-1], fade)
    strips: list = []
    quads: Layer = EMPTY
    if self._per_vertex_path(scene):
      accel = self._accel(scene)
      accel_rows = np.interp(xs, grid, np.nan_to_num(accel)) if accel is not None else np.empty(0)
      rows = self._path_rows(scene, (xs - xs[0]) / max(1e-3, xs[-1] - xs[0]), accel_rows)
      rows[:, 3] *= taper
      quads = _ribbon_quads(left, right, rows, ok)
      factor = rows[:, 3] / 255
    else:
      rgb, alpha = self._path_rgb_alpha(scene)
      factor = taper * alpha / 255
      groups = [(s, e, a) for s, e, a in bem.alpha_groups(factor, PATH_ALPHA_STEP) if a * 255 >= 1.0]
      strips = _strips(bem.strip_points(left, right), [(s, e) for s, e, _ in groups], [(*rgb, 255 * a) for _, _, a in groups])
    edge = self._curve_edge(scene, xs, left, right, factor)
    if heading is not None:
      return PathDraw(strips, quads, edge, (float(centre[-1, 0]), float(centre[-1, 1]), heading))
    heading = math.atan2(ys[-1] - ys[-2], xs[-1] - xs[-2])
    return PathDraw(strips, quads, edge, (float(xs[-1]), float(ys[-1]), heading))

  @staticmethod
  def _curve_edge(scene, xs, left, right, factor) -> list:
    """Taper both rails into the distance and emphasize the outside edge on tight bends."""
    width = (0.095 * np.clip(1.0 - (xs - xs[0]) / max(1.0, xs[-1] - xs[0]), 0.0, 1.0))[:, None]
    inset = (right - left) * width
    tint = (233, 218, 255, 175 * float(factor[0]))
    ops = [_strip(bem.strip_points(left, left + inset), tint), _strip(bem.strip_points(right - inset, right), tint)]
    curvature = scene.path_curvature
    if curvature is None or not (np.abs(np.nan_to_num(curvature)) >= bem.CURVE_MARK).any():
      return ops
    ok = np.isfinite(curvature)
    kappa = np.interp(xs, scene.grid[ok], scene.path_curvature[ok], left=0.0, right=0.0)
    for sign in (1, -1):
      mark = sign * kappa >= bem.CURVE_MARK
      outer, other = (left, right) if sign > 0 else (right, left)
      inner = outer + (other - outer) * 0.22
      for lo, hi in bem.valid_runs(mark):
        lo, hi = max(0, lo - 1), min(xs.size, hi + 1)  # a single marked row still gets a segment
        a = float(np.mean(factor[lo:hi]))
        if hi - lo >= 2 and a * 255 >= 4:
          ops.append(_strip(bem.strip_points(outer[lo:hi], inner[lo:hi]), (255, 255, 255, 120 * a)))
    return ops

  def _path_rows(self, scene, t: np.ndarray, accel: np.ndarray) -> np.ndarray:
    """Per-row path color along the fraction t of its length, chosen the way ModelRenderer picks the camera path's."""
    from openpilot.starpilot.ui.road_colors import path_mode, solid_gradient
    a = self.opacity
    if not scene.engaged:
      return self._rows((205, 210, 222), 150 * a, t.size)
    style = self.road_style
    mode = path_mode(style)
    if mode == 'rainbow':
      if self._rainbow is None:
        from openpilot.starpilot.ui.rainbow_path import RainbowPath
        self._rainbow = RainbowPath()
      # Scrolls with the car's speed, as the camera path's does.
      self._rainbow.update(time.monotonic_ns(), scene.v_ego if self._car_fresh else None, source_alive=self._car_fresh)
      # The shader gradient runs down the screen: its first stop is the far end, so the path reads it backwards.
      return self._sample(self._rainbow.gradient(), 1.0 - t, 1.8 * a)
    if mode == 'color':
      from openpilot.starpilot.ui.onroad_customization import ROAD_COLORS
      return self._sample(solid_gradient(style.get('path', ROAD_COLORS['path'])), t, a)
    if scene.experimental and accel.size == t.size and np.isfinite(accel).any():
      acc = np.nan_to_num(accel)
      hue = np.clip(60 + acc * 35, 0, 120) / 360
      sat = np.minimum(np.abs(acc * 1.5), 1)
      light = np.interp(sat, [0, 1], [0.95, 0.62])
      return self._rows(bem.hls_to_rgb(hue, light, sat) * 255, 215 * a, t.size)
    rgb, alpha = self._path_rgb_alpha(scene)
    rows = self._rows(rgb, alpha, t.size)
    if accel.size == t.size:
      acc = np.nan_to_num(accel)[:, None]
      warm = np.clip(-acc / PLAN_TINT_FULL, 0, 1)
      brake = np.where(acc < -PLAN_TINT_FULL / 2, 1.0, 0.0)
      target = PLAN_SLOW + (np.array(STOP_RED) - PLAN_SLOW) * brake * np.clip(-acc / PLAN_TINT_FULL - 0.5, 0, 1)
      rows[:, :3] = rows[:, :3] + (target - rows[:, :3]) * warm
    return rows

  def _path_profile(self, scene):
    """(distances, offsets, slopes) of the path's finite points, or None: what lateral_at/heading_at derive per call."""
    def build():
      ok = np.isfinite(scene.path)
      if np.count_nonzero(ok) < 2:
        return None
      gx, gy = scene.grid[ok], scene.path[ok]
      return gx, gy, bem.gradient(gy, gx)
    return self._cached('path_profile', (id(scene.path), id(scene.grid)), build, keep=(scene.path, scene.grid))

  def _heading_at(self, scene, x: float) -> float:
    """bem.heading_at on the cached path profile."""
    profile = self._path_profile(scene) if scene.path is not None else None
    return 0.0 if profile is None else math.atan(float(np.interp(x, profile[0], profile[2])))

  def _lateral_at(self, scene, x: float, *, hold_ends: bool = False) -> float:
    """The driving path's lateral offset at x; past its ends 0, or with hold_ends its nearest end."""
    profile = self._path_profile(scene) if scene.path is not None else None
    if profile is None or not hold_ends and (x < profile[0][0] or x > profile[0][-1]):
      return 0.0
    return float(np.interp(x, profile[0], profile[1]))

  def _road_profiles(self, scene) -> list[list]:
    """Slope profiles of the ego lane's two lines (if confident), then of the road edges; cached per model frame."""
    def build():
      lanes = [scene.lanes[i] for i in (1, 2) if i < len(scene.lanes) and i < len(scene.lane_probs) and
               scene.lane_probs[i] >= LANE_HEADING_PROB]
      return [[p for p in (bem.slope_profile(scene.grid, ys) for ys in group) if p is not None] for group in (lanes, scene.edges)]
    arrays = (scene.grid, scene.lane_probs, *scene.lanes, *scene.edges)
    return self._cached('road_profiles', tuple(map(id, arrays)), build, keep=arrays)

  def _road_heading(self, scene, x: float) -> float:
    """Road direction at x: mean slope of the ego lane lines, else of the road edges, else the planned path.

    The path bends with steering intent; the lane lines are the road, so a lead does not turn with the wheel."""
    for profiles in self._road_profiles(scene):
      heading = bem.mean_heading(profiles, x)
      if heading is not None:
        return heading
    return self._heading_at(scene, x)

  # ---- marks on the path ------------------------------------------------------------------------

  def _font_size(self, rect) -> float:
    """Label size: bem.label_font_size (the stream HUD's readout is a multiple of it)."""
    return bem.label_font_size(rect.height)

  @staticmethod
  def _bar(x: float, y: float, heading: float, along: float, across: float, rgba) -> tuple:
    """A bar across the path on the ground, as one fan op in meters."""
    return _fan(bem.segment_quad(x, y, heading, along, across), rgba)

  @staticmethod
  def _curve_shown(scene) -> bool:
    """The curve mark only matters when it would slow the car: the planner uses it, or it is below the current speed."""
    curve = scene.curve
    if curve is None:
      return False
    if curve.controlling:
      return True
    return scene.v_ego is not None and curve.speed_mps < scene.v_ego - CURVE_SHOW_MARGIN

  def _curve_place(self, scene, x_max: float) -> tuple[float, float, float]:
    """Pinned a fixed distance ahead on the path, not slid along it to where the curve binds."""
    x = float(np.clip(EGO_FRONT + CURVE_PIN, EGO_FRONT + 3.0, x_max - 3.0))
    return x, self._lateral_at(scene, x), self._heading_at(scene, x)

  def _marks(self, scene, reference: Reference, path: PathDraw) -> list:
    """Ground ops. action.shouldStop: a red bar at the path's end. Curve speed: a bar at
    the binding distance (its speed tag is _curve_label). Bars are at least a few pixels deep."""
    a = self.opacity
    ops = []
    if scene.stop_d is not None:
      ops.append(self._stop_line(scene, scene.stop_d, reference, _rgba(STOP_RED if scene.should_stop else STOP_LINE, 235 * a)))
    elif scene.should_stop and path.end is not None:
      x, y, heading = path.end
      ops.append(self._bar(x, y, heading, max(0.6, 4.0 * float(bem.meters_per_pixel(x, reference.view))), PATH_WIDTH * 1.5,
                           _rgba(STOP_RED, 235 * a)))
    ops += self._nav_arrows(scene, reference)
    curve = scene.curve
    if self._curve_shown(scene):
      x, y, heading = self._curve_place(scene, reference.view.x_max)
      rgb = CURVE_CONTROLLING if curve.controlling else CURVE_CEILING if curve.ceiling else CURVE_CANDIDATE
      ops.append(self._bar(x, y, heading, max(0.45, 3.0 * float(bem.meters_per_pixel(x, reference.view))), PATH_WIDTH * 1.9,
                           _rgba(rgb, 225 * a)))
    return ops

  def _nav_arrows(self, scene, reference: Reference) -> list:
    """Paint lane-specific guidance on the approach to the maneuver, in rows that stay put on the road."""
    arrows = []
    far = min(scene.draw_distance, reference.view.x_max)
    for x, lanes, strength in self._lane_guide.rows(scene, far, self._lateral_at):
      heading = self._road_heading(scene, max(x, 2.0))
      for y, (active, directions, active_direction) in lanes:
        names = [active_direction] if active and active_direction else list(directions)
        lane_bend = next((b for b in map(nav_bend, names) if b is not None), 0.0)
        side = NAV_LANE_SIDE * NAV_LANE_LENGTH * math.sin(lane_bend)  # its head stays inside the lane too
        arrows.append((x - NAV_LANE_LENGTH / 2, y - side, heading, lane_bend,
                       _rgba(NAV_ARROW, (215 if active else 60) * strength * self.opacity)))
    return _arrows(arrows, NAV_LANE_LENGTH)

  def _stop_line(self, scene, x: float, reference: Reference, rgba) -> tuple:
    """A painted stop line across the ego lane at x: between the lane lines where the model sees them."""
    centre = self._lateral_at(scene, x)
    left = right = None
    if len(scene.lanes) >= 3 and scene.lane_probs[1] > 0.5 and scene.lane_probs[2] > 0.5:
      left, right = (bem.lateral_at(scene.grid, scene.lanes[i], x, math.nan) for i in (1, 2))
    if left is None or not (math.isfinite(left) and math.isfinite(right)) or not 2.0 < right - left < 6.0:
      left, right = centre - 1.8, centre + 1.8
    depth = max(STOP_LINE_DEPTH, STOP_LINE_PX * float(bem.meters_per_pixel(x, reference.view)))
    return self._bar(x, (left + right) / 2, self._heading_at(scene, x), depth, right - left, rgba)

  def _curve_label(self, scene, rect, view) -> None:
    """The curve mark's speed tag, in pixels beside its bar."""
    curve = scene.curve
    if not self._curve_shown(scene):
      return
    x, y, heading = self._curve_place(scene, view.x_max)
    rgb = CURVE_CONTROLLING if curve.controlling else CURVE_CEILING if curve.ceiling else CURVE_CANDIDATE
    pts = bem.car_to_widget(bem.segment_quad(x, y, heading, 0.5, PATH_WIDTH * 1.9), rect, view=view)
    unit = 'km/h' if self.metric else 'mph'
    text = f"Curve {bem.speed_text(curve.speed_mps, self.metric)} {unit}"
    if round(curve.distance * (1 if self.metric else bem.YARDS_PER_METER)) > 0:
      text += f" in {bem.distance_label(curve.distance, self.metric)}"
    size = self._font_size(rect) * SUBLABEL_SCALE
    w, h = self.text.measure(text, size)
    # Left of the bar: lead labels sit right of their cars, so the two rarely meet.
    tx = float(pts[:, 0].min()) - 8 - LABEL_PAD - w
    if tx - LABEL_PAD < rect.x + 4:
      tx = float(pts[:, 0].max()) + 8 + LABEL_PAD
    ty = float(pts[:, 1].mean()) - h / 2
    self._outlined(text, size, round(tx), round(ty), rgb)

  def _guide_lanes(self) -> None:
    nav, scene = self.navigation, self.scene
    self._lane_guide.update(self.clock(), max(0.0, scene.v_ego or 0.0), nav,
                            None if self._maneuver is None else self._maneuver.distance,
                            nav_bend(getattr(nav, 'modifier', None)), scene, self._lateral_at)
    split = getattr(self.map_underlay, 'split', None)
    self._lane_split.update(self.clock(), max(0.0, scene.v_ego or 0.0), None if split is None else split(), scene)

  def _advance_maneuver(self):
    """Advance sparse navigation distances with odometry and ease in new observations."""
    nav = self.navigation
    raw = getattr(nav, 'distance_m', math.nan)
    if nav is None or not math.isfinite(raw) or raw < 0 or nav.arrived or not getattr(nav, 'distance_known', True):
      self._maneuver = self._maneuver_pin = self._exit_foot = self._exit_y = None
      return
    # The phone can replace the route or reword the same exit at every fix.
    is_exit = bool(nav.exit) or nav.maneuver_type.lower().replace('_', ' ').replace('-', ' ') == 'off ramp'
    key = ((nav.key, 'exit', nav.exit or nav.text, (nav_bend(nav.modifier) or 1.) < 0) if is_exit else
           (nav.key, nav.text, nav.maneuver_type, nav.modifier, id(nav.route)))
    now = self.clock()
    speed = max(0., self.scene.v_ego or 0.)
    old = self._maneuver
    if old is None or key != old.key or not 0 <= now - old.at < 1 or raw - old.observed > max(30., 2 * speed):
      distance = target = raw
      horizon = exit_horizon = 0.
      self._maneuver_pin = self._exit_foot = self._exit_y = None
    else:
      dt = now - old.at
      horizon, exit_horizon = old.horizon, old.exit_horizon
      target = raw if raw != old.observed else max(0., old.target - speed * dt)
      predicted = max(0., old.distance - speed * dt)
      correction = (target - predicted) * -math.expm1(-dt / 0.45)
      if is_exit and exit_horizon:
        # A rounded distance update must not send an approaching sign backwards or teleport it forward.
        correction = max(-max(3., speed) * dt, min(speed * dt, correction))
      distance = max(0., predicted + correction)
    lookahead = max(15., MANEUVER_LOOKAHEAD_S * speed) if speed > 0.5 else 55.
    if not horizon and distance <= lookahead:
      horizon = lookahead
    exit_lookahead = min(EXIT_LOOKAHEAD_M[1], max(EXIT_LOOKAHEAD_M[0], EXIT_LOOKAHEAD_S * speed))
    if not exit_horizon and 0.5 < distance <= exit_lookahead:
      exit_horizon = distance  # enters at the far edge of the view
    self._maneuver = ManeuverProgress(key, now, raw, distance, target, horizon, exit_horizon)

  def _turn_chevrons(self, rect, view):
    """Draw four rounded violet chevrons at the navigation turn."""
    nav = self.navigation
    if self._maneuver is None or nav is None:
      return
    bend = nav_bend(nav.modifier)
    distance = self._maneuver.distance
    if not bend or nav.maneuver_type in NAV_NO_ARROW or nav.exit or nav.maneuver_type == 'off ramp':
      return
    if not self._maneuver.horizon or distance <= 1:
      return
    x, y = self._turn_position if self._turn_position is not None else (distance + EGO_FRONT, 0.)
    if x < 1:
      return
    cx, cy = bem.car_to_widget([[x, y, 2.5]], rect, view=view)[0]
    h = float(np.clip(2.0 * bem.scale_at(x, view), rect.height * 0.012, rect.height * 0.055))
    cy = max(rect.y + h + 2, cy)
    side = math.copysign(1., bend)
    for width, rgb, alpha in ((0.38, (115, 53, 196), 205), (0.21, (184, 114, 255), 250), (0.08, (241, 215, 255), 255)):
      color = _color(rgb, alpha * self.opacity)
      for i in range(4):
        px = cx + (i - 1.5) * h * 0.68
        tip = rl.Vector2(px + side * h * 0.28, cy)
        for end in (-1, 1):
          tail = rl.Vector2(px - side * h * 0.28, cy + end * h * 0.8)
          shoulder = rl.Vector2(px - side * h * 0.12, cy + end * h * 0.54)
          nose = rl.Vector2(tip.x, cy + end * h * 0.16)
          rl.draw_spline_segment_bezier_cubic(tail, shoulder, nose, tip, max(1., h * width), color)

  def _exit_sign(self, scene, rect, view) -> None:
    """A green 'EXIT 42' sign on a post at the road edge where navigation's exit leaves, while it is in view."""
    nav = self.navigation
    if nav is None or getattr(nav, 'arrived', False):
      return
    number = getattr(nav, 'exit', '')
    maneuver = getattr(nav, 'maneuver_type', '').lower().replace('_', ' ').replace('-', ' ')
    if not number and maneuver != 'off ramp':
      return
    if self._maneuver is None:
      return
    distance = self._maneuver.distance
    horizon = self._maneuver.exit_horizon
    if not horizon or distance <= 0.5:
      return
    text = f"EXIT {number}" if number else "EXIT"
    size = self._font_size(rect) * SUBLABEL_SCALE
    w, h = self.text.measure(text, size)
    pad, post = 0.35 * h, 0.9 * h
    # Scale the distance into the road where the whole sign fits on screen.
    tall = post + h + 2 * pad + max(2.0, h / 10) + 6
    # Solve projected_y(x, 0) = top + tall directly instead of probing 14 points per frame.
    m = view.matrix
    top = rect.y + tall
    slope = top * m[3, 0] - m[1, 0]
    far = min(view.x_max, (m[1, 3] - top * m[3, 3]) / slope) if slope > 0 else view.x_max
    x = EGO_FRONT + distance * min(1., max(float(far) - EGO_FRONT, 1.0) / horizon)
    side = -1 if (nav_bend(nav.modifier) or 1.0) < 0 else 1
    edge = scene.edges[0 if side < 0 else 1] if len(scene.edges) == 2 else None
    y = bem.lateral_at(scene.grid, edge, x, math.nan) if edge is not None else math.nan
    y = self._exit_beside(y + side if math.isfinite(y) else None, side, self._lateral_at(scene, x) + side * 7.0)
    depth = max(bem.NEAR_DEPTH, m[3, 0] * x + m[3, 1] * y + m[3, 3])
    fx = float((m[0, 0] * x + m[0, 1] * y + m[0, 3]) / depth)
    fy = float((m[1, 0] * x + m[1, 1] * y + m[1, 3]) / depth)
    half = w / 2 + pad
    fx = max(rect.x + 3 + half, min(rect.x + rect.width - 3 - half, fx))
    # Its way toward us is smoothed in viewport-local pixels; sideways a jump is only limited, as the place beside the
    # road is already steady. Keep the post attached even when the label is clamped.
    now = self._maneuver.at
    if self._exit_foot is not None:
      at, width, height, ox, oy = self._exit_foot
      dt = now - at
      if width == rect.width and height == rect.height and 0 <= dt < .5:
        limit = rect.width * .22 * dt
        fx = rect.x + ox + max(-limit, min(limit, fx - rect.x - ox))
        fy = rect.y + oy + (fy - rect.y - oy) * -math.expm1(-dt / .12)
    self._exit_foot = now, rect.width, rect.height, fx - rect.x, fy - rect.y
    box = rl.Rectangle(fx - half, fy - post - h - 2 * pad, w + 2 * pad, h + 2 * pad)
    box.y = max(box.y, rect.y + 6)
    a = self.opacity
    rl.draw_rectangle(round(fx) - 1, int(box.y + box.height), 3, int(post), _color((200, 204, 212), 230 * a))
    border = max(2.0, h / 10)
    outer = rl.Rectangle(box.x - border, box.y - border, box.width + 2 * border, box.height + 2 * border)
    rl.draw_rectangle_rounded(outer, 0.3, 6, _color((255, 255, 255), 255 * a))
    rl.draw_rectangle_rounded(box, 0.3, 6, _color(EXIT_SIGN, 255 * a))
    self.text.draw(text, size, round(box.x + pad), round(box.y + pad), _color((255, 255, 255), 255 * a))

  def _exit_beside(self, measured: float | None, side: int, default: float) -> float:
    """The exit sign's lateral place (m). The model's far road edge sways by meters and a sign that follows it wiggles, so
    it moves over slowly: away from the road when the edge reaches it, and back even slower."""
    now = self._maneuver.at
    held = self._exit_y
    if held is None or not 0 <= now - held[0] < .5:
      y = default if measured is None else measured
    else:
      dt, y = now - held[0], held[1]
      if measured is not None:
        tau = EXIT_OUT_S if (measured - y) * side > 0 else EXIT_IN_S
        step = (measured - y) * -math.expm1(-dt / tau)
        y += max(-EXIT_SIDE_SPEED * dt, min(EXIT_SIDE_SPEED * dt, step))
    self._exit_y = now, y
    return y

  def _control_places(self, scene, view) -> list:
    """[(class, x)] of the map's stop signs, traffic lights and yield signs on the car's own road ahead, one per
    intersection, nearest first. Placed with the map's alignment, like the buildings."""
    underlay = self.map_underlay
    if underlay is None or self._map_vis <= 0.0 or getattr(underlay, 'buildings', None) is None:
      return []
    try:
      tiles = underlay.buildings()
    except Exception:
      return []
    from openpilot.starpilot.ui.birds_eye_map import to_car
    lateral, turn = self._map_shift
    roads = self._map_segments
    if len(roads):
      d = roads[:, 1] - roads[:, 0]
      angle = np.abs(np.arctan2(d[:, 1], d[:, 0]))
      roads = roads[(np.minimum(angle, math.pi - angle) < MAP_MATCH_ANGLE) & (np.hypot(d[:, 0], d[:, 1]) > 0.1)]
    if not len(roads):
      return []
    live = {id(mesh) for mesh, _ in tiles}
    self._control_masks = {key: value for key, value in self._control_masks.items() if key in live}
    found = []
    far = min(CONTROL_RANGE[1], view.x_max)
    stopped = scene.v_ego is not None and scene.v_ego < CONTROL_STOPPED_SPEED
    near = (CONTROL_STOPPED_NEAR if stopped else CONTROL_RANGE[0]) + EGO_FRONT
    for mesh, pose in tiles:
      controls = getattr(mesh, 'controls', None)
      if pose is None or controls is None or not len(controls):
        continue
      held = self._control_masks.get(id(mesh))
      now = self.clock()
      if held is None or held[0] is not mesh or now - held[1] > CONTROL_RECHECK_S:
        raw = to_car(controls[:, 1:3], *pose)  # the frame the map segments are in
        held = self._control_masks[id(mesh)] = (mesh, now, point_segment_distance(raw, roads) <= CONTROL_ON_ROAD)
      on_road = held[2]
      if not on_road.any():
        continue
      xy = to_car(controls[:, 1:3], *pose, lateral, turn)
      # Only the on-road controls in range reach the per-control path check.
      for index in np.flatnonzero(on_road & (xy[:, 0] > near) & (xy[:, 0] < far)):
        x, y = xy[index]
        if abs(y - self._lateral_at(scene, x, hold_ends=True)) <= CONTROL_PATH_Y:
          found.append((float(x), int(controls[index, 0]), float(y), (id(mesh), int(index))))
    out: list = []
    for x, cls, y, key in sorted(found):
      if not any(c == cls and abs(x - px) < CONTROL_MERGE for c, px, _, _ in out):
        out.append((cls, x, y, key))
    return out[:CONTROL_MAX]

  def _sign_x(self, key, x: float) -> float:
    now = self.clock()
    previous = self._sign_positions.get(key)
    if previous is not None:
      old, at = previous
      dt = now - at
      if 0 <= dt < 0.5 and abs(x - old) < 50:
        x = old if abs(x - old) <= 2 else old + (x - old) * -math.expm1(-dt / 0.22)
    self._sign_positions = {k: v for k, v in self._sign_positions.items() if now - v[1] < 0.5}
    self._sign_positions[key] = (x, now)
    return x

  @staticmethod
  def light_state(scene, x: float) -> str | None:
    """'red' while the model says it should stop (action.shouldStop) or plans its stop at the light, 'green' when it
    would drive on with no lead between it and the light, None (unknown) when far or behind a lead."""
    if not scene.valid or x > LIGHT_STATE_RANGE + EGO_FRONT:
      return None
    if scene.should_stop or (scene.stop_d is not None and abs(x - scene.stop_d) < 1.0):
      return 'red'
    if scene.lead_one_d is not None and scene.lead_one_d < x:
      return None  # stopped or slowing behind a car: that, not the light, is what the model reacts to
    return 'green'

  def _control_span(self, scene, x):
    """Road centre, heading and usable half-width for the feet of a row of posts."""
    path = self._lateral_at(scene, x, hold_ends=True)
    if len(scene.edges) == 2:
      # The model's edges start at the car.
      left, right = (bem.lateral_at(scene.grid, edge, max(x, 1.), math.nan) for edge in scene.edges)
      if 3. < right - left < 24. and left <= path <= right:
        heading = max(-MAP_MATCH_ANGLE, min(MAP_MATCH_ANGLE, self._road_heading(scene, x)))
        return (left + right) / 2, heading, (right - left) * .5 * math.cos(heading) - .35
    if self._map_locked and self._map_matched and self._map_road is not None:
      # The map's road is one lane wide whatever its class, so it says where the posts stand along, not how far apart.
      from openpilot.starpilot.ui.birds_eye_map import road_at
      lateral, turn = self._map_shift
      c, s = math.cos(turn), math.sin(turn)
      # Query the unshifted segments at the path, then intersect the drawn line with x.
      raw_x = c * x + s * (path - lateral)
      hit = road_at(self._map_segments, x=raw_x, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE, index=True)
      if hit is not None:
        y, angle, i = hit
        kind, level = self._map_kinds[i]
        heading = angle + turn
        centre = s * raw_x + c * y + lateral + (x - c * raw_x + s * y) * math.tan(heading)
        if kind >= 0 and level == self._map_road[1] and abs(centre - path) <= CONTROL_SIDE_M:
          return centre, heading, CONTROL_SIDE_M
    return path, max(-MAP_MATCH_ANGLE, min(MAP_MATCH_ANGLE, self._road_heading(scene, x))), CONTROL_SIDE_M

  def _marker_places(self, markers):
    """One transverse row per approach. Keep each camera head's own phase, age and opacity."""
    def side(o, centre):
      # A nearly central detection should not jump from shoulder to shoulder.
      return -1 if o.y < centre - .75 else 1

    markers = sorted(markers, key=lambda o: o.x)[:12]
    # Posts being passed stay in their row so it does not re-centre.
    placed = [(o, o.x, o.y, None) for o in markers if o.cls not in (TRAFFIC_LIGHT, CAMERA_STOP)]
    for cls in (TRAFFIC_LIGHT, CAMERA_STOP):
      pending = [o for o in markers if o.cls == cls]
      while pending:
        # Compare to the first range, so a chain of noisy estimates cannot join two junctions.
        first = pending[0].x
        reach = min(CONTROL_MERGE, max(10., .4 * first)) if cls == TRAFFIC_LIGHT else 7.5
        n = 1
        while n < len(pending) and pending[n].x - first < reach:
          n += 1
        row, pending = pending[:n], pending[n:]
        x = .5 * (row[(n - 1) // 2].x + row[n // 2].x)
        centre, heading, half = self._control_span(self.scene, x)
        if self._posts_stay(row, x, half):
          placed += self._standing_posts(row, cls)
          continue
        c, s = math.cos(heading), math.sin(heading)
        # Stop signs on opposite sides are distinct. Only keep the clearest recent return on each side.
        if cls == CAMERA_STOP:
          sides = {}
          for o in sorted(row, key=lambda o: (o.unseen, -o.alpha, -o.score)):
            sides.setdefault(side(o, centre), o)
          row = list(sides.values())
        row.sort(key=lambda o: o.y / o.x)
        step = 2. * half / (len(row) - 1) if len(row) > 1 else None
        for i, o in enumerate(row):
          offset = -half + i * step if step is not None else half * side(o, centre)
          px = x - s * offset
          placed.append((o, max(.01, px) if x > 0. else px, centre + c * offset, step))
    return sorted(placed, key=lambda p: -p[1])

  def _posts_stay(self, row, x, half) -> bool:
    """Whether a row of posts keeps its place on the ground: in a turn, planned or under way. The path then leaves the
    road the posts stand along, and a row laid across it swung tens of meters to the side."""
    now, yaw = self.clock(), self._yaw_rate(self.scene)
    ys = sorted(o.y for o in row)
    middle = .5 * (ys[(len(ys) - 1) // 2] + ys[len(ys) // 2])
    if ((yaw is not None and abs(yaw) > MARKER_TURN_YAW) or
        abs(self._lateral_at(self.scene, x, hold_ends=True) - middle) > half + MARKER_PATH_OFF):
      self._marker_turns.update(((o.cls, o.track_id), now) for o in row)
      return True
    return any(now - self._marker_turns.get((o.cls, o.track_id), -math.inf) < MARKER_TURN_S for o in row)

  def _standing_posts(self, row, cls) -> list[tuple]:
    """Each post where it was drawn, moved with the ground and the camera's own corrections to it; one first seen in
    the turn, where the camera sees it."""
    if cls == CAMERA_STOP:
      kept = []
      for o in sorted(row, key=lambda o: (o.unseen, -o.alpha, -o.score)):
        if all(math.hypot(o.x - k.x, o.y - k.y) > SIGN_APART for k in kept):
          kept.append(o)
      row = kept
    spots = []
    for o in row:
      last = self._carried_post(o)
      spots.append((o, o.x, o.y) if last is None else (o, o.x + last[2], o.y + last[3]))
    spots.sort(key=lambda p: math.atan2(p[2], p[1]))
    gaps = [max(MARKER_STEP_MIN, math.hypot(b[1] - a[1], b[2] - a[2])) for a, b in zip(spots, spots[1:], strict=False)]
    steps = [min(near) for near in zip([math.inf, *gaps], [*gaps, math.inf], strict=True)]
    return [(o, x, y, step if math.isfinite(step) else None) for (o, x, y), step in zip(spots, steps, strict=True)]

  def _carried_post(self, o):
    """(x, y, off x, off y): where a post was last drawn, and how far that was from where the camera had it, both
    turned and moved with the ground since; None for one not drawn just now."""
    held = self._marker_offsets.get((o.cls, o.track_id))
    dt = -1. if held is None else self.clock() - held[2]
    if not 0. <= dt < .5:
      return None
    x, y, _, ox, oy = held
    x -= (self.scene.v_ego or 0.) * dt
    turn = (self._yaw_rate(self.scene) or 0.) * dt
    c, s = math.cos(turn), math.sin(turn)
    return c * x + s * y, c * y - s * x, c * ox + s * oy, c * oy - s * ox

  def _ease_markers(self, placed):
    """Ease each post toward its spot, carrying the last drawn spot back by the car's own motion."""
    now = self.clock()
    held, eased = self._marker_offsets, {}
    out = []
    for o, x, y, step in placed:
      key = (o.cls, o.track_id)
      last = self._carried_post(o)
      if last is not None and math.hypot(x - last[0], y - last[1]) < 12.:
        k = -math.expm1(-(now - held[key][2]) / MARKER_EASE_S)
        x, y = last[0] + (x - last[0]) * k, last[1] + (y - last[1]) * k
      eased[key] = (x, y, now, x - o.x, y - o.y)
      out.append((o, x, y, step))
    self._marker_offsets = eased
    self._marker_turns = {key: at for key, at in self._marker_turns.items() if key in eased}
    return out

  def _object_markers(self, rect, view) -> None:
    markers = [o for o in self.objects.shown if o.cls != VEHICLE and -6. < o.x <= view.x_max]
    if not markers:
      return
    from openpilot.starpilot.ui.render_target import software_renderer
    software = software_renderer()
    if self._markers is None and self._marker_pixels is None:
      path = str(Path(__file__).with_name('birds_eye_markers.png'))
      if software:
        # Binary alpha with transparent black padding, already premultiplied for the native blitter.
        image = rl.load_image(path)
        try:
          if image.data is None or (image.width, image.height) != (672, 96):
            return
          self._marker_pixels = np.frombuffer(image.data, np.uint8).reshape(96, 672, 4).copy()
        finally:
          rl.unload_image(image)
      else:
        self._markers = rl.load_texture(path)
        if self._markers.id:
          rl.set_texture_filter(self._markers, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    if software:
      rl.cpu.target_raylib()
    elif self._markers is None or not self._markers.id:
      return
    # Atlas columns follow the five non-vehicle classes, then the red and green heads.
    places = self._ease_markers(self._marker_places(markers))
    font = self._font_size(rect)
    points = np.array([(x, y, z) for _, x, y, _ in places for z in (0., 1.75)])
    projected = bem.car_to_widget(points, rect, view=view).reshape(-1, 2, 2)
    origin = rl.Vector2(0., 0.)
    for (o, x, _, step), (foot, head) in zip(places, projected, strict=True):
      fx, fy = map(float, foot)
      if not (rect.x - 20 < fx < rect.x + rect.width + 20 and rect.y < fy < rect.y + rect.height + 40):
        continue
      height = min(2.2 * font, max(.8 * font, fy - float(head[1])))
      tile = o.cls - 1
      if o.cls in (CAMERA_STOP, TRAFFIC_LIGHT):
        # Keep the post in the scene as we pass, but never carry a lit phase behind us.
        height = max(1.9 * font, height * 1.45)
        if step is not None:
          # The atlas head occupies 1/4 of its tile, the octagon 1/2. Leave space between neighbors.
          height = min(height, (3. if o.cls == TRAFFIC_LIGHT else 1.6) * step / float(bem.meters_per_pixel(x, view)))
        if o.cls == TRAFFIC_LIGHT and o.x > 0 and o.unseen < .45 and o.lamp in (1, 2):
          tile = 4 + o.lamp
      elif o.cls == HYDRANT:
        height *= .65
      source = rl.Rectangle(96 * tile, 0, 96, 96)
      dest = rl.Rectangle(fx - height / 2, fy - height, height, height)
      tint = _color((255, 255, 255), 255 * o.alpha * self.opacity)
      if software:
        rl.cpu.blit(self._marker_pixels, 672, 96, 672 * 4, False, source, dest, origin, 0., tint, False)
      else:
        rl.draw_texture_pro(self._markers, source, dest, origin, 0., tint)

  def _traffic_controls(self, scene, rect, view) -> None:
    """Use observed controls while the detector is live. Otherwise keep the existing map overlay."""
    if self.objects.live:
      self._object_markers(rect, view)
      return
    from openpilot.starpilot.navigation.building_tiles import STOP_SIGN, TRAFFIC_SIGNALS
    a = self.opacity * self._map_vis
    font = self._font_size(rect)
    for cls, x, _, key in reversed(self._control_places(scene, view)):
      centre_y, heading, half = self._control_span(scene, x)
      foot = bem.car_to_widget(np.array([[x - half * math.sin(heading), centre_y + half * math.cos(heading), 0.0]]), rect, view=view)[0]
      foot[0] = self._sign_x(('control', key), float(foot[0]))
      px = float(np.clip(CONTROL_SIGN_M / float(bem.meters_per_pixel(x, view)), 1.0 * font, 1.8 * font))
      post = 0.9 * px
      cx, cy = float(foot[0]), float(foot[1]) - post - px / 2
      if not (rect.x + px / 2 < cx < rect.x + rect.width - px / 2) or cy - px / 2 < rect.y:
        continue
      rl.draw_rectangle(int(cx) - 1, int(cy + px / 2), 3, int(post), _color((200, 204, 212), 230 * a))
      centre = rl.Vector2(cx, cy)
      if cls == STOP_SIGN:
        rl.draw_poly(centre, 8, px / 2, 22.5, _color((255, 255, 255), 255 * a))
        rl.draw_poly(centre, 8, px / 2 - max(2.0, px * 0.06), 22.5, _color(STOP_SIGN_RED, 255 * a))  # a rim at least 2 px wide
        size = px * 0.3
        w, h = self.text.measure("STOP", size)
        self.text.draw("STOP", size, round(cx - w / 2), round(cy - h / 2), _color((255, 255, 255), 255 * a))
      elif cls == TRAFFIC_SIGNALS:
        state = self.light_state(scene, x)
        w, h = px * 0.46, px * 1.1
        box = rl.Rectangle(cx - w / 2, cy - h / 2, w, h)
        rl.draw_rectangle_rounded(rl.Rectangle(box.x - 2, box.y - 2, w + 4, h + 4), 0.4, 6, _color((200, 204, 212), 230 * a))
        rl.draw_rectangle_rounded(box, 0.4, 6, _color(LIGHT_HOUSING, 255 * a))
        for i, rgb in enumerate(LIGHT_LAMPS):
          lit = (state == 'red' and i == 0) or (state == 'green' and i == 2)
          shade = np.array(rgb) * (1.0 if lit else 0.38)
          rl.draw_circle_v(rl.Vector2(cx, box.y + h * (0.2 + 0.3 * i)), w * 0.32, _color(tuple(int(v) for v in shade), 255 * a))
      else:  # yield: a red-rimmed triangle, point down
        r = px * 0.6
        top, left, right = (cx - r, cy - r * 0.5), (cx + r, cy - r * 0.5), (cx, cy + r * 0.9)
        rl.draw_triangle(rl.Vector2(*left), rl.Vector2(*top), rl.Vector2(*right), _color(YIELD_RED, 255 * a))
        k, mid = 0.55, (cx, cy - r * 0.03)
        inner = [rl.Vector2(mid[0] + (p[0] - mid[0]) * k, mid[1] + (p[1] - mid[1]) * k) for p in (left, top, right)]
        rl.draw_triangle(*inner, _color((255, 255, 255), 255 * a))

  # ---- cars -------------------------------------------------------------------------------------

  @staticmethod
  def _car_frames(view, poses, mesh: CarMesh):
    """Every car's vertices in pixels (C, V, 2), which faces look toward the camera (C, F) and their flat shade (C, F)."""
    poses = np.asarray(poses, dtype=np.float64).reshape(-1, 3)
    count = poses.shape[0]
    c, s = np.cos(poses[:, 2]), np.sin(poses[:, 2])
    # Compose each pose with the camera before projecting the shared mesh.
    projection = view.matrix[[0, 1, 3]]
    axes = np.empty((count, 3, 3))
    axes[:, 0] = c[:, None] * projection[:, 0] + s[:, None] * projection[:, 1]
    axes[:, 1] = c[:, None] * projection[:, 1] - s[:, None] * projection[:, 0]
    axes[:, 2] = projection[:, 2]
    pixels = mesh.vertices @ axes
    pixels += (poses[:, :2] @ projection[:, :2].T + projection[:, 3])[:, None, :]
    np.maximum(pixels[:, :, 2], bem.NEAR_DEPTH, out=pixels[:, :, 2])
    pixels[:, :, :2] /= pixels[:, :, 2:]
    screen = np.ascontiguousarray(pixels[:, :, :2], dtype=np.float32)
    # Transform the camera and light once per car. Face normals and centres stay in mesh space.
    dx = view.position[0] - poses[:, 0]
    dy = view.position[1] - poses[:, 1]
    camera = np.column_stack((c * dx + s * dy, c * dy - s * dx, np.full(count, view.position[2])))
    lx, ly, lz = LIGHT_DIRECTION
    light = np.column_stack((c * lx + s * ly, c * ly - s * lx, np.full(count, lz)))
    visible = camera @ mesh.normals.T > mesh.face_offsets
    shade = AMBIENT + DIFFUSE * np.clip(light @ mesh.normals.T, 0.0, None)
    return screen, visible, shade

  @staticmethod
  def _cars(view, poses, mesh: CarMesh, palettes) -> tuple[list[list], np.ndarray]:
    """Car bodies: poses (C, 3) of (x, y, heading) on the road, one mesh for all, palettes[c] = the (rgb, alpha) of
    its BODY, GLASS and LIGHT faces. Returns one op list per car and every car's vertices in pixels (C, V, 2).

    The vertices go through the camera on the CPU, and each face that looks toward the camera is drawn as one fan,
    flat-shaded by its normal. The mesh's face order is a painter's order for a camera above, so no depth buffer is
    needed."""
    if _native_cars is not None and _software():
      return BirdsEyeRenderer._native_car_ops(view, poses, mesh, palettes)
    screen, visible, shade = BirdsEyeRenderer._car_frames(view, poses, mesh)
    if not len(screen):
      return [], screen

    # Shade visible faces across the whole traffic scene at once. nonzero preserves car and painter order.
    parts = np.asarray(mesh.parts)
    alpha = np.asarray([[a for _, a in palette] for palette in palettes], dtype=np.float64)
    car, face = np.nonzero(visible & (alpha[:, parts] > 0))
    part = parts[face]
    rgb = np.asarray([[color for color, _ in palette] for palette in palettes], dtype=np.float64)
    k = np.where(part == LIGHT, 1.0, np.round(shade[car, face] * 64) / 64)
    rgba = np.empty((len(face), 4))
    rgba[:, :3] = np.minimum(255.0, rgb[car, part] * k[:, None])
    rgba[:, 3] = alpha[car, part]

    cars: list[list] = [[] for _ in screen]
    starts = mesh.starts
    if _software():
      # Each car's drawn faces as one fan-triangulated list in painter order: one fill call per car, no per-face Python.
      triangles, owner = _mesh_triangles(tuple(starts))
      colors = np.zeros(visible.shape, dtype=np.uint32)
      colors[car, face] = _abgr(rgba)
      drawn = np.zeros(visible.shape, dtype=bool)
      drawn[car, face] = True
      for c in np.flatnonzero(drawn.any(axis=1)).tolist():
        chosen = np.flatnonzero(drawn[c, owner])
        points = np.ascontiguousarray(screen[c][triangles[chosen]].reshape(-1, 2))
        cars[c].append((_cpu_triangles, points, np.repeat(colors[c, owner[chosen]], 3)))
    else:
      base, vector2, per_car = screen.ctypes.data, 2 * screen.itemsize, mesh.index.size
      counts = np.diff(starts).tolist()
      for c, f, color in zip(car.tolist(), face.tolist(), rgba.tolist(), strict=True):
        offset = base + (c * per_car + starts[f]) * vector2
        cars[c].append((_raw.DrawTriangleFan, offset, counts[f], _ccolor(color)))
    for ops in cars:
      ops.append((_keep, screen))
    return cars, screen

  @staticmethod
  def _native_car_ops(view, poses, mesh: CarMesh, palettes) -> tuple[list[list], np.ndarray]:
    """_cars' software branch from one native pass (_ribbon.cars): the same projection, culling, shading and fans."""
    poses = np.ascontiguousarray(np.asarray(poses, dtype=np.float64).reshape(-1, 3))
    rgb = np.ascontiguousarray([[color for color, _ in palette] for palette in palettes], dtype=np.float64).reshape(-1, 3, 3)
    alpha = np.ascontiguousarray([[a for _, a in palette] for palette in palettes], dtype=np.float64).reshape(-1, 3)
    screen, fans = _native_cars(np.ascontiguousarray(view.matrix, dtype=np.float64),
                                np.ascontiguousarray(view.position, dtype=np.float64), poses, *_mesh_arrays(mesh), rgb, alpha,
                                LIGHT_DIRECTION, AMBIENT, DIFFUSE, bem.NEAR_DEPTH, LIGHT)
    cars = [[(_cpu_triangles, *fan)] if fan is not None else [] for fan in fans]
    for ops in cars:
      ops.append((_keep, screen))
    return cars, screen

  def _shadows(self, poses) -> list:
    """Ground ops: a soft dark footprint under each car at poses (x, y, heading), a little larger than its body.

    Four stacked footprints (SHADOW_LAYERS) make it soft. They are drawn as the rings between them, each once with
    the layers over it combined (1 - product of 1 - alpha), so the shadow looks the same while each pixel is blended
    once instead of up to four times."""
    if not poses:
      return []
    plans, strip_size = _shadow_plans(LEAD_LENGTH, LEAD_WIDTH)
    positions = np.asarray(poses, dtype=np.float64)
    c, s = np.cos(positions[:, 2]), np.sin(positions[:, 2])
    rotations = np.stack((c, s, -s, c), axis=1).reshape(-1, 2, 2)
    points = np.ascontiguousarray(plans @ rotations + positions[:, None, :2], dtype=np.float32)
    alpha = SHADOW_ALPHA * self.opacity / 255
    clear = 1.0
    colors = []
    for _, share in SHADOW_LAYERS:
      clear *= 1.0 - alpha * share
      colors.append(_ccolor((0, 0, 0, 255 * (1.0 - clear))))

    # As in _strips, keep the shared array alive for every pointer into it.
    address = points.ctypes.data
    stride = points.strides[1]
    fan_size = len(plans) - strip_size * (len(colors) - 1)
    ops = []
    for _ in poses:
      for color in colors[:-1]:
        ops.append((_raw.DrawTriangleStrip, address, strip_size, color))
        address += strip_size * stride
      ops.append((_raw.DrawTriangleFan, address, fan_size, colors[-1]))
      address += fan_size * stride
    ops.append((_keep, points))
    return ops

  def _map(self, scene, x_max: float, tiles: bool = False, ground: bem.ViewParams | None = None) -> list:
    """Match the map to the model's road and return the route's ground ops. With tiles (inside the raylib ground
    pass), the road network from the map tiles is drawn first, under everything else; ground is the camera when the
    software renderer's pass projects on the CPU (_run_ground)."""
    self._route_approximate = False
    if self.clock() < self._map_retry_at:
      return []
    try:
      return self._navigation_route(scene, x_max, tiles, ground)
    except Exception:
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("3D navigation data unavailable")
      self._map_retry_at = self.clock() + 2.0
      self._map_locked = False
      self._map_vis = 0.0
      return []

  def _route_status(self, rect) -> None:
    if self._route_approximate:
      size = self._font_size(rect) * SUBLABEL_SCALE
      self._outlined("Approximate GPS route", size, rect.x + 12, rect.y + rect.height - size - 12, (245, 185, 91))

  @staticmethod
  def _yaw_rate(scene) -> float | None:
    """The car's yaw rate for the map's heading: 0 while stopped, so it cannot drift; None without a live model."""
    if not scene.valid or scene.yaw_rate is None or scene.v_ego is None:
      return None
    return scene.yaw_rate if scene.v_ego > MAP_TURN_SPEED else 0.0

  def _navigation_route(self, scene, x_max: float, tiles: bool = False, ground: bem.ViewParams | None = None) -> list:
    underlay = self.map_underlay
    if underlay is None:
      return []
    if tiles and getattr(underlay, 'decorate', None) is None:
      underlay.shape = _round_tile_off_thread
      underlay.decorate = _map_cells_off_thread  # each tile's draw data, built once, in the geometry helper process
    placed = underlay.update(self._yaw_rate(scene))
    self._map_placed = placed or []
    if placed is None:
      self._map_road = None
      self._map_locked = False
      self._map_vis = 0.0
      self._map_segments = np.empty((0, 2, 2))
      self._map_kinds = np.empty((0, 2), np.int8)
      return []
    lateral, turn = self._map_alignment(scene, placed)
    now = self.clock()
    dt = 0.0 if self._map_clock is None else min(max(now - self._map_clock, 0.0), 0.5)
    self._map_clock = now
    step = dt / MAP_FADE_S
    self._map_vis = min(1.0, self._map_vis + step) if self._map_locked else max(0.0, self._map_vis - step)
    if tiles and self._map_vis > 0.0:
      self._map_tiles(placed, lateral, turn, x_max, ground)
    nav = self.navigation
    if nav is None or getattr(nav, 'arrived', False) or not getattr(nav, 'route', ()):
      return []
    route = underlay.route(nav.route)
    if route is None:
      return []
    return self._route_ops(scene, *route, lateral if self._map_vis else 0.0, turn if self._map_vis else 0.0, x_max, placed)

  def _buildings(self, view) -> None:
    """3D buildings from the map, extruded from their footprints and placed like the road lines. Drawn after the
    ground (a building always covers the ground behind it) with depth testing among themselves, before the cars."""
    got = self._building_tiles()
    if got is None:
      return
    gpu, drawn = got
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix
    lateral, turn = self._map_shift
    _raw.rlDrawRenderBatchActive()
    if gpu.depth_bits() == 0:
      return  # no depth buffer on this target: buildings would overlap wrongly, so they are left out
    modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
    if np.allclose(outer, modelview):
      outer = np.eye(4)
    camera = _matrix_array(gpu.projection()) @ modelview @ outer @ bem.depth_matrix(view)
    shader = gpu.shader_id()
    gpu.gl_clear(gpu.GL_DEPTH_BUFFER_BIT)
    gpu.depth_on()
    gpu.enable_shader(shader)
    gpu.texture_slot(0)
    gpu.enable_texture(gpu.default_texture())
    slot = ctypes.c_int(0)
    gpu.uniform(gpu.loc_texture, ctypes.byref(slot), gpu.UNIFORM_INT, 1)
    tint = (ctypes.c_float * 4)(1.0, 1.0, 1.0, self.opacity * self._map_vis)
    gpu.uniform(gpu.loc_color, tint, gpu.UNIFORM_VEC4, 1)
    try:
      for buffers, pose in drawn:
        mvp = camera @ pose_matrix(*pose, lateral=lateral, turn=turn)
        gpu.uniform_matrix(gpu.loc_mvp, _CMatrix(*mvp.astype(np.float32).ravel().tolist()))
        gpu.bind(buffers)
        gpu.draw_arrays(0, buffers[3])
        gpu.disable_vao()
        gpu.disable_vbo()
    finally:
      gpu.disable_texture()
      gpu.disable_shader()
      gpu.depth_off()

  def _building_tiles(self):
    """(_Gpu3d, [(uploaded buffers, pose)]) of the building tiles to draw this frame, uploading at most
    BUILDING_UPLOADS_PER_FRAME new ones and releasing those gone; None when there is nothing to draw."""
    underlay = self.map_underlay
    if underlay is None or self._map_vis <= 0.0 or getattr(underlay, 'buildings', None) is None:
      return None
    try:
      tiles = underlay.buildings()
    except Exception:
      return None
    gpu = _gpu() if tiles or self._building_gpu else None
    if gpu is None:
      return None
    live = {id(mesh) for mesh, _ in tiles}
    for key in [k for k in self._building_gpu if k not in live]:
      gpu.release(self._building_gpu.pop(key))
    uploads = BUILDING_UPLOADS_PER_FRAME
    for mesh, _ in tiles:
      if id(mesh) not in self._building_gpu and len(mesh.positions) and uploads > 0:
        self._building_gpu[id(mesh)] = gpu.upload(mesh.positions, mesh.colors)
        uploads -= 1
    drawn = [(self._building_gpu[id(mesh)], pose) for mesh, pose in tiles if id(mesh) in self._building_gpu and pose is not None]
    return (gpu, drawn) if drawn else None

  def _map_tiles(self, placed, lateral: float, turn: float, x_max: float, ground: bem.ViewParams | None = None) -> None:
    """Draw the visible cells of each road tile."""
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix, to_car
    a = int(MAP_ALPHA * self.opacity * self._map_vis)
    if self._map_colours[0] != a:
      self._map_colours = a, {key: _ccolor(_rgba(map_key_rgb(key), a)) for key in MAP_KEYS}
    colors = self._map_colours[1]
    fallback = colors[4]
    if ground is not None:
      self._map_decks = self._map_tiles_cpu(placed, lateral, turn, x_max, ground, colors, fallback,
                                            above=self._map_level if self._map_road is not None else 0,
                                            clip=self._ground_clip)
      return
    _raw.rlDrawRenderBatchActive()
    camera = _raw.rlGetMatrixModelview()
    outer = _matrix_array(camera)
    try:
      for anchor, pose in placed:
        cells = anchor.drawn
        if not isinstance(cells, MapCells) or not len(cells.centres):
          continue
        x, y = to_car(cells.centres, *pose, lateral, turn).T
        r = cells.radii
        shown = (x > -MAP_BEHIND - r) & (x < x_max + r) & (np.abs(y) < MAP_BEHIND + x_max * 0.9 + r)
        if not shown.any():
          continue
        calls, strip = cells.calls, _raw.DrawTriangleStrip
        ops = [(strip, ptr, n, colors.get(key, fallback))
               for ptr, n, key in map(calls.__getitem__, np.flatnonzero(shown[cells.cell_of]).tolist())]
        placed_camera = outer @ pose_matrix(*pose, lateral=lateral, turn=turn)
        _raw.rlSetMatrixModelview(_CMatrix(*placed_camera.astype(np.float32).ravel().tolist()))
        _run(ops)
        _raw.rlDrawRenderBatchActive()
    finally:
      _raw.rlSetMatrixModelview(camera)

  @staticmethod
  def _map_tiles_cpu(placed, lateral: float, turn: float, x_max: float, ground: bem.ViewParams, tile_colors, fallback,
                     above: int = MAP_DECK_LEVELS, clip: tuple | None = None) -> '_CpuFill | None':
    """_map_tiles for the software renderer, whose matrix stack rlSetMatrixModelview never reaches: each tile's
    vertices go through the camera and its pose on the CPU once a frame, and the cells in view are filled as one
    triangle list (_CpuFill), in the same order. Bridge decks above level `above` (the car's) are held back and
    returned, for the caller to fill after the car's own road, which they cross over. Triangles wholly past one edge
    of clip (the pass's scissor, left, top, right, bottom) are left out: most of a cell in view lies off the screen,
    and the rasterizer still pays for each of its triangles."""
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix, to_car
    fill, decks = _CpuFill(), _CpuFill()
    for anchor, pose in placed:
      cells = anchor.drawn
      if not isinstance(cells, MapCells) or not len(cells.centres):
        continue
      if _native_map_tile is not None and clip is not None:
        car = pose_matrix(*pose, lateral=lateral, turn=turn)
        shown = _native_cells_shown(np.ascontiguousarray(cells.centres, np.float64), np.ascontiguousarray(cells.radii, np.float64),
                                    (car[0, 0], car[0, 1], car[0, 3], car[1, 0], car[1, 1], car[1, 3]), x_max, MAP_BEHIND)
        if shown is None:
          continue
        tile = _cells_triangles(cells)
        vertices, index, keys = _tile_pick(tile, shown)
        if not len(index):
          continue
        palette, over, see_through = _tile_palette(tile.keys, tile_colors, fallback, above)
        points, colors, deck_points, deck_colors = _native_map_tile(
          np.ascontiguousarray(vertices, np.float32), index, keys, ground.matrix @ car, clip, palette, over, see_through)
        if len(deck_points):
          decks.points.append(deck_points)
          decks.colors.append(deck_colors)
        if len(points):
          fill.points.append(points)
          fill.colors.append(colors)
        continue
      x, y = to_car(cells.centres, *pose, lateral, turn).T
      r = cells.radii
      shown = (x > -MAP_BEHIND - r) & (x < x_max + r) & (np.abs(y) < MAP_BEHIND + x_max * 0.9 + r)
      if not shown.any():
        continue
      tile = _cells_triangles(cells)
      vertices, index, keys = _tile_pick(tile, shown)
      if not len(index):
        continue
      pixels = _ground_screen(ground.matrix @ pose_matrix(*pose, lateral=lateral, turn=turn), vertices)
      if clip is not None:
        index, keys = _on_screen(pixels, index, keys, clip)
        if not len(index):
          continue
      palette = np.array([_packed_color(tile_colors.get(key, fallback)) for key in tile.keys], np.uint32)
      over = np.array([key // MAP_DECK_KEY > above for key in tile.keys], bool)[keys]
      if over.any():
        alpha = (palette >> 24) * MAP_OVERPASS_ALPHA
        see_through = (palette & 0xFFFFFF) | (alpha.astype(np.uint32) << 24)
        decks.points.append(pixels[index[over]])
        decks.colors.append(see_through[keys[over]])
        index, keys = index[~over], keys[~over]
      fill.points.append(pixels[index])
      fill.colors.append(palette[keys])
    fill.flush()
    return decks if decks.points else None

  @staticmethod
  def _match_route(lines, parts):
    return bew.match_route(lines, parts)

  def _route_traffic(self) -> list:
    """[(first row, last row, RGB), ...] of each piece of the route by how it drives, worked out once."""
    _, pieces, anchor = self._route_dense
    held, now = self._route_drives, getattr(self.navigation, 'traffic', ())
    if held[0] is not pieces or held[1] is not now:
      places = getattr(anchor, 'places', ())
      if now and len(places) == len(pieces):
        runs = [[(first, last, TRAFFIC_RGB[level]) for first, last, level in bew.route_traffic(line, at, len(points), ROUTE_STEP, now)]
                for (_, line), at, (points, _) in zip(anchor.lines, places, pieces, strict=True)]
      else:
        runs = [[(0, len(points) - 1, GPU_ROUTE_RGB)] for points, _ in pieces]
      held = self._route_drives = pieces, now, runs
    return held[2]

  def _route_ops(self, scene, anchor, pose, lateral: float, turn: float, x_max: float, tiles=()) -> list:
    """Route shoulders around the model path: blue, or in the colors of its traffic; dashed amber when GPS placement is approximate."""
    from openpilot.starpilot.ui.birds_eye_map import to_car
    key = (id(anchor), tuple(id(tile) for tile, _ in tiles))
    if self._route_dense[0] != key:
      lines = tuple(np.asarray(line, dtype=np.float64) for _, line in anchor.lines if len(line) >= 2)
      if not any(len(tile.segments) for tile, _ in tiles):
        self._route_dense = key, bew.route_pieces(lines, (), ROUTE_STEP), anchor
      else:
        # Snapping onto the map's roads runs in the geometry helper; until it is back, the last snapped route stays
        # (or, for a newly cut route, the unsnapped one), so the render thread never waits for it.
        if self._route_jobs is None:
          self._route_jobs = bew.LatestJob('birds-eye-route')

        def snap():
          origin = np.asarray(pose[:2])
          shown = [(tile, tile_pose) for tile, tile_pose in tiles if len(tile.segments)]
          parts = tuple(tile.segments + (origin - tile_pose[:2]) for tile, tile_pose in shown)
          return bew.run('route_pieces', lines, parts, ROUTE_STEP, tuple(_oneway(tile) for tile, _ in shown))

        self._route_jobs.submit(key, snap)
        done = self._route_jobs.take(key)
        if done is not None:
          self._route_dense = key, done, anchor
        elif len(self._route_dense) < 3 or self._route_dense[2] is not anchor:
          self._route_dense = ('unsnapped', key), bew.route_pieces(lines, (), ROUTE_STEP), anchor
    placed = [(to_car(points, *pose, lateral, turn), dash) for points, dash in self._route_dense[1]]
    # While the car follows the route, the route near it runs through the car's lane: the route and the map's roads
    # can be meters apart (a divided highway is two lines), and that is not the car being off the route.
    target = bew.route_offset_at_car([car for car, _ in placed])
    now = self.clock()
    fresh = self._route_lock_at is None or now - self._route_lock_at > 1.0
    dt = 0.0 if fresh else max(now - self._route_lock_at, 0.0)
    self._route_lock_at = now
    goal = 0.0 if target is None else target
    if fresh:
      self._route_lock = goal  # a route just shown starts locked; later moves ease
    else:
      self._route_lock += (goal - self._route_lock) * -math.expm1(-dt / bew.ROUTE_LOCK_TAU)
      if target is None and abs(self._route_lock) < 0.05:
        self._route_lock = 0.0
    if self._route_lock:
      placed = [(bew.shift_near_car(car, self._route_lock), dash) for car, dash in placed]
    if self._maneuver is not None and self._maneuver.horizon and nav_bend(getattr(self.navigation, 'modifier', None)):
      if self._maneuver_pin is None or self._maneuver_pin[0] is not anchor:
        pin = bew.maneuver_point([car for car, _ in placed], self._maneuver.distance)
        if pin is not None:
          from openpilot.starpilot.ui.birds_eye_map import pose_matrix
          matrix = pose_matrix(*pose, lateral=lateral, turn=turn)
          self._maneuver_pin = anchor, (pin - matrix[:2, 3]) @ matrix[:2, :2]
      if self._maneuver_pin is not None and self._maneuver_pin[0] is anchor:
        self._turn_position = to_car(self._maneuver_pin[1], *pose, lateral, turn)
    aligned = self._map_locked and any(np.any((np.abs(car[:, 0]) < 4) & (np.abs(car[:, 1]) < 6)) for car, _ in placed)
    ops = []
    for (car, dash), drives in zip(placed, self._route_traffic(), strict=True):
      shown = (car[:, 0] > -MAP_BEHIND) & (car[:, 0] < x_max)
      if not aligned:
        shown &= dash
        drives = [(0, len(car) - 1, (245, 185, 91))]
      for lo, hi in bem.valid_runs(shown):
        if hi - lo >= 2:
          left, right = _ribbon(car[lo:hi], 1.35)
          for first, last, rgb in drives:
            first, last = max(first - lo, 0), min(last + 1 - lo, hi - lo)
            if last - first >= 2:
              ops.append(_strip(bem.strip_points(left[first:last], right[first:last]), _rgba(rgb, 200 * self.opacity)))
    self._route_approximate = bool(ops) and not aligned
    return ops

  def _near_segments(self, anchor, pose) -> np.ndarray:
    """A tile's segments within MAP_NEAR of the car, re-selected only after it moves MAP_NEAR_STEP."""
    held = self._map_near.get(id(anchor))
    if held is None or held[0] is not anchor or abs(held[1] - pose[0]) + abs(held[2] - pose[1]) > MAP_NEAR_STEP:
      segments = anchor.segments
      reach = MAP_NEAR + MAP_NEAR_STEP
      # A long straight segment counts when its box is near. Elementwise over the two ends: NumPy's reductions along
      # a length-2 middle axis take milliseconds for a tile's segments on the comma.
      start, end = segments[:, 0], segments[:, 1]
      lo, hi = np.minimum(start, end), np.maximum(start, end)
      north, east = np.float64(pose[0]), np.float64(pose[1])
      mask = (lo[:, 0] - reach < north) & (north < hi[:, 0] + reach) & (lo[:, 1] - reach < east) & (east < hi[:, 1] + reach)
      cls, level = _class_level(anchor)
      held = self._map_near[id(anchor)] = (anchor, pose[0], pose[1], segments[mask], _oneway(anchor)[mask],
                                           np.stack((cls[mask], level[mask]), axis=1), np.flatnonzero(mask))
    return held[3]

  def _near_oneway(self, anchor) -> np.ndarray:
    """The one-way flags of _near_segments(anchor), parallel to it."""
    return self._map_near[id(anchor)][4]

  def _near_class_level(self, anchor) -> np.ndarray:
    """(class, deck level) per segment of _near_segments(anchor), as an (M, 2) array."""
    return self._map_near[id(anchor)][5]

  def _map_alignment(self, scene, placed) -> tuple[float, float]:
    """The map's (lateral, turn) correction: map matching, so the car sits on its road in the map.

    The nearest map road heading the car's way (within MAP_MATCH_Y, MAP_MATCH_ANGLE) is held on the car's own lane, or
    under the car itself without the model's lanes. The map has no lanes of its own and draws every road one lane wide,
    so there is nothing else for it to line up with. The first match snaps; later ones ease.

    It is slid and turned as a whole, never bent. On a drive the map's roads had the lane's shape to within 0.25 m over
    50 m, while the GPS heading was off by 1 degree as a rule and by 6 in bends and after turns: 5 m off the lane at 50 m."""
    from openpilot.starpilot.ui.birds_eye_map import ALIGN_X, road_at, to_car
    self._map_near = {key: held for key, held in self._map_near.items() if any(held[0] is a for a, _ in placed)}
    parts, oneway, kinds, owners = [], [], [], []
    for which, (anchor, pose) in enumerate(placed):
      if len(near := self._near_segments(anchor, pose)):
        parts.append(to_car(near.reshape(-1, 2), *pose).reshape(-1, 2, 2))
        oneway.append(self._near_oneway(anchor))
        kinds.append(self._near_class_level(anchor))
        owners.append(which)
    segments = np.concatenate(parts) if parts else np.empty((0, 2, 2))
    oneway = np.concatenate(oneway) if oneway else np.zeros(0, bool)
    kinds = np.concatenate(kinds) if kinds else np.zeros((0, 2), np.int8)
    self._map_segments = segments
    self._map_kinds = kinds
    now = self.clock()
    if not self.gpu_render:
      self._hold_heading(scene, placed, now)
    if self._turning and self._map_locked and not self.gpu_render:
      return self._carry_map(scene, now)
    self._map_carry = None
    if self._own_road is None:
      from openpilot.selfdrive.ui.onroad.birds_eye_road import OwnRoad
      self._own_road = OwnRoad()
    settling = now - self._turned_at < MAP_SETTLE_S
    if self._map_locked and self._map_toward is not None and 0.0 <= now - self._map_matched_at < MAP_MATCH_EVERY_S:
      dt, self._map_slide_at = min(max(now - self._map_slide_at, 0.0), 0.5), now
      self._map_shift = self._slide(self._map_shift, self._map_toward, dt, now, settling)
      return self._map_shift
    self._map_matched_at = now
    target, held_road, same, which, segment = None, self._map_road, False, None, 0
    model_x = min(ALIGN_X, scene.draw_distance - 1.0)
    if not self.gpu_render and scene.valid and len(scene.lanes) == 4 and model_x >= 3.0:
      # The map's road is picked a little ahead (model_x), then slid so its line lies in the car's lane beside the car
      # (MAP_SLIDE_X). GPS is off by meters, much the same from one second to the next: the road is looked for where it
      # was last, going by where the map is headed, not by how far it has slid. Partway from one road to the next that
      # would find the first one again, and the map would go back and forth between them.
      lateral, turn = self._map_slide_target, self._map_shift[1]
      c, s = math.cos(turn), math.sin(turn)
      left, right = (bem.lateral_at(scene.grid, edge, model_x, math.nan) for edge in scene.edges) if len(scene.edges) == 2 else (0.0, 0.0)
      width = right - left if 4.0 < right - left < 40.0 else 0.0
      if self._map_locked and not settling and abs(lateral) < MAP_BIAS_MAX:
        expected = c * (self._lane_centre(scene, model_x) - lateral) - s * model_x
      else:
        expected = (left + right) / 2 if width else 0.0
      road = None
      if self._map_locked and not settling and abs(lateral) < MAP_BIAS_MAX and owners:
        # The road the car was on stays its road while it is there, until one that leaves it fits the lane ahead better.
        other = self._other_road(scene, placed, now)
        if other is not None:
          self._own_road.take(other, now)
          self._map_turn_doubt = MAP_TURN_DOUBT  # it was turned to suit the last road
        at = self._own_road.at(placed, model_x, expected)
        if at is not None and abs(at) < MAP_MATCH_Y:
          rows = np.flatnonzero(np.concatenate([self._own_road.holds(placed[k][0], self._map_near[id(placed[k][0])][6]) for k in owners]))
          road = self._road_near(segments[rows], oneway[rows], kinds[rows], model_x, at, 0.0)
          road = None if road is None else (road[0], road[1], int(rows[road[2]]))
      if road is None:
        road = self._road_near(segments, oneway, kinds, model_x, expected, width)
      if road is not None:
        y, angle, i = road
        self._map_road = tuple(int(v) for v in kinds[i])
        beside = s * model_x + c * y + (MAP_SLIDE_X - c * model_x + s * y) * math.tan(angle + turn)
        target = (self._lane_centre(scene, MAP_SLIDE_X) - beside, turn)
        which, segment = self._segment_of(placed, parts, owners, i)
        same = self._own_road.on(placed[which][0], segment)
    else:  # the GPU map, or no model: the road at the car itself, nearest to its GPS position (curves can't
      # swap it for a neighbor the way a match 12 m ahead can)
      road = road_at(segments, x=0.0, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE, oneway=oneway, index=True)
      if road is not None:
        y, angle, i = road
        self._map_road = tuple(int(v) for v in kinds[i])
        target = (-y, 0.0 if self.gpu_render else -angle)  # the road's line under the car
    jumping = not (same or settling) and self._map_jumping(target, now)
    if jumping:
      self._map_road = held_road
    elif which is not None and self._own_road.wants(placed, same, now):
      if not same:
        self._map_turn_doubt = MAP_TURN_DOUBT  # it was turned to suit the other road
      self._own_road.follow(placed, which, segment, self._map_road[0], now, same)
    if jumping:
      target = (target[0], None)
    elif which is not None:
      # Where its line steps aside ahead, the map goes over bit by bit on the way there, not all at once under the car.
      target = (target[0] - self._own_road.steps_aside(placed, MAP_ASIDE_X), self._turn_onto_lane(scene, placed, target[1]))
    self._map_matched = target is not None and self._map_road is not None and self._map_road[0] >= 0
    if target is not None and self._map_road is not None and now - self._map_level_at >= MAP_LEVEL_EVERY:
      self._map_level, self._map_level_at = self._own_level(segments, oneway, kinds, self._map_road), now
    dt, self._map_slide_at = min(max(now - self._map_slide_at, 0.0), 0.5), now
    if target is not None:
      if not self._map_locked:
        self._map_shift, self._map_slide_target = (target[0], self._map_shift[1] if target[1] is None else target[1]), target[0]
      elif self.gpu_render:  # the GPU map centres the road under the car: keep up
        self._map_shift = tuple(old + (new - old) * GPU_MAP_ALIGN_RATE for old, new in zip(self._map_shift, target, strict=True))
      elif not jumping:
        self._map_shift = self._slide(self._map_shift, target, dt, now, settling)
      self._map_locked, self._map_lock_at = True, now
    self._map_toward = None if jumping or self.gpu_render else target
    moving = scene.v_ego is not None and scene.v_ego > 2.0
    if self._map_locked and moving and now - self._map_lock_at > MAP_LOCK_LOST_S:
      self._map_locked = False
    return self._map_shift

  def _segment_of(self, placed, parts, owners, i: int) -> tuple[int, int]:
    """(which of placed, its segment) of the i-th of the segments near the car."""
    k = 0
    while i >= len(parts[k]):
      i, k = i - len(parts[k]), k + 1
    return owners[k], int(self._map_near[id(placed[owners[k]][0])][6][i])

  def _lane_ahead(self, scene, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(x, y) of the middle of the car's lane at those x up to where its lines stop being a lane or its path leaves it."""
    a, b = (np.interp(x, scene.grid, line, right=np.nan) for line in scene.lanes[1:3])
    width, end = b - a, min(scene.draw_distance, self._turn_out)
    lane = (width > 2.0) & (width < 5.5) & (x < end)
    n = len(lane) if lane.all() else int(np.argmin(lane))
    return x[:n], (a[:n] + b[:n]) / 2

  def _other_road(self, scene, placed, now: float):
    """The Road the car is on instead of the one followed, once that is sure; mostly None. Where a road forks, which line is
    nearest says little: the map has one line for a road of any width, and a ramp's starts at it, lanes away from the car.
    The model's lane says more. While the followed road runs like it, no other is looked for. Where it doesn't, one that
    does is the car's once it has for a while (a cumulative sum over the way driven): one that comes off that road, or any
    (a frontage road never meets it) once the followed one is further from the lane's shape than a step aside makes it."""
    own, held, dt = self._own_road, self._map_other, min(max(now - self._map_other_at, 0.0), 0.5)
    self._map_other, self._map_other_at = None, now
    x, y = self._lane_ahead(scene, MAP_FIT_X)
    turn, slack = self._map_shift[1], math.sqrt(self._map_turn_doubt)
    if own.road is None or len(x) < 3 or (misfit := own.misfit(placed, own.road, turn, slack, x, y)) < MAP_FITS_M:
      return None
    if self._map_branches[0] is not own.road:
      self._map_branches = own.road, {}
    known, roads, best, traced = self._map_branches[1], [], None, False
    for k in (len(x) - 1, len(x) // 2):
      way = math.atan2(y[k] - y[k - 1], x[k] - x[k - 1])
      for which, segment in own.branches(placed, turn, float(x[k]), float(y[k]), way, MAP_OTHER_MAX):
        anchor = placed[which][0]
        key = id(anchor), own.line_of(anchor, segment)
        if key not in known:
          one = next((one for one in known.values() if own.runs(one[0], anchor, segment)), None)  # the next line of one seen before
          if one is None:
            if traced:
              continue  # the next time: it takes a millisecond or more
            road, traced = own.trace(placed, which, segment, int(_class_level(anchor)[0][segment])), True
            one = road, own.leaves(placed, road)
          known[key] = one
        if known[key] not in roads:
          roads.append(known[key])
    for road, leaves in roads:
      if (leaves or misfit > MAP_LOST_M) and (off := own.misfit(placed, road, turn, slack, x, y)) < (misfit if best is None else best[1]):
        best = road, off, leaves
    if best is None:
      return None
    road, off, leaves = best
    better, over = min((misfit - off) / MAP_FITS_BETTER_M, 1.0), MAP_OTHER_ROAD_M
    if leaves and (side := self._lane_split.side) and abs(beside := own.beside(placed, road, turn, float(x[-1]))) > MAP_SPLIT_BESIDE:
      over *= MAP_SPLIT_FOR if side * beside > 0 else MAP_SPLIT_AGAINST
    sure = (held[1] if held is not None and held[0] is road else 0.0) + better * max(scene.v_ego or 0.0, 0.0) * dt / over
    if sure >= 1.0:
      return road
    self._map_other = road, sure
    return None

  def _map_jumping(self, target, now: float) -> bool:
    """Whether target is a match on another road that has not lasted MAP_JUMP_CONFIRM_S yet: the map stays where it is, so
    a ramp or frontage road matched for a moment does not pull it over. The wait is natehuby76's, from Nate-testing."""
    if (target is None or not self._map_locked or self.gpu_render or
        abs(target[0] - self._map_slide_target) <= MAP_JUMP_M):
      self._map_jump = None
      return False
    held = self._map_jump
    since = held[1] if held is not None and abs(target[0] - held[0]) <= MAP_JUMP_AGREE_M else now
    self._map_jump = target[0], since
    return now - since < MAP_JUMP_CONFIRM_S

  def _slide(self, shift, target, dt: float, now: float, settling: bool = False) -> tuple:
    """Hold the map on its target: GPS wander is followed within MAP_SNAP_TAU, so the map's road stays in the car's lane.
    A target over MAP_SLIDE_JUMP away (another lane, or another road) is glided to over MAP_SLIDE_TAU instead, unless the
    car has just turned onto that road (settling). It turns (when the target says how) the quicker the less its heading
    is known, as a Kalman filter would: right after a turn at once, and on a straight hardly."""
    if abs(target[0] - self._map_slide_target) > MAP_SLIDE_JUMP:
      self._map_catch_up = now + MAP_SLIDE_CATCH_UP
    self._map_slide_target = target[0]
    k = -math.expm1(-dt / (MAP_SLIDE_TAU if now < self._map_catch_up and not settling else MAP_SNAP_TAU))
    turn = shift[1]
    if target[1] is not None:
      k_turn = -math.expm1(-dt * min(self._map_turn_doubt / MAP_TURN_NOISE, 1.0 / MAP_SNAP_TAU))
      self._map_turn_doubt *= 1.0 - k_turn
      turn += (target[1] - turn) * k_turn
    return shift[0] + (target[0] - shift[0]) * k, turn

  def _hold_heading(self, scene, placed, now: float) -> None:
    """Turn the map with the car's own turning from one picture to the next. While its road can be compared with the lane,
    what GPS corrects in the bearing is taken back out: the lane tells the heading better. How far off it may be by now
    grows as the car drives, turns, and disagrees with GPS."""
    bearing = placed[0][1][2] if placed else None
    held, self._map_heading = self._map_heading, None if bearing is None else (bearing, now)
    if held is None or bearing is None:
      self._map_turn_doubt = MAP_TURN_DOUBT
      return
    dt = min(max(now - held[1], 0.0), 0.5)
    turned = (self._yaw_rate(scene) or 0.0) * dt
    gps = math.remainder(bearing - held[0] - turned, math.tau)
    self._map_turn_doubt = min(self._map_turn_doubt + MAP_TURN_DRIFT * dt + MAP_TURN_PER_RAD * abs(turned) + gps * gps, MAP_TURN_DOUBT)
    if self._map_locked and self._map_toward is not None and self._map_toward[1] is not None:
      self._map_shift = self._map_shift[0], self._map_shift[1] + gps
      self._map_toward = self._map_toward[0], self._map_toward[1] + gps

  def _turn_onto_lane(self, scene, placed, turn: float) -> float | None:
    """The map's turn that runs its road the way the car's lane runs, None when that can't be told: too little lane, or a
    road of another shape (the lane leaves it, or it is not the car's road, as another one may be)."""
    x, y = self._lane_ahead(scene, MAP_TURN_X)
    if self._map_other is not None or len(x) < 2 or x[-1] - x[0] < MAP_TURN_SPAN:
      return None
    off = self._own_road.turned_off(placed, turn, x, y)
    return None if off is None else min(max(turn + off, -MAP_TURN_MAX), MAP_TURN_MAX)

  @staticmethod
  def _lane_centre(scene, x: float) -> float:
    """The middle of the car's lane at x, or of the car where the model's two lines are not a lane."""
    a, b = (bem.lateral_at(scene.grid, scene.lanes[k], x, math.nan) for k in (1, 2))
    return (a + b) / 2 if 2.0 < b - a < 5.5 and a < 1.0 and b > -1.0 else 0.0

  @staticmethod
  def _road_near(segments, oneway, kinds, x: float, y: float, width: float):
    """road_at for the map road nearest to y. A road the model sees wider than a single lane's is not taken for a ramp
    or an alley while a bigger road runs beside it: where a ramp joins, both lie inside the road the model sees."""
    from openpilot.starpilot.ui.birds_eye_map import LINK, MINOR, road_at
    if not len(segments):
      return None
    moved = segments - (0.0, y)
    hit = road_at(moved, x=x, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE, oneway=oneway, index=True)
    if hit is not None and width > MAP_NARROW_M and kinds[hit[2]][0] in (LINK, MINOR):
      wide = np.flatnonzero((kinds[:, 0] != LINK) & (kinds[:, 0] != MINOR))
      other = road_at(moved[wide], x=x, max_y=abs(hit[0]) + MAP_WIDER_M, max_angle=MAP_MATCH_ANGLE, oneway=oneway[wide], index=True)
      if other is not None:
        hit = other[0], other[1], int(wide[other[2]])
    return None if hit is None else (hit[0] + y, hit[1], hit[2])

  def _carry_map(self, scene, now: float) -> tuple[float, float]:
    """The map's correction in a turn. There is no road to match until the car is on the next one, so the correction
    stays with the ground (GPS is off the same way, whichever way the car points) and is left out as the car turns."""
    dt, self._map_slide_at = min(max(now - self._map_slide_at, 0.0), 0.5), now
    self._map_lock_at = now
    lateral, turn = self._map_shift
    began, turned = self._map_carry or (lateral, 0.0)
    self._map_carry = began, turned + (self._yaw_rate(scene) or 0.0) * dt
    self._map_shift = began * math.cos(self._map_carry[1]), turn
    self._map_slide_target = self._map_shift[0]
    return self._map_shift

  def _watch_turn(self, scene) -> None:
    """Whether the car is turning off its road, and how far the model's own road is faded out for it."""
    now, yaw = self.clock(), abs(self._yaw_rate(scene) or 0.0)
    dt = 0.0 if self._turn_clock is None else min(max(now - self._turn_clock, 0.0), 0.5)
    self._turn_clock = now
    turning = (scene.v_ego or 0.0) < TURN_MAX_V and (yaw > TURN_YAW or (yaw > TURN_YAW_CUT and self._turn_out < TURN_CUT_M))
    if self._turning and not turning:
      self._turned_at = now
    self._turning = turning
    self._turn_fade = min(max(self._turn_fade + (-dt if turning else dt) / TURN_FADE_S, 0.0), 1.0)

  @staticmethod
  def _own_level(segments, oneway, kinds, road) -> int:
    """The highest bridge deck level of the car's own map road (its class, ahead along MAP_LEVEL_AHEAD): decks above
    it cross over the car's road and are drawn after it; its own decks, where it rises onto a bridge ahead, stay under
    its fill instead of being drawn over it at their narrower map width."""
    from openpilot.starpilot.ui.birds_eye_map import road_at
    level = road[1]
    for x in MAP_LEVEL_AHEAD:
      hit = road_at(segments, x=x, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE, oneway=oneway, index=True)
      if hit is not None and int(kinds[hit[2]][0]) == road[0]:
        level = max(level, int(kinds[hit[2]][1]))
    return level

  def _preview_places(self, scene, leads) -> list[tuple]:
    """(lead x, y, preview x, y, heading, rgb) of each lead whose PREVIEW_S position is worth showing."""
    out = []
    for lead, (x, y, _) in leads:
      if lead.ahead is None:
        continue
      dx, dy = lead.ahead
      if abs(dx) < PREVIEW_MIN[0] and abs(dy) < PREVIEW_MIN[1]:
        continue
      px, py = x + dx, y + dy
      if px - LEAD_LENGTH / 2 <= EGO_FRONT:
        continue  # behind the ego's bumper: nothing useful to show
      rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
      out.append((x, y, px, py, self._road_heading(scene, px), rgb))
    return out

  @staticmethod
  def _preview_link(x, y, px, py) -> np.ndarray:
    return bem.segment_quad((x + px) / 2, (y + py) / 2, math.atan2(py - y, px - x), math.hypot(px - x, py - y), 0.12)

  def _lead_previews(self, scene, leads) -> list:
    """Ground ops: a faint outline where the model puts each lead in PREVIEW_S, joined to it by a thin line."""
    ops = []
    a = self.opacity
    for x, y, px, py, heading, rgb in self._preview_places(scene, leads):
      outline = car_plan(px, py, heading, LEAD_LENGTH, LEAD_WIDTH)
      ops += [_fan(self._preview_link(x, y, px, py), _rgba(rgb, 90 * a)), _fan(outline, _rgba(rgb, 30 * a)),
              _strip(bem.ring_strip(outline, GHOST_OUTLINE), _rgba(rgb, 150 * a))]
    return ops

  def _ego_ground(self, run=_run) -> None:
    """The ego's shadow and front tyres, drawn on the road during the ground pass (meters)."""
    run(self._cached('ego_shadow', self.opacity, lambda: self._shadows([(EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0)])))
    run(self._front_tyres(self.scene.steering_deg))

  def _front_tyres(self, steering_deg: float) -> list:
    """Ground ops: the front tyres just outboard of the body, turned with the steering wheel so they show in a turn."""
    angle = round(bem.ego_wheel_angle(steering_deg), 2)
    alpha = 255 * self.opacity

    def build():
      def track(x):  # the tyre's outer wall a hair outboard of the body there
        return float(_car_width((x - (EGO_FRONT - EGO_LENGTH / 2)) / (EGO_LENGTH / 2), EGO_WIDTH / 2)) - TIRE_WIDTH / 2 + 0.04
      return [_fan(bem.segment_quad(x, side * track(x), turn, TIRE_LENGTH, TIRE_WIDTH), _rgba(TIRE, alpha))
              for x, turn in ((FRONT_AXLE, angle),) for side in (-1, 1)]
    return self._cached('tyres', (angle, alpha), build)

  def _lane_change_ghost(self, scene) -> list:
    """Ground ops. While the model's lane change is pending or under way, an outline of the ego car one lane over
    on that side: dim before the change starts, green once it does, red when that side's blind spot is set."""
    state, side = scene.lane_change_state, scene.lane_change_direction
    if state == 0 or side == 0:
      return []
    width = round(bem.lane_width(scene.lanes, scene.grid, EGO_FRONT, side), 1)
    blocked = scene.left_blindspot if side < 0 else scene.right_blindspot
    rgb, alpha = (GHOST_BLOCKED, 0.6) if blocked else (GHOST_GO, 0.5) if state >= 2 else (GHOST_PRE, 0.35)

    def build():
      outline = car_plan(EGO_FRONT - EGO_LENGTH / 2, side * width, 0.0, EGO_LENGTH, EGO_WIDTH)
      return [_fan(outline, _rgba(rgb, 40 * alpha * self.opacity)),
              _strip(bem.ring_strip(outline, GHOST_OUTLINE), _rgba(rgb, 255 * alpha * self.opacity))]
    return self._cached('ghost', (self.opacity, side, width, rgb, alpha), build)

  def _lead_poses(self, scene, view) -> list[tuple]:
    """(lead, (x, y, heading) of its centre), far to near, for the leads whose rear bumper is inside the view."""
    leads = [lead for lead in sorted(scene.leads, key=lambda lead: -lead.d_rel) if lead.d_rel + EGO_FRONT <= view.x_max]
    places = []
    for lead in leads:
      # The body's rear bumper is at dRel ahead of the ego front bumper: exactly the gap the label prints.
      cx = lead.d_rel + EGO_FRONT + LEAD_LENGTH / 2
      places.append((cx, lead.y, self._road_heading(scene, cx)))
    headings = self._lead_courses.update(self.clock(), scene.v_ego, self._yaw_rate(scene), places)
    return [(lead, (x, y, heading)) for lead, (x, y, _), heading in zip(leads, places, headings, strict=True)]

  def _leads(self, scene, rect, view, leads=None) -> None:
    """Lead bodies, far to near so a nearer car covers a farther one, and the closest lead's distance label."""
    size = self._font_size(rect)
    leads = self._lead_poses(scene, view) if leads is None else leads
    if self._object_cars:
      palettes, poses = [], []
      for alpha, pose in self._object_cars:
        a = min(255, round(255 * OBJECT_CAR_ALPHA * alpha * self.opacity / 16) * 16)
        palettes.append(((OBJECT_CAR, a), (LEAD_GLASS, a), (LEAD_LIGHT, a)))
        poses.append(pose)
      key = (id(view), tuple((round(x, 2), round(y, 2), round(h, 3)) for x, y, h in poses), tuple(palettes))
      cars, _ = self._cached('detected_bodies', key, lambda: self._cars(
        view, poses, _car_mesh(LEAD_LENGTH, LEAD_WIDTH, fine=False), palettes), keep=(view,))
      for ops in cars:
        _run(ops)
    if not leads:
      self._labels = []
      return
    palettes, rgbs = [], []
    for lead, _ in leads:
      rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
      alpha = 255 * (1.0 if lead.radar else 0.7) * self.opacity
      lit = lead.braking or (scene.hard_brake and lead is leads[-1][0])
      body = tuple(int(round(c / 8) * 8) for c in rgb)  # coarse steps keep the color cache warm as the distance changes
      palettes.append(((body, round(alpha)), (LEAD_GLASS, round(alpha)), (EGO_BRAKE if lit else LEAD_LIGHT, round(alpha))))
      rgbs.append(rgb)
    # Poses snap to LEAD_POSE_STEP, so a lead holding its place reuses last frame's projected body.
    poses = tuple((round(x / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(y / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(h, 3))
                  for _, (x, y, h) in leads)
    cars, screens = self._cached('lead_bodies', (id(view), poses, tuple(palettes)), lambda: self._cars(
      view, poses, _car_mesh(LEAD_LENGTH, LEAD_WIDTH, fine=False), palettes), keep=(view,))
    previous, self._labels = self._labels, []
    for (lead, _), rgb, ops, screen in zip(leads, rgbs, cars, screens, strict=True):
      _run(ops)
      if lead is leads[-1][0]:  # only the closest lead carries a distance
        self._lead_label(lead, rgb, screen, rect, size, previous, scene.hard_brake)

  def _lead_label(self, lead, rgb, screen, rect, size, previous, hard_brake: bool) -> None:
    text = bem.distance_label(lead.d_rel, self.metric)
    box_w, box_h = self.text.measure(text, size)
    pad = LABEL_PAD
    x = float(screen[:, 0].max()) + 10 + pad
    if x + box_w + pad > rect.x + rect.width - 8:
      x = float(screen[:, 0].min()) - 10 - pad - box_w
    y = min(max(float(screen[:, 1].mean()) - box_h / 2, rect.y + 4 + pad), rect.y + rect.height - box_h - 4 - pad)
    x, y = self._label_position(previous, x, y)
    if hard_brake:  # modelV2.meta.hardBrakePredicted: the nearest lead's distance pulses red
      pulse = 0.5 + 0.5 * math.sin(2 * math.pi * HARD_BRAKE_HZ * self.clock())
      rgb = tuple(round(c + (r - c) * pulse) for c, r in zip(rgb, STOP_RED, strict=True))
    self._outlined(text, size, x, y, rgb)

  def _label_position(self, previous: list[tuple[float, float]], x: float, y: float) -> tuple[float, float]:
    """Follow the car with a light filter, then snap to whole pixels, so a label neither jitters nor slides
    by sub-pixel amounts (each would redraw every glyph edge on the stream)."""
    near = min(previous, key=lambda p: math.hypot(p[0] - x, p[1] - y), default=None)
    distance = math.inf if near is None else math.hypot(near[0] - x, near[1] - y)
    if distance <= 2.0:
      x, y = near
    elif distance < LABEL_SNAP_PX:
      x, y = near[0] + (x - near[0]) * LABEL_SMOOTHING, near[1] + (y - near[1]) * LABEL_SMOOTHING
    self._labels.append((x, y))
    return float(round(x)), float(round(y))

  def _ego(self, scene, view) -> None:
    """The ego body, its tail lights bright while it brakes, and its corner lamps flashing with the blinkers."""
    alpha = 255 * self.opacity
    palette = ((EGO_BODY, alpha), (EGO_GLASS, alpha), (EGO_BRAKE if scene.braking else EGO_LIGHT, alpha))
    # The ego never moves on screen: its body is reprojected only when the camera or its lights change.
    ops = self._cached('ego', (id(view), palette), lambda: self._cars(
      view, [(EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0)], _car_mesh(EGO_LENGTH, EGO_WIDTH), [palette])[0][0], keep=(view,))
    _run(ops)
    self._blinkers(scene, view)

  def _blinkers(self, scene, view) -> None:
    """Amber lamps at the front and rear corners of the blinking side, on for half of each flash."""
    sides = [side for side, on in ((-1, scene.left_blinker), (1, scene.right_blinker)) if on]
    if not sides or (self.clock() * BLINKER_HZ) % 1.0 >= 0.5:
      return
    nose = 1.0 - 0.5 / EGO_LENGTH
    front = (EGO_FRONT - 0.25, float(_car_width(nose, EGO_WIDTH / 2)) - 0.1, float(_car_deck(nose)))
    rear = (EGO_FRONT - EGO_LENGTH - 0.02, 0.68 * float(_car_width(-1.0, EGO_WIDTH / 2)), 0.635)
    corners = [(x, side * y, z) for side in sides for x, y, z in (front, rear)]
    pixels = bem.car_to_widget(corners, None, view=view)
    radii = BLINKER_RADIUS / bem.meters_per_pixel(np.array([c[0] for c in corners]), view)
    a = self.opacity
    for (px, py), r in zip(pixels, radii, strict=True):
      centre = rl.Vector2(float(px), float(py))
      rl.draw_circle_v(centre, float(r) * 1.7, _color(BLINKER, 60 * a))
      rl.draw_circle_v(centre, max(1.5, float(r)), _color(BLINKER, 255 * a))

  # ---- speed limit ------------------------------------------------------------------------------

  def _speed_limit_sign(self, scene, rect) -> None:
    """A compact speed-limit sign at the top right: a US white rectangle in mph, a red-ringed disc in km/h."""
    if scene.speed_limit_mps is None or not self.speed_limit_sign:
      return
    a = self.opacity
    value = bem.speed_text(scene.speed_limit_mps, self.metric)
    height = max(56.0, rect.height * 0.12)
    top = rect.y + 12
    right = rect.x + rect.width - 16
    black = _color((16, 18, 24), 255 * a)
    if self.metric:
      r = height / 2
      centre = rl.Vector2(right - r, top + r)
      rl.draw_circle_v(centre, r, _color((255, 255, 255), 250 * a))
      rl.draw_ring(centre, r * 0.8, r, 0, 360, 36, _color((214, 40, 40), 255 * a))
      size = r * (0.95 if len(value) <= 2 else 0.75)
      w, h = self.text.measure(value, size)
      self.text.draw(value, size, round(centre.x - w / 2), round(centre.y - h / 2), black)
      return
    width = height * 0.8
    sign = rl.Rectangle(right - width, top, width, height)
    rl.draw_rectangle_rounded(sign, 0.18, 8, _color((255, 255, 255), 250 * a))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(sign.x + 3, sign.y + 3, width - 6, height - 6), 0.16, 8, 2.0, black)
    small, big = height * 0.17, height * 0.46
    y = top + height * 0.1
    for word in ('SPEED', 'LIMIT'):
      w, h = self.text.measure(word, small)
      self.text.draw(word, small, round(sign.x + (width - w) / 2), round(y), black)
      y += h * 0.95
    w, h = self.text.measure(value, big)
    self.text.draw(value, big, round(sign.x + (width - w) / 2), round(top + height * 0.93 - h), black)


def read_curve(sm, now_ns: int, started_frame: int) -> CurveMark | None:
  """A fresh slcState.curve with a candidate or a ceiling, through the UI's qualified reader (stale data rejected)."""
  try:
    from openpilot.starpilot.ui.runtime_snapshot import current_curve_message, curve_observation
  except ImportError:
    return None
  message = current_curve_message(sm, now_ns, after_frame=started_frame)
  observation = curve_observation(message, now_ns) if message is not None else None
  if observation is None:
    return None
  speed = observation.ceiling_mps if observation.ceiling_mps is not None else observation.candidate_mps
  if speed is None:
    return None
  return CurveMark(float(speed), float(observation.binding_distance), bool(observation.controlling),
                   observation.ceiling_mps is not None)


class BitmapText:
  """Adapter for StarPilot BitmapFonts (headless-safe), used by the projection and the preview."""
  def __init__(self, fonts, role=None):
    from openpilot.starpilot.ui.presentation import FontRole
    self.fonts = fonts
    self.role = FontRole.SEMI_BOLD if role is None else role

  def measure(self, text: str, size: float) -> tuple[float, float]:
    measured = self.fonts.measure(text, self.role, size)
    return measured.width, measured.height

  def draw(self, text: str, size: float, x: float, y: float, color: rl.Color) -> None:
    self.fonts.draw(text, self.role, size, x, y, color)
