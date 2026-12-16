# distutils: language = c++
# cython: language_level=3
"""Batch the compact road renderer's ribbon assembly and clipping."""
import numpy as np
from libc.math cimport fabsf, isfinite, fminf, fmaxf

def project(lines, widths, Py_ssize_t max_idx, z_offsets, bint invert_last, transform, clip):
  cdef Py_ssize_t n = len(lines), i, j, k, end, total = 0, span, count, dest
  cdef const float[:, :] line
  cdef float[:, :, :] expanded
  cdef const float[:, :, :] proj
  cdef float[:, :] scratch, polygon
  cdef float width, z_offset, x, y, z, zl, zr, lx, ly, rx, ry, ymin
  cdef bint invert
  cdef float xmin, xmax, top, bottom

  if len(widths) != n or (z_offsets is not None and len(z_offsets) != n):
    raise ValueError("Ribbon dimensions must match")
  counts = []
  for i in range(n):
    line = lines[i]
    end = min(max_idx + 1, line.shape[0])
    count = 0
    for j in range(end):
      if line[j, 0] >= 0:
        count += 1
    counts.append(count)
    total += count
  if not total or clip is None:
    return [np.empty((0, 2), dtype=np.float32) for _ in lines]

  points = np.empty((2, total, 3), dtype=np.float32)
  expanded = points
  k = 0
  for i in range(n):
    line = lines[i]
    width = widths[i]
    z_offset = 0 if z_offsets is None else z_offsets[i]
    for j in range(min(max_idx + 1, line.shape[0])):
      x = line[j, 0]
      if not x >= 0:
        continue
      y, z = line[j, 1], line[j, 2] + z_offset
      expanded[0,k,0] = expanded[1,k,0] = x
      expanded[0,k,1] = y - width
      expanded[1,k,1] = y + width
      expanded[0,k,2] = expanded[1,k,2] = z
      k += 1

  # Preserve the renderer's exact matrix multiplication grouping.
  if n > 1 and invert_last and z_offsets is not None:
    count = counts[-1]
    span = total - count
    lanes = (transform @ points[:, :span].reshape(2 * span, 3).T).reshape(3, 2, span)
    path = (transform @ points[:, span:].reshape(2 * count, 3).T).reshape(3, 2, count)
    proj = np.concatenate((lanes, path), axis=2)
  else:
    proj = (transform @ points.reshape(2 * total, 3).T).reshape(3, 2, total)

  xmin, top = clip.x, clip.y
  xmax, bottom = xmin + clip.width, top + clip.height
  scratch = np.empty((max(counts), 4), dtype=np.float32)
  result = []
  k = 0
  for i in range(n):
    count = 0
    ymin = 0
    invert = invert_last and i == n - 1
    end = k + counts[i]
    for j in range(k, end):
      zl, zr = proj[2,0,j], proj[2,1,j]
      if not (fabsf(zl) >= <float>1e-6 and fabsf(zr) >= <float>1e-6):
        continue
      lx, ly = proj[0,0,j] / zl, proj[1,0,j] / zl
      rx, ry = proj[0,1,j] / zr, proj[1,1,j] / zr
      if not (xmin <= lx <= xmax and xmin <= rx <= xmax and top <= ly <= bottom and top <= ry <= bottom):
        continue
      if invert and count and ly > ymin:
        continue
      ymin = ly
      scratch[count,0], scratch[count,1] = lx, ly
      scratch[count,2], scratch[count,3] = rx, ry
      count += 1
    k = end
    output = np.empty((2 * count, 2), dtype=np.float32)
    polygon = output
    for j in range(count):
      dest = 2 * count - 1 - j
      polygon[j,0], polygon[j,1] = scratch[j,0], scratch[j,1]
      polygon[dest,0], polygon[dest,1] = scratch[j,2], scratch[j,3]
    result.append(output)
  return result

cdef inline double hue_channel(double m1, double m2, double hue):
  if hue < 0.: hue += 1.
  if hue >= 1.: hue -= 1.
  if hue < 1./6.: return m1 + (m2-m1)*hue*6.
  if hue < .5: return m2
  if hue < 2./3.: return m1 + (m2-m1)*(2./3.-hue)*6.
  return m1

def shade(const float[:,:] points, const float[:] acceleration, float y, float height, make_color):
  cdef Py_ssize_t count = min(points.shape[0] // 2, acceleration.shape[0]), i=0
  cdef float track, stop, accel, hue, sat
  cdef double light, alpha, m1, m2
  stops, colors = [], []
  while i < count:
    track = points[i,1] + y
    if not y <= track <= y + height:
      i += 1
      continue
    stop = 1 - (track-y) / height
    accel = acceleration[i]
    if not isfinite(accel):
      return [], []
    hue = min(max(60 + accel*35, 0), 120)/<float>360
    sat = min(fabsf(accel*<float>1.5), <float>1)
    light = .95 + (.62-.95)*sat
    alpha = .4 if stop <= .375 else 0 if stop >= .75 else .4 - (stop-.375)*(.4/.375)
    m2 = light + sat - light*sat
    m1 = 2*light-m2
    colors.append(make_color(<int>(255*hue_channel(m1,m2,hue+1./3.)),
                             <int>(255*hue_channel(m1,m2,hue)),
                             <int>(255*hue_channel(m1,m2,hue-1./3.)), <int>(255*alpha)))
    stops.append(stop)
    i += 2 if i+2 < count else 1
  return colors, stops

def xyz_points(line):
  x, y, z = line.x, line.y, line.z
  cdef Py_ssize_t n=len(x), i
  if len(y) != n or len(z) != n:
    return np.array([x,y,z],dtype=np.float32).T
  out=np.empty((3,n),dtype=np.float32)
  cdef float[:,:] view=out
  for i in range(n):
    view[0,i] = x[i]
    view[1,i] = y[i]
    view[2,i] = z[i]
  return out.T

from libc.math cimport nearbyint

def blend_edge(unsigned char[:, :] pixels, const unsigned char[:, :] origin,
               const unsigned char[:, :] target, const unsigned char[:, :] palette,
               const double[:] heat, const double[:] settle, const double[:] alpha):
  cdef Py_ssize_t i, j, n=pixels.shape[0], k
  cdef double moving, color
  if (origin.shape[0] != n or target.shape[0] != n or heat.shape[0] != n or settle.shape[0] != n or alpha.shape[0] != n
      or pixels.shape[1] < 3 or origin.shape[1] < 3 or target.shape[1] < 3 or palette.shape[1] < 3 or palette.shape[0] != 512):
    raise ValueError("Color buffers must describe the same edge")
  for i in range(n):
    k = <Py_ssize_t>heat[i]
    for j in range(3):
      moving = palette[k,j]
      color = moving + (target[i,j]-moving)*settle[i]
      pixels[i,j] = <unsigned char>nearbyint(origin[i,j] + (color-origin[i,j])*alpha[i])


from cython cimport boundscheck, cdivision, wraparound
from libc.math cimport expf, fmaxf, hypotf, nearbyintf


cdef inline float clamp_unit(float value) noexcept nogil:
  return 0 if value < 0 else 1 if value > 1 else value


cdef inline unsigned char glow_alpha(float distance, float stroke, float spread) noexcept nogil:
  cdef float bezel = clamp_unit(-distance)
  if bezel == 0:
    return 0
  cdef float tail = fmaxf(-distance - stroke, 0) / spread
  return <unsigned char>nearbyintf(<float>(255 * 0.48) * bezel * expf(<float>-0.5 * (tail * tail)))


@boundscheck(False)
@wraparound(False)
@cdivision(True)
def fill_glow(unsigned char[:, :, ::1] pixels, const unsigned char[:, ::1] palette,
              float x0, float y0, float dx, float dy, float width, float height, float radius, float stroke):
  """Fill one large software glow tile, from the same pixel centers as the NumPy renderer."""
  cdef Py_ssize_t rows = pixels.shape[0], cols = pixels.shape[1], x, y, channel
  cdef int stop
  cdef float px, py, qy, y_color
  cdef unsigned char opacity, y_alpha
  cdef double u, mix
  if (pixels.shape[2] != 4 or palette.shape[0] != 4 or palette.shape[1] != 3 or
      not (0 <= x0 <= 1 and 0 <= y0 <= 1 and 0 < dx <= 1 and 0 < dy <= 1 and
           isfinite(width) and isfinite(height) and 0 <= radius <= width and 0 <= stroke <= height and height > 0)):
    raise ValueError("Invalid software glow tile")

  cdef float[::1] offsets = np.empty(cols, dtype=np.float32)
  cdef float[::1] x_colors = np.empty(cols, dtype=np.float32)
  cdef unsigned char[::1] x_alpha = np.empty(cols, dtype=np.uint8)
  cdef float spread = height / 48
  radius += stroke
  with nogil:
    for x in range(cols):
      px = x0 + (x + <float>0.5) * dx - <float>0.5
      offsets[x] = fabsf(px) * width - width / 2 + radius
      x_colors[x] = <float>0.74 * (px + <float>0.5)
      x_alpha[x] = glow_alpha(offsets[x] - radius, stroke, spread)
    for y in range(rows):
      py = y0 + (y + <float>0.5) * dy - <float>0.5
      qy = fabsf(py) * height - height / 2 + radius
      y_color = <float>0.26 * (py + <float>0.5)
      y_alpha = glow_alpha(qy - radius, stroke, spread)
      for x in range(cols):
        if offsets[x] > 0 and qy > 0:
          opacity = glow_alpha(hypotf(offsets[x], qy) - radius, stroke, spread)
        else:
          opacity = y_alpha if qy > offsets[x] else x_alpha[x]
        if opacity == 0:
          continue
        pixels[y, x, 3] = opacity
        u = 3 * clamp_unit(1 - (x_colors[x] + y_color))
        stop = 2 if u >= 3 else <int>u
        mix = u - stop
        for channel in range(3):
          pixels[y, x, channel] = <unsigned char>nearbyint(
            palette[stop, channel] + (palette[stop + 1, channel] - palette[stop, channel]) * mix)


cdef extern from *:
  """
  #if defined(__GNUC__) && !defined(__clang__)
  __attribute__((optimize("fp-contract=off")))
  #endif
  static inline float sp_pip_lerp(float a, float b, float fraction) {
  #ifdef __clang__
  #pragma clang fp contract(off)
  #endif
    return a * (1.0f - fraction) + b * fraction;
  }
  """
  float sp_pip_lerp(float a, float b, float fraction) noexcept nogil


@boundscheck(False)
@wraparound(False)
def sample_camera(const unsigned char[:, ::1] plane, const int[:, ::1] left, const int[:, ::1] top,
                  const int[:, ::1] right, const int[:, ::1] bottom, const float[:, ::1] xf, const float[:, ::1] yf,
                  bint chroma):
  """Compact PiP has one horizontal map for every row. Sample interleaved UV together."""
  cdef Py_ssize_t h = yf.shape[0], w = yf.shape[1], row, col, c
  cdef Py_ssize_t channels = 2 if chroma else 1
  cdef Py_ssize_t width = plane.shape[1] // channels, height = plane.shape[0]
  cdef Py_ssize_t x0, x1, y0, y1
  cdef float fx, fy, upper, lower
  cdef float[:, :, ::1] out
  if (xf.shape[0] != 1 or xf.shape[1] != w or left.shape[0] != 1 or left.shape[1] != w or
      right.shape[0] != 1 or right.shape[1] != w or top.shape[0] != h or top.shape[1] != w or
      bottom.shape[0] != h or bottom.shape[1] != w):
    raise ValueError("Invalid camera sampling map")
  pixels = np.empty((channels, h, w), dtype=np.float32)
  out = pixels
  with nogil:
    for row in range(h):
      for col in range(w):
        x0, x1 = left[0,col], right[0,col]
        y0, y1 = top[row,col], bottom[row,col]
        if not (0 <= x0 < width and 0 <= x1 < width and 0 <= y0 < height and 0 <= y1 < height):
          raise ValueError("Camera tap outside frame")
        x0 *= channels
        x1 *= channels
        fx, fy = xf[0,col], yf[row,col]
        for c in range(channels):
          upper = sp_pip_lerp(plane[y0,x0+c], plane[y0,x1+c], fx)
          lower = sp_pip_lerp(plane[y1,x0+c], plane[y1,x1+c], fx)
          out[c,row,col] = sp_pip_lerp(upper, lower, fy)
  return pixels


def sample_plane(const unsigned char[:, :] plane, const int[:, :] left, const int[:, :] top,
                 const int[:, :] right, const int[:, :] bottom, const float[:, :] xf, const float[:, :] yf):
  """Sample a PiP luma or chroma plane with cached bilinear taps."""
  cdef Py_ssize_t h = max(xf.shape[0], yf.shape[0]), w = max(xf.shape[1], yf.shape[1])
  cdef Py_ssize_t row, col, xr, yr, xc, yc
  cdef int x0, x1, y0, y1
  cdef float fx, fy, upper, lower
  cdef float[:, ::1] out
  if (left.shape[0] != xf.shape[0] or left.shape[1] != xf.shape[1] or
      right.shape[0] != xf.shape[0] or right.shape[1] != xf.shape[1] or
      top.shape[0] != yf.shape[0] or top.shape[1] != yf.shape[1] or
      bottom.shape[0] != yf.shape[0] or bottom.shape[1] != yf.shape[1] or
      xf.shape[0] not in (1, h) or yf.shape[0] not in (1, h) or
      xf.shape[1] not in (1, w) or yf.shape[1] not in (1, w)):
    raise ValueError("PiP sampling taps must broadcast to the output size")
  pixels = np.empty((h, w), dtype=np.float32)
  out = pixels
  with nogil:
    for row in range(h):
      xr = 0 if xf.shape[0] == 1 else row
      yr = 0 if yf.shape[0] == 1 else row
      for col in range(w):
        xc = 0 if xf.shape[1] == 1 else col
        yc = 0 if yf.shape[1] == 1 else col
        x0, x1 = left[xr, xc], right[xr, xc]
        y0, y1 = top[yr, yc], bottom[yr, yc]
        fx, fy = xf[xr, xc], yf[yr, yc]
        upper = sp_pip_lerp(plane[y0, x0], plane[y0, x1], fx)
        lower = sp_pip_lerp(plane[y1, x0], plane[y1, x1], fx)
        out[row, col] = sp_pip_lerp(upper, lower, fy)
  return pixels


cdef extern from *:
  """
  // The compact panel uses a uniform highlight and tightly packed rows.
  // Process four pixels together, retaining the scalar path for other layouts.
  #if defined(__AARCH64EL__) && defined(__ARM_NEON)
  #include <arm_neon.h>
  static inline float32x4_t pip_unit(float32x4_t x) {
    return vminnmq_f32(vdupq_n_f32(1), vmaxnmq_f32(vdupq_n_f32(0), x));
  }
  static inline float32x4_t pip_gamma(float32x4_t x, const float *table) {
    uint32x4_t i = vcvtnq_u32_f32(pip_unit(x) * 16384.f);
    return float32x4_t{table[i[0]], table[i[1]], table[i[2]], table[i[3]]};
  }
  #endif
  static inline bool pip_row(size_t width, const float *luma, const float *cb, const float *cr,
                             const float *shade, const float *rim, const float *opacity,
                             const float *gamma, const float *gain, float saturation, unsigned char *out) {
  #if defined(__AARCH64EL__) && defined(__ARM_NEON)
    #ifdef __clang__
    #pragma clang fp contract(off)
    #endif
    const float tint[3] = {.48f, .70f, 1.f};
    for (size_t x = 0; x < width; x += 4) {
      const auto y = vld1q_f32(luma+x) * (1.f/255);
      const auto u = vld1q_f32(cb+x) * (1.f/255) - .5f;
      const auto v = vld1q_f32(cr+x) * (1.f/255) - .5f;
      float32x4_t rgb[] = {pip_gamma(y + 1.402f*v, gamma), pip_gamma(y - .344f*u - .714f*v, gamma),
                           pip_gamma(y + 1.772f*u, gamma)};
      auto p = pip_unit((vmaxq_f32(rgb[0], vmaxq_f32(rgb[1], rgb[2])) - .95f) * 20.f);
      p = p*p*(3.f - 2.f*p);
      for (int c = 0; c < 3; ++c) rgb[c] *= (1.f-p)*gain[c] + p;
      const auto gray = (.299f*rgb[0] + .587f*rgb[1] + .114f*rgb[2]) * (1.f-saturation);
      const auto a = vld1q_f32(opacity+x)*255.f;
      const auto edge = vld1q_f32(rim+x);
      auto rgba = vshlq_n_u32(vcvtnq_u32_f32(a), 24);
      for (int c = 0; c < 3; ++c) {
        const auto value = (rgb[c]*saturation + gray)*vld1q_f32(shade+x);
        const auto color = pip_unit(value*(1.f-edge) + tint[c]*edge);
        rgba |= vshlq_u32(vcvtnq_u32_f32(a*color), vdupq_n_s32(8*c));
      }
      vst1q_u8(out+4*x, vreinterpretq_u8_u32(rgba));
    }
    return true;
  #else
    return false;
  #endif
  }
  """
  bint pip_row(size_t, const float*, const float*, const float*, const float*, const float*, const float*,
               const float*, const float*, float, unsigned char*) noexcept nogil


@boundscheck(False)
@wraparound(False)
def shade_pip(const float[:, :] luma, const float[:, :] cb, const float[:, :] cr,
              const float[:, :] shade, const float[:, :] highlight, const float[:, :] rim,
              const float[:, :] opacity, const float[::1] gamma, gain, float saturation):
  """Fuse NV12 color conversion, white balance and premultiplied PiP shading."""
  cdef Py_ssize_t h = luma.shape[0], w = luma.shape[1], y, x, c
  cdef float rgb[3]
  cdef float tint[3]
  cdef float gains[3]
  cdef float lum, u, v, preserve, gray, a, value
  cdef unsigned char[:, :, ::1] out
  # Compare each plane by name: Cython cannot put memory views in a tuple it types as a C struct.
  if (cb.shape[0] != h or cb.shape[1] != w or cr.shape[0] != h or cr.shape[1] != w or
      shade.shape[0] != h or shade.shape[1] != w or highlight.shape[0] != h or highlight.shape[1] != w or
      rim.shape[0] != h or rim.shape[1] != w or opacity.shape[0] != h or opacity.shape[1] != w):
    raise ValueError("PiP planes must have matching dimensions")
  if gamma.shape[0] != 16385:
    raise ValueError("Invalid PiP gamma table")
  tint[:] = [.48, .70, 1.]
  for c in range(3):
    gains[c] = gain[c] ** (1 / 1.28)
  pixels = np.empty((h, w, 4), dtype=np.uint8)
  out = pixels
  cdef bint packed = (w > 0 and w % 4 == 0 and h > 0 and highlight.strides[1] == 0 and
                      luma.strides[1] == cb.strides[1] == cr.strides[1] == sizeof(float) and
                      shade.strides[1] == rim.strides[1] == opacity.strides[1] == sizeof(float))
  with nogil:
    for y in range(h):
      if packed and highlight[y,0] == 0 and pip_row(w, &luma[y,0], &cb[y,0], &cr[y,0], &shade[y,0], &rim[y,0],
                                                     &opacity[y,0], &gamma[0], gains, saturation, &out[y,0,0]):
        continue
      for x in range(w):
        lum = luma[y,x] * (<float>1 / 255)
        u = cb[y,x] * (<float>1 / 255) - <float>.5
        v = cr[y,x] * (<float>1 / 255) - <float>.5
        rgb[0] = lum + <float>1.402*v
        rgb[1] = lum - <float>.344*u - <float>.714*v
        rgb[2] = lum + <float>1.772*u
        for c in range(3):
          rgb[c] = gamma[<int>nearbyintf(16384 * fminf(1, fmaxf(0, rgb[c])))]
        preserve = fminf(1, fmaxf(0, (fmaxf(rgb[0], fmaxf(rgb[1], rgb[2])) - <float>.95) * 20))
        preserve = preserve * preserve * (3 - 2 * preserve)
        for c in range(3):
          rgb[c] *= (1 - preserve) * gains[c] + preserve
        gray = (<float>.299*rgb[0] + <float>.587*rgb[1] + <float>.114*rgb[2]) * (1 - saturation)
        a = 255 * opacity[y,x]
        for c in range(3):
          value = (rgb[c]*saturation + gray)*shade[y,x] + highlight[y,x]
          value = value*(1-rim[y,x]) + tint[c]*rim[y,x]
          out[y,x,c] = <unsigned char>nearbyintf(a * fminf(1, fmaxf(0, value)))
        out[y,x,3] = <unsigned char>nearbyintf(a)
  return pixels


# ---- bird's-eye ground ribbons ---------------------------------------------------------------------
# The lane lines, road edges and road fill of the bird's-eye view (birds_eye_renderer._build_road), and the triangle
# lists the software renderer fills them with (_run_ground). Each step repeats its NumPy original operation for
# operation in double precision (bem.line_rows, bem.ribbon_sides, bem.taper, bem.alpha_groups, _faded_strips,
# _ground_screen), so the native and NumPy paths give the same ops.

from libc.math cimport NAN, ceil, floor, sqrt
from libc.stdlib cimport free, malloc

cdef double GROUND_NEAR_DEPTH = 0.5
cdef Py_ssize_t SPARE_ROWS = 64  # room past the grid's rows for a soft end's rows (at most 12 m / step)


cdef inline double np_interp(double x, const double* xp, const double* fp, Py_ssize_t n) noexcept nogil:
  """np.interp for one x over n >= 1 increasing xp."""
  cdef Py_ssize_t lo, hi, mid
  cdef double slope, value
  if x > xp[n - 1]:
    return fp[n - 1]
  if x < xp[0]:
    return fp[0]
  if x == xp[n - 1]:
    return fp[n - 1]
  lo, hi = 0, n - 1
  while hi - lo > 1:
    mid = (lo + hi) >> 1
    if xp[mid] <= x:
      lo = mid
    else:
      hi = mid
  if xp[lo] == x:
    return fp[lo]
  slope = (fp[lo + 1] - fp[lo]) / (xp[lo + 1] - xp[lo])
  value = slope * (x - xp[lo]) + fp[lo]
  if value != value:
    value = slope * (x - xp[lo + 1]) + fp[lo + 1]
    if value != value and fp[lo] == fp[lo + 1]:
      value = fp[lo]
  return value


cdef inline bint on_grid(double x, const double* grid, Py_ssize_t n) noexcept nogil:
  """x is one of the grid's rows exactly."""
  cdef Py_ssize_t lo = 0, hi = n - 1, mid
  if x < grid[0] or x > grid[n - 1]:
    return False
  while hi - lo > 1:
    mid = (lo + hi) >> 1
    if grid[mid] <= x:
      lo = mid
    else:
      hi = mid
  return grid[lo] == x or grid[hi] == x


cdef struct Rows:
  Py_ssize_t rows, runs
  double* xs
  double* lx
  double* ly
  double* rx
  double* ry
  unsigned char* keep
  Py_ssize_t* run_lo
  Py_ssize_t* run_hi
  double* run_alpha


cdef Py_ssize_t ribbon_rows(Rows* o, const double* grid, Py_ssize_t G, const double* a, const double* b, bint pair,
                            double end, double start, double step, double top, double width, double min_px,
                            double depth_x, double depth_c, double focal, double alpha, double alpha_step, bint thin,
                            double* scratch) noexcept nogil:
  """One ribbon's rows, sides and strips into o (sized for G + SPARE_ROWS rows); returns the rows kept, 0 for none.
  pair: a and b are its two sides (the road fill); otherwise a is a centreline, widened to max(width, min_px pixels of
  the reference view) about its tangent. scratch holds 8 * (G + SPARE_ROWS) doubles; o's arrays of run ends and keep
  flags are twice that many entries long, the second halves scratch too."""
  cdef Py_ssize_t n_ok = 0, n_b = 0, i, k, r, rows, fades, g, groups = 0, s, e, lo, runs = 0, kept
  cdef double first, fade, stop, delta, d, half, tx, ty, norm, low, high, prev
  cdef bint has_fwd, has_bwd
  cdef Py_ssize_t R = G + SPARE_ROWS
  cdef double* gx = scratch
  cdef double* gy = scratch + R
  cdef double* bx = scratch + 2 * R
  cdef double* by = scratch + 3 * R
  cdef double* okf = scratch + 4 * R
  cdef double* ya = scratch + 5 * R
  cdef double* taper = scratch + 6 * R
  cdef double* group = scratch + 7 * R  # each group's alpha
  cdef Py_ssize_t* group_s = <Py_ssize_t*>o.run_lo + R  # spare halves of the run arrays (sized 2 R)
  cdef Py_ssize_t* group_e = <Py_ssize_t*>o.run_hi + R
  cdef unsigned char* valid = o.keep + R
  o.rows = o.runs = 0
  # bem.line_rows: the rows that are finite (for the road fill, where both sides are)
  for i in range(G):
    okf[i] = 1.0 if (isfinite(a[i]) and (not pair or isfinite(b[i]))) else 0.0
    if okf[i] > 0:
      gx[n_ok] = grid[i]
      gy[n_ok] = a[i]
      n_ok += 1
    if pair and isfinite(b[i]):
      bx[n_b] = grid[i]
      by[n_b] = b[i]
      n_b += 1
  if n_ok < 2:
    return 0
  end = min(end, gx[n_ok - 1])
  first = gx[0]
  if end - first < 1e-3:
    return 0
  if end >= grid[G - 1] - 1e-6:
    fade = 0.0
  else:  # bem.end_fade_length
    d = end - max(start, first)
    fade = max(0.0, min(min(max(0.25 * d, 4.0), 12.0), d))
  if end - fade >= top:
    fade = 0.0
  rows = 0
  stop = end - fade
  for i in range(G):
    if grid[i] >= first and grid[i] < stop:
      o.xs[rows] = grid[i]
      rows += 1
  # np.arange(end - fade, end, step): its length, and its values as NumPy fills them
  fades = <Py_ssize_t>ceil((end - stop) / step)
  if fades > R - rows - 1:
    fades = R - rows - 1
  delta = (stop + step) - stop
  for k in range(fades):
    o.xs[rows] = stop if k == 0 else (stop + step if k == 1 else stop + k * delta)
    rows += 1
  o.xs[rows] = end
  rows += 1
  for r in range(rows):
    ya[r] = np_interp(o.xs[r], gx, gy, n_ok)
    valid[r] = np_interp(o.xs[r], grid, okf, G) > 0.999
    if pair:
      o.lx[r], o.ly[r], o.rx[r] = o.xs[r], ya[r], o.xs[r]
      o.ry[r] = np_interp(o.xs[r], bx, by, n_b) if n_b >= 2 else NAN
      valid[r] = valid[r] and isfinite(o.ry[r])
  if not pair:  # bem.ribbon_sides over the centreline (xs, ya)
    for r in range(rows):
      half = max(width, min_px * max(depth_x * o.xs[r] + depth_c, GROUND_NEAR_DEPTH) / focal) / 2
      has_fwd = r + 1 < rows and valid[r + 1] and valid[r]
      has_bwd = r > 0 and valid[r] and valid[r - 1]
      if has_fwd and has_bwd:
        tx = ((o.xs[r + 1] - o.xs[r]) + (o.xs[r] - o.xs[r - 1])) / 2
        ty = ((ya[r + 1] - ya[r]) + (ya[r] - ya[r - 1])) / 2
      elif has_fwd:
        tx, ty = o.xs[r + 1] - o.xs[r], ya[r + 1] - ya[r]
      elif r > 0:
        tx, ty = o.xs[r] - o.xs[r - 1], ya[r] - ya[r - 1]
      else:
        tx, ty = 0.0, 0.0
      norm = sqrt(tx * tx + ty * ty)
      if norm < 1e-6:
        norm = 1.0
      half = half / norm
      o.lx[r], o.ly[r] = o.xs[r] + ty * half, ya[r] + -tx * half
      o.rx[r], o.ry[r] = o.xs[r] - ty * half, ya[r] - -tx * half
  # bem.taper, then bem.alpha_groups: segments binned by alpha_step, each group at the middle of its range
  for r in range(rows):
    if fade <= 1e-6:
      taper[r] = 1.0 if o.xs[r] <= end else 0.0
    else:
      taper[r] = min(max((end - o.xs[r]) / fade, 0.0), 1.0)
  for i in range(rows - 1):
    d = (taper[i] + taper[i + 1]) / 2
    if i == 0 or floor(d / alpha_step) != floor(prev / alpha_step):
      group_s[groups] = i
      groups += 1
    prev = d
  for g in range(groups):
    s = group_s[g]
    e = group_s[g + 1] if g + 1 < groups else rows - 1
    low = high = (taper[s] + taper[s + 1]) / 2
    for i in range(s, e):
      d = (taper[i] + taper[i + 1]) / 2
      low = min(low, d)
      high = max(high, d)
    group[g] = (low + high) / 2
    group_e[g] = e + 1
  # _faded_strips: each group's rows split at gaps; runs of two rows or more
  for g in range(groups):
    if group[g] * alpha < 1.0:
      continue
    i, e = group_s[g], group_e[g]
    while i < e:
      if not valid[i]:
        i += 1
        continue
      lo = i
      while i < e and valid[i]:
        i += 1
      if i - lo >= 2:
        o.run_lo[runs], o.run_hi[runs], o.run_alpha[runs] = lo, i, group[g] * alpha
        runs += 1
  o.rows, o.runs = rows, runs
  if not runs:
    return 0
  # Inside one strip, a soft end's rows between two grid rows lie on the straight chord between them: they add
  # triangles but no shape, so with thin only grid rows and the rows a strip starts or ends on are kept.
  kept = 0
  for r in range(rows):
    o.keep[r] = (not thin) or on_grid(o.xs[r], grid, G)
  for k in range(runs):
    o.keep[o.run_lo[k]] = o.keep[o.run_hi[k] - 1] = 1
  for r in range(rows):
    kept += o.keep[r]
  return kept


@boundscheck(False)
@wraparound(False)
def ribbon_strips(grid, ribbons, double start, double step, double top, double depth_x, double depth_c, double focal,
                  double alpha_step, bint thin):
  """The strips of a list of ribbons on the bird's-eye grid, in order: ribbons are (a, b, end, width, min_px, alpha),
  with b None for a centreline a widened to max(width, min_px pixels) (a lane line or road edge), or the road fill's
  two sides a and b (width and min_px unused). Pixels are measured on the reference view: depth_x * x + depth_c is
  the ground's depth at x, focal its focal length.

  Returns (points (P, 2) float32 in meters: every ribbon's [L0, R0, L1, R1, ..] rows one after another; and per strip
  its ribbon, first point, point count and alpha)."""
  cdef const double[::1] g = np.ascontiguousarray(grid, dtype=np.float64)
  cdef Py_ssize_t G = g.shape[0], R = G + SPARE_ROWS, n = len(ribbons), item, r, k, kept, total = 0, strips = 0, at
  cdef const double[::1] sa
  cdef const double[::1] sb
  cdef Rows o
  if G < 2:
    raise ValueError("The grid needs two rows")
  cdef double* scratch = <double*>malloc(sizeof(double) * (14 * R))
  cdef unsigned char* keep = <unsigned char*>malloc(2 * R)
  cdef Py_ssize_t* lo = <Py_ssize_t*>malloc(sizeof(Py_ssize_t) * 2 * R)
  cdef Py_ssize_t* hi = <Py_ssize_t*>malloc(sizeof(Py_ssize_t) * 2 * R)
  cdef Py_ssize_t* pos = <Py_ssize_t*>malloc(sizeof(Py_ssize_t) * R)
  pieces, items, firsts, counts, alphas = [], [], [], [], []
  cdef float[:, ::1] out
  try:
    if scratch == NULL or keep == NULL or lo == NULL or hi == NULL or pos == NULL:
      raise MemoryError()
    o.xs, o.lx, o.ly, o.rx, o.ry = scratch + 8 * R, scratch + 9 * R, scratch + 10 * R, scratch + 11 * R, scratch + 12 * R
    o.keep, o.run_lo, o.run_hi, o.run_alpha = keep, lo, hi, scratch + 13 * R
    for item in range(n):
      a, b, end, width, min_px, alpha = ribbons[item]
      sa = np.ascontiguousarray(a, dtype=np.float64)
      sb = sa if b is None else np.ascontiguousarray(b, dtype=np.float64)
      if sa.shape[0] != G or sb.shape[0] != G:
        raise ValueError("Ribbon sides must be sampled on the grid")
      kept = ribbon_rows(&o, &g[0], G, &sa[0], &sb[0], b is not None, end, start, step, top, width, min_px, depth_x,
                         depth_c, focal, alpha, alpha_step, thin, scratch)
      if not kept:
        continue
      points = np.empty((2 * kept, 2), dtype=np.float32)
      out = points
      k = 0
      for r in range(o.rows):
        pos[r] = k
        if o.keep[r]:
          out[2 * k, 0], out[2 * k, 1] = <float>o.lx[r], <float>o.ly[r]
          out[2 * k + 1, 0], out[2 * k + 1, 1] = <float>o.rx[r], <float>o.ry[r]
          k += 1
      for r in range(o.runs):
        at = pos[o.run_lo[r]]
        items.append(item)
        firsts.append(total + 2 * at)
        counts.append(2 * (pos[o.run_hi[r] - 1] - at + 1))
        alphas.append(o.run_alpha[r])
      pieces.append(points)
      total += 2 * kept
  finally:
    free(scratch)
    free(keep)
    free(lo)
    free(hi)
    free(pos)
  points = np.concatenate(pieces) if pieces else np.empty((0, 2), dtype=np.float32)
  return (points, np.asarray(items, dtype=np.intp), np.asarray(firsts, dtype=np.intp), np.asarray(counts, dtype=np.intp),
          np.asarray(alphas, dtype=np.float64))


@boundscheck(False)
@wraparound(False)
def ground_triangles(const float[:, ::1] world, const double[:, ::1] matrix, const Py_ssize_t[::1] starts,
                     const Py_ssize_t[::1] counts, const unsigned char[::1] strips, const unsigned int[::1] colors):
  """The software renderer's ground triangles (_run_ground): ground points (N, 2) in meters through a camera matrix
  (4x4, as view.matrix) to pixels, clamped at the near plane, and each strip or fan (its first point and point count
  among them) as a triangle list with its packed ABGR on every vertex. Returns (points (M, 2) float32, colors (M,)
  uint32, ends (ops,): where each op's vertices end)."""
  cdef Py_ssize_t n = world.shape[0], ops = starts.shape[0], i, t, v = 0, total = 0, start, count, a, b, c
  cdef double m00, m01, m03, m10, m11, m13, m30, m31, m33, x, y, z
  if matrix.shape[0] != 4 or matrix.shape[1] != 4 or counts.shape[0] != ops or strips.shape[0] != ops or colors.shape[0] != ops:
    raise ValueError("Ground ops must match")
  for i in range(ops):
    if starts[i] < 0 or counts[i] < 0 or starts[i] + counts[i] > n:
      raise ValueError("Ground op outside its points")
    if counts[i] >= 3:
      total += 3 * (counts[i] - 2)
  m00, m01, m03 = matrix[0, 0], matrix[0, 1], matrix[0, 3]
  m10, m11, m13 = matrix[1, 0], matrix[1, 1], matrix[1, 3]
  m30, m31, m33 = matrix[3, 0], matrix[3, 1], matrix[3, 3]
  pixels_array = np.empty((n, 2), dtype=np.float64)
  points_array = np.empty((total, 2), dtype=np.float32)
  colors_array = np.empty(total, dtype=np.uint32)
  ends_array = np.empty(ops, dtype=np.intp)
  cdef double[:, ::1] pixels = pixels_array
  cdef float[:, ::1] out = points_array
  cdef unsigned int[::1] out_colors = colors_array
  cdef Py_ssize_t[::1] ends = ends_array
  with nogil:
    for i in range(n):
      x, y = world[i, 0], world[i, 1]
      z = x * m30 + y * m31 + m33
      if z < GROUND_NEAR_DEPTH:
        z = GROUND_NEAR_DEPTH
      pixels[i, 0] = (x * m00 + y * m01 + m03) / z
      pixels[i, 1] = (x * m10 + y * m11 + m13) / z
    for i in range(ops):
      start, count = starts[i], counts[i]
      for t in range(count - 2 if count >= 3 else 0):
        if strips[i]:
          a, b, c = start + t, start + t + 1, start + t + 2
        else:
          a, b, c = start, start + t + 1, start + t + 2
        out[v, 0], out[v, 1] = <float>pixels[a, 0], <float>pixels[a, 1]
        out[v + 1, 0], out[v + 1, 1] = <float>pixels[b, 0], <float>pixels[b, 1]
        out[v + 2, 0], out[v + 2, 1] = <float>pixels[c, 0], <float>pixels[c, 1]
        out_colors[v] = out_colors[v + 1] = out_colors[v + 2] = colors[i]
        v += 3
      ends[i] = v
  return points_array, colors_array, ends_array


# ---- bird's-eye map tiles ----------------------------------------------------------------------
# A map tile's road ribbons for the software renderer (birds_eye_renderer._map_tiles_cpu), in the NumPy path's order
# and arithmetic (to_car, _ground_screen, _on_screen): which cells are in view, then the triangles of those cells
# through the camera, those wholly past one edge of the ground pass's scissor left out, with each one's color.

from libc.math cimport cos, fabs, fmin, sin


@boundscheck(False)
@wraparound(False)
def map_cells_shown(const double[:, ::1] centres, const double[::1] radii, car, double x_max, double behind):
  """Which of a tile's cells (centre, radius) are in view, as _map_tiles_cpu decides; car: the tile's to_car
  transform as (m00, m01, m03, m10, m11, m13). Returns a bool array, or None when none is."""
  cdef Py_ssize_t cells = centres.shape[0], i
  cdef double c00, c01, c03, c10, c11, c13, x, y, reach, wide = behind + x_max * 0.9
  cdef bint any_shown = False
  if radii.shape[0] != cells or centres.shape[1] != 2:
    raise ValueError("Map cells must match")
  c00, c01, c03, c10, c11, c13 = car
  shown_array = np.empty(cells, dtype=np.bool_)
  cdef unsigned char[::1] shown = shown_array.view(np.uint8)
  with nogil:
    for i in range(cells):
      x = centres[i, 0] * c00 + centres[i, 1] * c01 + c03
      y = centres[i, 0] * c10 + centres[i, 1] * c11 + c13
      reach = radii[i]
      shown[i] = (x > -behind - reach) and (x < x_max + reach) and (fabs(y) < wide + reach)
      any_shown = any_shown or shown[i]
  return shown_array if any_shown else None


@boundscheck(False)
@wraparound(False)
def map_tile_triangles(const float[:, ::1] vertices, const Py_ssize_t[::1] index, const short[::1] key,
                       const double[:, ::1] matrix, clip, const unsigned int[::1] palette, const unsigned char[::1] deck,
                       const unsigned int[::1] deck_palette):
  """The triangle list of a tile's cells in view (index: rows of vertices, three per triangle; key: the color of
  each entry) through a camera matrix (4x4, as _ground_screen takes it), less the triangles wholly past one edge of
  clip (left, top, right, bottom). Triangles of a key with deck set go to the second list, colored from deck_palette.
  Returns (points (M, 2) float32, colors (M,) uint32, deck points, deck colors)."""
  cdef Py_ssize_t n = vertices.shape[0], entries = index.shape[0], keys = palette.shape[0]
  cdef Py_ssize_t i, j, t, a, fills = 0, decks = 0
  cdef double x, y, z, left, top, right, bottom
  cdef double m00, m01, m03, m10, m11, m13, m30, m31, m33
  cdef unsigned char code, all_codes
  cdef short k
  if vertices.shape[1] != 2 or key.shape[0] != entries or entries % 3 or matrix.shape[0] != 4 or \
     matrix.shape[1] != 4 or deck.shape[0] != keys or deck_palette.shape[0] != keys:
    raise ValueError("Map tile arrays must match")
  for i in range(entries):
    if index[i] < 0 or index[i] >= n or key[i] < 0 or key[i] >= keys:
      raise ValueError("Map tile triangle outside its tile")
  left, top, right, bottom = clip
  m00, m01, m03 = matrix[0, 0], matrix[0, 1], matrix[0, 3]
  m10, m11, m13 = matrix[1, 0], matrix[1, 1], matrix[1, 3]
  m30, m31, m33 = matrix[3, 0], matrix[3, 1], matrix[3, 3]
  pixels_array = np.empty((n, 2), dtype=np.float64)
  codes_array = np.empty(n, dtype=np.uint8)
  points_array = np.empty((entries, 2), dtype=np.float32)
  colors_array = np.empty(entries, dtype=np.uint32)
  deck_points_array = np.empty((entries, 2), dtype=np.float32)
  deck_colors_array = np.empty(entries, dtype=np.uint32)
  cdef double[:, ::1] px = pixels_array
  cdef unsigned char[::1] codes = codes_array
  cdef float[:, ::1] out = points_array
  cdef unsigned int[::1] out_colors = colors_array
  cdef float[:, ::1] deck_out = deck_points_array
  cdef unsigned int[::1] deck_colors = deck_colors_array
  with nogil:
    for i in range(n):
      x, y = vertices[i, 0], vertices[i, 1]
      z = x * m30 + y * m31 + m33
      if z < GROUND_NEAR_DEPTH:
        z = GROUND_NEAR_DEPTH
      px[i, 0] = (x * m00 + y * m01 + m03) / z
      px[i, 1] = (x * m10 + y * m11 + m13) / z
      code = 0
      if px[i, 0] < left:
        code |= 1
      if px[i, 0] > right:
        code |= 2
      if px[i, 1] < top:
        code |= 4
      if px[i, 1] > bottom:
        code |= 8
      codes[i] = code
    for t in range(0, entries, 3):
      all_codes = codes[index[t]] & codes[index[t + 1]] & codes[index[t + 2]]
      if all_codes:
        continue
      for j in range(3):
        a = index[t + j]
        k = key[t + j]
        if deck[k]:
          deck_out[decks, 0], deck_out[decks, 1] = <float>px[a, 0], <float>px[a, 1]
          deck_colors[decks] = deck_palette[k]
          decks += 1
        else:
          out[fills, 0], out[fills, 1] = <float>px[a, 0], <float>px[a, 1]
          out_colors[fills] = palette[k]
          fills += 1
  return points_array[:fills], colors_array[:fills], deck_points_array[:decks], deck_colors_array[:decks]


def resample(xs, ys, grid, bint extend_back):
  """birds_eye_math.resample_line in one pass, with np.interp's arithmetic, so the result is bit-identical."""
  cdef const double[::1] gx = np.ascontiguousarray(grid, dtype=np.float64)
  cdef const double[::1] ax = np.ascontiguousarray(xs, dtype=np.float64)
  cdef const double[::1] ay = np.ascontiguousarray(ys, dtype=np.float64)
  cdef Py_ssize_t n = min(ax.shape[0], ay.shape[0]), g = gx.shape[0], i, m = 0, k = 0, lo, hi, mid
  out_array = np.full(g, np.nan)
  cdef double[::1] out = out_array
  if n < 2:
    return out_array
  px_array, py_array = np.empty(n), np.empty(n)
  cdef double[::1] px = px_array, py = py_array
  cdef double top = 0, previous = 0, x, slope, value
  for i in range(n):  # finite points only, x made non-decreasing
    if isfinite(ax[i]) and isfinite(ay[i]):
      x = ax[i]
      if m and x < top:
        x = top
      top = x
      px[m], py[m] = x, ay[i]
      m += 1
  if m < 2:
    return out_array
  for i in range(m):  # drop points within 1e-4 of the one before (before dropping)
    if i == 0 or px[i] - previous > 1e-4:
      previous = px[i]
      px[k], py[k] = px[i], py[i]
      k += 1
    else:
      previous = px[i]
  if k < 2:
    return out_array
  for i in range(g):
    x = gx[i]
    if x < px[0]:
      if extend_back:
        out[i] = py[0]
      continue
    if not (x <= px[k - 1]):
      continue
    if x == px[k - 1]:
      out[i] = py[k - 1]
      continue
    lo, hi = 0, k - 1  # px[lo] <= x < px[hi]
    while hi - lo > 1:
      mid = (lo + hi) >> 1
      if px[mid] <= x:
        lo = mid
      else:
        hi = mid
    if px[lo] == x:
      out[i] = py[lo]
      continue
    slope = (py[lo + 1] - py[lo]) / (px[lo + 1] - px[lo])
    value = slope * (x - px[lo]) + py[lo]
    if value != value:
      value = slope * (x - px[lo + 1]) + py[lo + 1]
      if value != value and py[lo] == py[lo + 1]:
        value = py[lo]
    out[i] = value
  return out_array


def cars(const double[:, ::1] matrix, const double[::1] position, const double[:, ::1] poses, const double[:, ::1] vertices,
         const double[:, ::1] normals, const double[::1] offsets, const long[::1] parts, const long[::1] starts,
         const double[:, :, ::1] rgb, const double[:, ::1] alpha, const double[::1] light, double ambient, double diffuse,
         double near, long light_part):
  """BirdsEyeRenderer._cars for the software renderer in one pass: every car's mesh through the camera, its faces that
  look toward the camera flat-shaded by the light, and those faces fan-triangulated in painter order.

  Returns the vertices in pixels (C, V, 2) and, per car, (points (3T, 2) float32, packed ABGR (3T,)) or None when
  no face of it is drawn."""
  cdef Py_ssize_t count = poses.shape[0], nv = vertices.shape[0], nf = normals.shape[0], c, v, f, j, i, t, n, total
  cdef double cs, sn, x, y, px, py, pz, dx, dy, cam0, cam1, cam2, l0, l1, l2, shade, k, a
  cdef double ax[3][3]
  cdef double tr[3]
  cdef double P[3][4]
  cdef int rows[3]
  rows[0], rows[1], rows[2] = 0, 1, 3
  for j in range(3):
    for i in range(4):
      P[j][i] = matrix[rows[j], i]
  screen_array = np.empty((count, nv, 2), dtype=np.float32)
  cdef float[:, :, ::1] screen = screen_array
  drawn_array = np.zeros(nf, dtype=np.uint8)
  color_array = np.zeros(nf, dtype=np.uint32)
  cdef unsigned char[::1] drawn = drawn_array
  cdef unsigned int[::1] color = color_array
  cdef unsigned int r, g, b, aa
  cdef long part
  cdef bint anydrawn
  out = []
  for c in range(count):
    x, y = poses[c, 0], poses[c, 1]
    cs, sn = cos(poses[c, 2]), sin(poses[c, 2])
    for j in range(3):
      ax[0][j] = cs * P[j][0] + sn * P[j][1]
      ax[1][j] = cs * P[j][1] - sn * P[j][0]
      ax[2][j] = P[j][2]
      tr[j] = (x * P[j][0] + y * P[j][1]) + P[j][3]
    for v in range(nv):
      px = (vertices[v, 0] * ax[0][0] + vertices[v, 1] * ax[1][0] + vertices[v, 2] * ax[2][0]) + tr[0]
      py = (vertices[v, 0] * ax[0][1] + vertices[v, 1] * ax[1][1] + vertices[v, 2] * ax[2][1]) + tr[1]
      pz = (vertices[v, 0] * ax[0][2] + vertices[v, 1] * ax[1][2] + vertices[v, 2] * ax[2][2]) + tr[2]
      if pz < near:
        pz = near
      screen[c, v, 0] = <float>(px / pz)
      screen[c, v, 1] = <float>(py / pz)
    dx, dy = position[0] - x, position[1] - y
    cam0, cam1, cam2 = cs * dx + sn * dy, cs * dy - sn * dx, position[2]
    l0, l1, l2 = cs * light[0] + sn * light[1], cs * light[1] - sn * light[0], light[2]
    total = 0
    anydrawn = False
    for f in range(nf):
      part = parts[f]
      a = alpha[c, part]
      drawn[f] = (cam0 * normals[f, 0] + cam1 * normals[f, 1] + cam2 * normals[f, 2]) > offsets[f] and a > 0
      if not drawn[f]:
        continue
      anydrawn = True
      if part == light_part:
        k = 1.0
      else:
        shade = l0 * normals[f, 0] + l1 * normals[f, 1] + l2 * normals[f, 2]
        k = nearbyint((ambient + diffuse * (shade if shade > 0 else 0.0)) * 64) / 64
      r = <unsigned int>fmin(255.0, rgb[c, part, 0] * k)
      g = <unsigned int>fmin(255.0, rgb[c, part, 1] * k)
      b = <unsigned int>fmin(255.0, rgb[c, part, 2] * k)
      a = nearbyint(a)
      aa = <unsigned int>(0 if a < 0 else (255 if a > 255 else a))
      color[f] = (aa << 24) | (b << 16) | (g << 8) | r
      n = starts[f + 1] - starts[f] - 2
      if n > 0:
        total += n
    if not anydrawn:
      out.append(None)
      continue
    points_array = np.empty((3 * total, 2), dtype=np.float32)
    colors_array = np.empty(3 * total, dtype=np.uint32)
    _car_fans(screen[c], starts, drawn, color, points_array, colors_array)
    out.append((points_array, colors_array))
  return screen_array, out


cdef void _car_fans(const float[:, ::1] screen, const long[::1] starts, const unsigned char[::1] drawn,
                    const unsigned int[::1] color, float[:, ::1] points, unsigned int[::1] colors) noexcept:
  cdef Py_ssize_t f, i, first, w = 0, k
  cdef Py_ssize_t corner[3]
  for f in range(starts.shape[0] - 1):
    if not drawn[f]:
      continue
    first = starts[f]
    for i in range(starts[f + 1] - first - 2):
      corner[0], corner[1], corner[2] = first, first + i + 1, first + i + 2
      for k in range(3):
        points[w, 0], points[w, 1] = screen[corner[k], 0], screen[corner[k], 1]
        colors[w] = color[f]
        w += 1


def slope_profile(grid, ys):
  """birds_eye_math.slope_profile in one pass: (distances, dy/dx) of the finite points, or None with fewer than two.
  The same arithmetic as birds_eye_math.gradient, term for term, so the result is bit-identical."""
  cdef const double[::1] g = np.ascontiguousarray(grid, dtype=np.float64)
  cdef const double[::1] y = np.ascontiguousarray(ys, dtype=np.float64)
  cdef Py_ssize_t n = min(g.shape[0], y.shape[0]), i, m = 0
  for i in range(n):
    if isfinite(y[i]):
      m += 1
  if m < 2:
    return None
  gx_array, gy_array, out_array = np.empty(m), np.empty(m), np.empty(m)
  cdef double[::1] gx = gx_array, gy = gy_array, out = out_array
  cdef double a, b
  m = 0
  for i in range(n):
    if isfinite(y[i]):
      gx[m], gy[m] = g[i], y[i]
      m += 1
  out[0] = (gy[1] - gy[0]) / (gx[1] - gx[0])
  out[m - 1] = (gy[m - 1] - gy[m - 2]) / (gx[m - 1] - gx[m - 2])
  for i in range(1, m - 1):
    a, b = gx[i] - gx[i - 1], gx[i + 1] - gx[i]
    out[i] = (a * a * gy[i + 1] + (b * b - a * a) * gy[i] - b * b * gy[i - 1]) / (a * b * (a + b))
  return gx_array, out_array


def path_geometry(grid, path, double x0, double end, double width, double min_px, double depth_x, double depth_c,
                  double focal, double near):
  """BirdsEyeRenderer._build_path's rows and sides for a path with a hard cut (no soft end), term for term:
  (xs, ys, left (N, 2), right (N, 2)) of the first finite run from x0 to end, cut exactly at end between grid rows,
  widened to max(width, min_px pixels); None when that run has fewer than two rows."""
  cdef const double[::1] g = np.ascontiguousarray(grid, dtype=np.float64)
  cdef const double[::1] p = np.ascontiguousarray(path, dtype=np.float64)
  cdef Py_ssize_t G = min(g.shape[0], p.shape[0]), lo = -1, hi, i, n
  cdef double slope, value, tx, ty, fx, fy, bx, by, norm, half, depth
  for i in range(G):
    if isfinite(p[i]) and g[i] >= x0 and g[i] <= end:
      lo = i
      break
  if lo < 0:
    return None
  hi = lo
  while hi < G and isfinite(p[hi]) and g[hi] >= x0 and g[hi] <= end:
    hi += 1
  n = hi - lo
  cut = hi < G and isfinite(p[hi]) and end > g[hi - 1] + 0.05
  if n + cut < 2:
    return None
  xs_array, ys_array = np.empty(n + cut), np.empty(n + cut)
  cdef double[::1] xs = xs_array, ys = ys_array
  for i in range(n):
    xs[i], ys[i] = g[lo + i], p[lo + i]
  if cut:  # np.interp(end, grid[hi - 1:hi + 1], path[hi - 1:hi + 1])
    xs[n] = end
    if end >= g[hi]:
      value = p[hi]
    elif end == g[hi - 1]:
      value = p[hi - 1]
    else:
      slope = (p[hi] - p[hi - 1]) / (g[hi] - g[hi - 1])
      value = slope * (end - g[hi - 1]) + p[hi - 1]
      if value != value:
        value = slope * (end - g[hi]) + p[hi]
        if value != value and p[hi - 1] == p[hi]:
          value = p[hi - 1]
    ys[n] = value
    n += 1
  left_array, right_array = np.empty((n, 2)), np.empty((n, 2))
  cdef double[:, ::1] left = left_array, right = right_array
  for i in range(n):
    if i + 1 < n:
      fx, fy = xs[i + 1] - xs[i], ys[i + 1] - ys[i]
    if i > 0:
      bx, by = xs[i] - xs[i - 1], ys[i] - ys[i - 1]
    if 0 < i < n - 1:
      tx, ty = (fx + bx) / 2, (fy + by) / 2
    elif i == 0:
      tx, ty = fx, fy
    else:
      tx, ty = bx, by
    norm = sqrt(tx * tx + ty * ty)
    if norm < 1e-6:
      norm = 1.0
    depth = depth_x * xs[i] + depth_c
    if depth < near:
      depth = near
    half = min_px * (depth / focal)
    if half < width:
      half = width
    half = half / 2 / norm
    left[i, 0], left[i, 1] = xs[i] + ty * half, ys[i] + -tx * half
    right[i, 0], right[i, 1] = xs[i] - ty * half, ys[i] - -tx * half
  return xs_array, ys_array, left_array, right_array


def smooth(previous, current, double alpha):
  """birds_eye_math.smooth for same-shaped 1-D float64 rows: previous + (current - previous) * alpha, and current
  wherever either is not finite. Bit-identical to the NumPy form."""
  cdef const double[::1] p = np.ascontiguousarray(previous, dtype=np.float64)
  cdef const double[::1] c = np.ascontiguousarray(current, dtype=np.float64)
  cdef Py_ssize_t i, n = c.shape[0]
  out_array = np.empty(n)
  cdef double[::1] out = out_array
  for i in range(n):
    if isfinite(p[i]) and isfinite(c[i]):
      out[i] = p[i] + (c[i] - p[i]) * alpha
    else:
      out[i] = c[i]
  return out_array


from libc.math cimport atan, fma


def lateral_at(grid, ys, double x, double default):
  """birds_eye_math.lateral_at: np.interp of ys's finite rows at x, or default outside them (or with fewer than two)."""
  cdef const double[::1] g = np.ascontiguousarray(grid, dtype=np.float64)
  cdef const double[::1] y = np.ascontiguousarray(ys, dtype=np.float64)
  cdef Py_ssize_t n = y.shape[0], m = 0, i
  if g.shape[0] != n:
    raise ValueError("grid and ys differ in length")
  cdef double* buffer = <double*>malloc(sizeof(double) * 2 * n + 1)
  if buffer == NULL:
    raise MemoryError()
  cdef double value = default
  try:
    for i in range(n):
      if isfinite(y[i]):
        buffer[m], buffer[n + m] = g[i], y[i]
        m += 1
    if m >= 2 and not (x < buffer[0] or x > buffer[m - 1]):
      value = np_interp(x, buffer, buffer + n, m)
  finally:
    free(buffer)
  return value


def to_car(points, double north, double east, double bearing, double lateral, double turn):
  """birds_eye_map.to_car: p @ R.T + t with pose_matrix's R and t. Each row is in the fused multiply-add order of the
  comma's NumPy matmul, so the result is bit-identical there."""
  p_array = np.ascontiguousarray(points, dtype=np.float64)
  cdef const double[:, ::1] p = p_array.reshape(-1, 2)
  cdef double theta = turn - bearing, c = cos(theta), s = sin(theta)
  cdef double tx = -(c * north - s * east), ty = -(s * north + c * east) + lateral, ns = -s
  cdef Py_ssize_t i, n = p.shape[0]
  out_array = np.empty((n, 2))
  cdef double[:, ::1] out = out_array
  for i in range(n):
    out[i, 0] = fma(p[i, 1], ns, p[i, 0] * c) + tx
    out[i, 1] = fma(p[i, 1], c, p[i, 0] * s) + ty
  return out_array.reshape(p_array.shape)


def road_at(segments, double x, double max_y, double max_angle, oneway):
  """birds_eye_map.road_at with index: (y, heading, segment index) of the nearest roughly forward car-frame segment
  crossing x, or None. oneway (parallel to segments, or None) keeps a one-way segment only when it runs forward."""
  cdef const double[:, :, ::1] seg = np.ascontiguousarray(segments, dtype=np.float64)
  cdef Py_ssize_t i, n = seg.shape[0], best = -1
  cdef const unsigned char[::1] one
  cdef bint check = oneway is not None and len(oneway) == n
  if check:
    one = np.ascontiguousarray(oneway, dtype=np.bool_).view(np.uint8)
  cdef double dx, dy, t, y, angle, best_y = 0, best_angle = 0
  for i in range(n):
    dx, dy = seg[i, 1, 0] - seg[i, 0, 0], seg[i, 1, 1] - seg[i, 0, 1]
    if not fabs(dx) > 1e-6:
      continue
    t = (x - seg[i, 0, 0]) / dx
    y = seg[i, 0, 1] + t * dy
    angle = atan(dy / dx)
    if not (t >= 0 and t <= 1 and fabs(y) < max_y and fabs(angle) < max_angle):
      continue
    if check and one[i] and not dx > 0:
      continue
    if best < 0 or fabs(y) < fabs(best_y):
      best, best_y, best_angle = i, y, angle
  if best < 0:
    return None
  return best_y, best_angle, best
