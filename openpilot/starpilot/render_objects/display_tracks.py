"""Steady detected cars on screen: one body per physical car, facing the way it moves, without blinking.

The tracker and pose rules propose (alpha, (x, y, heading)) for each track every frame. Proposals are noisy: range noise
reads as motion, a broadside guess toggles between frames, and a car that drops out for one detector frame comes back
as a new track. This keeps a display body per car in a ground frame carried by our own motion and only lets it change
when the camera keeps saying so.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from openpilot.starpilot.render_objects.memory import UNSURE_STILL_V, in_view

HISTORY_S = 1.0          # camera sightings kept for the motion fit
FIT_MIN_SPAN_S = 0.45
FIT_MIN_POINTS = 3
MOVING_MPS = 3.0         # fitted ground speed that counts as driving
RANGE_NOISE = 0.05       # share of the distance a single range can be off
BEARING_NOISE_M = 0.3
BEARING_NOISE = 0.025     # boxes of cars in a queue wander sideways as they overlap
MOTION_SIGMA = 3.0       # the motion must stand this far clear of that noise
WEAK_SIGMA = 1.0
WEAK_MPS = 1.5
WEAK_PERSIST_S = 0.3
FACE_MIN_VOTES = 2        # lamp sightings needed before they turn a car
FACE_MIN_COS = 0.4        # and only when the camera sees its front or back, not its side
TRACKED_MPS = 4.5
SUPPORT_MPS = 2.8        # a facing the tracker's speed backs on two updates running turns at once        # the tracker's speed alone must be this clear
LEANING_MPS = 2.0        # weaker evidence only picks which way a new car faces
LEANING_SIGMA = 1.5
TURN_PERSIST_S = 0.8     # a new facing must hold this long before the body turns ...
REVERSE_PERSIST_S = 1.6  # ... and longer to turn a still car around
TURN_RATE = 2.5          # rad/s the body may turn ...
TURN_TAU_S = 0.2         # ... easing onto its new facing
ROAD_SLACK = math.radians(8.0)   # motion this close to the road's direction is a car keeping its lane ...
ROAD_LEAVE = math.radians(10.0)  # ... and over this much more its body goes from the road's direction to its own
TURNED_HOLD_S = 8.0      # a car that stops part way through a turn stays turned this long
HANDOVER_S = 1.0         # a new track this soon after another vanished nearby is the same car
HANDOVER_M = 2.2
HANDOVER_PER_M = 0.07
HOLD_S = 0.45            # a shown car missing from the proposals coasts this long ...
HOLD_SOLID_S = 0.2       # ... at full strength for the first part, then fading
MIN_SHOWN_S = 0.25       # ... once it has been shown this long
SHOW_AFTER_S = 0.25      # a new car waits this long before it is drawn ...
KNOWN_AFTER_S = 0.6      # ... and, beyond NEAR_M, until its motion is known or this long
NEAR_M = 20.0
CLEAR_SCORE = 0.7        # ... unless the camera is sure of it
FADE_IN_S = 0.25
SUPPRESSED_FADE_S = 0.2  # fade of a car still shown but not proposed
DIM_S = 0.4              # a car the tracker doubts dims from solid to gone no faster than this
DOUBTED_MISSES = 3       # missed frames after which the tracker hides a car it still remembers
POSITION_TAU_S = 0.25    # a body eases onto a new sighting ...
CORRECT_MPS = 3.0        # ... no faster than this over its own motion ...
CORRECT_PER_M = 0.1      # ... plus this much per meter away, as range noise grows
VELOCITY_TAU_S = 0.35
SNAP_M = 7.5             # farther off than this it is placed, not moved
SNAP_PER_M = 0.25
STALE_IN_VIEW_S = 1.0    # unseen this long right in front of the camera, and nothing in the way, it fades
STALE_FADE_S = 0.3
OCCLUDER_HALF_M = 1.3
LEAD_CLEAR = (5.5, 1.8)  # a coasting body never covers a drawn lead


def _wrap(a: float) -> float:
  return math.remainder(a, math.tau)


def leaving_road(off: float, spread: float = 0.0, slack: float = ROAD_SLACK) -> float:
  """How far (0 to 1) a car moving `off` radians away from the road's direction has turned out of it. Noise of
  `spread` radians in that motion widens the slack, so a car keeping its lane never twitches."""
  t = min(1.0, max(0.0, (abs(off) - max(slack, 1.5 * spread)) / ROAD_LEAVE))
  return t * t * (3.0 - 2.0 * t)


@dataclass
class _Body:
  key: int
  track_id: int
  wx: float
  wy: float
  heading: float           # world frame
  first: float
  seen: float
  shown_since: float | None = None
  alpha: float = 0.0
  score: float = 0.0
  history: deque = field(default_factory=lambda: deque(maxlen=48))
  pending: float | None = None
  pending_since: float = 0.0
  vx: float = 0.0          # fitted world velocity
  vy: float = 0.0
  moving: bool = False
  moved: bool = False
  leaning: bool = False
  sighted: float = -1.0
  tracked: float | None = None
  agreed: bool = False
  fast: bool = False
  sigma: float = 0.0
  spread: float = 0.0      # radians the fitted direction can be off
  turned_at: float = -math.inf  # last seen driving out of the road's direction
  recovering: bool = False  # ramp back in after being hidden
  mx: float = 0.0          # eased tracker velocity over the ground, carrying the body between sightings
  my: float = 0.0
  driven: bool = False     # the tracker has measured motion of its own


class DisplayTracks:
  def __init__(self):
    self.bodies: dict[int, _Body] = {}
    self._by_track: dict[int, int] = {}
    self._next = 1
    self._pose = [0.0, 0.0, 0.0]  # our own x, y, heading in the ground frame
    self._turn = 1.0, 0.0  # cosine and sine of that heading
    self._clock: float | None = None

  def clear(self) -> None:
    self.bodies.clear()
    self._by_track.clear()
    self._clock = None
    self._pose = [0.0, 0.0, 0.0]
    self._turn = 1.0, 0.0

  def _to_world(self, x: float, y: float) -> tuple[float, float]:
    px, py, _ = self._pose
    c, s = self._turn
    return px + c * x - s * y, py + s * x + c * y

  def _to_car(self, wx: float, wy: float) -> tuple[float, float]:
    px, py, _ = self._pose
    c, s = self._turn
    dx, dy = wx - px, wy - py
    return c * dx + s * dy, -s * dx + c * dy

  def _advance(self, now: float, v_ego: float | None, yaw_rate: float | None) -> None:
    dt = 0.0 if self._clock is None else min(max(now - self._clock, 0.0), 0.5)
    self._clock = now
    v = v_ego if v_ego is not None and math.isfinite(v_ego) else 0.0
    r = yaw_rate if yaw_rate is not None and math.isfinite(yaw_rate) else 0.0
    h = self._pose[2] + 0.5 * r * dt
    self._pose[0] += v * dt * math.cos(h)
    self._pose[1] += v * dt * math.sin(h)
    self._pose[2] += r * dt
    self._turn = math.cos(self._pose[2]), math.sin(self._pose[2])

  def _coast(self, b: _Body, v_ego: float | None) -> tuple[float, float]:
    """Ground velocity of a body nothing proposes. On a fast road, holding a car of unknown motion in place would slide
    it back through the car it was, so it keeps pace with us instead."""
    if b.driven:
      return b.mx, b.my
    if v_ego is not None and v_ego > UNSURE_STILL_V:
      return v_ego * self._turn[0], v_ego * self._turn[1]
    return 0.0, 0.0

  def _fit(self, b: _Body, now: float) -> None:
    pts = [p for p in b.history if now - p[0] <= HISTORY_S]
    b.moving = b.leaning = False
    b.sigma = 0.0
    if len(pts) < FIT_MIN_POINTS or pts[-1][0] - pts[0][0] < FIT_MIN_SPAN_S:
      b.vx = b.vy = 0.0
      return
    n = len(pts)
    st = sx = sy = 0.0
    for t, x, y in pts:
      st += t
      sx += x
      sy += y
    mt, mx, my = st / n, sx / n, sy / n
    stt = stx = sty = sxx = sxy = syy = 0.0
    for t, x, y in pts:
      t, x, y = t - mt, x - mx, y - my
      stt += t * t
      stx += t * x
      sty += t * y
      sxx += x * x
      sxy += x * y
      syy += y * y
    vx, vy = stx / stt, sty / stt
    b.vx, b.vy = vx, vy
    # Range from one camera is far noisier along the line of sight than across it.
    ux, uy = mx - self._pose[0], my - self._pose[1]
    dist = max(math.hypot(ux, uy), 1.0)
    ux, uy = ux / dist, uy / dist
    # What the fit leaves over, along (rr) and across (rt) that line.
    rxx, rxy, ryy = sxx - vx * stx, sxy - vx * sty, syy - vy * sty
    rr = max(ux * ux * rxx + 2 * ux * uy * rxy + uy * uy * ryy, 0.0) / n
    rt = max(ux * ux * ryy - 2 * ux * uy * rxy + uy * uy * rxx, 0.0) / n
    sr = max(math.sqrt(rr), RANGE_NOISE * dist) / math.sqrt(stt)
    st = max(math.sqrt(rt), BEARING_NOISE_M, BEARING_NOISE * dist) / math.sqrt(stt)
    vr, vt = vx * ux + vy * uy, vy * ux - vx * uy
    sigma = math.sqrt((vr / sr) ** 2 + (vt / st) ** 2)
    b.sigma = sigma
    speed = max(math.hypot(vx, vy), 1e-3)
    b.spread = math.atan2(math.hypot(sr * vt, st * vr) / speed, speed)
    b.moving = math.hypot(vx, vy) >= MOVING_MPS and sigma >= MOTION_SIGMA
    b.leaning = math.hypot(vx, vy) >= LEANING_MPS and sigma >= LEANING_SIGMA

  def _steer(self, b: _Body, proposal: float, now: float, dt: float, tracked=None, support=None, facing=None) -> None:
    target = proposal
    motion = None
    if b.moving or (b.leaning and b.shown_since is None):
      motion = math.atan2(b.vy, b.vx)
    elif facing is not None and abs(math.cos(proposal - facing)) >= FACE_MIN_COS:
      # Lit headlights face the camera, lit taillights face away.
      motion = facing
    elif tracked is not None:
      motion = tracked
    if motion is not None:
      # Keep the road-aligned proposal, pointed the way the car is going. Only a clear fit may leave that line: the
      # body then turns with the car's own motion instead of sliding sideways through a turn.
      road = proposal if math.cos(proposal - motion) > 0 else proposal + math.pi
      if b.moving:
        off = _wrap(motion - road)
        turned = off * leaving_road(off, b.spread)
        target = road + turned
        b.turned_at = now if abs(turned) > ROAD_SLACK else -math.inf
      elif abs(math.sin(proposal - motion)) < math.sin(math.radians(40)):
        target = road
      else:
        motion = None
    change = abs(_wrap(target - b.heading))
    if motion is not None:
      b.moved = True
    if motion is None and now - b.turned_at < TURNED_HOLD_S and change > ROAD_SLACK:
      b.pending = None
      return
    if change > math.radians(25) and motion is None:
      # A car seen driving keeps the way it was going when it stops.
      backed = support is not None and math.cos(target - support) > 0.5
      if b.moved and change > math.radians(120) and not backed:
        b.pending = None
        return
      need = REVERSE_PERSIST_S if change > math.radians(120) else TURN_PERSIST_S
      # Weak motion the same way as the new facing is enough to turn sooner.
      if b.sigma >= WEAK_SIGMA and b.vx * math.cos(target) + b.vy * math.sin(target) >= WEAK_MPS:
        need = WEAK_PERSIST_S
      if backed:
        need = 0.0
      if b.pending is None or abs(_wrap(target - b.pending)) > math.radians(25):
        b.pending, b.pending_since = target, now
        if need:
          return
      b.pending = target
      if need and now - b.pending_since < need:
        return
    b.pending = None
    # Turning a body around through sideways looks worse than one clean reversal.
    step = min(TURN_RATE * dt, -change * math.expm1(-dt / TURN_TAU_S)) if b.shown_since is not None and change <= math.radians(120) else math.pi
    b.heading += max(-step, min(step, _wrap(target - b.heading)))

  @staticmethod
  def _occluded(x: float, y: float, blockers) -> bool:
    bearing = math.atan2(y, x)
    for bx, by in blockers:
      near = math.hypot(bx, by)
      if 1.0 < near < math.hypot(x, y) - 3.0 and abs(_wrap(math.atan2(by, bx) - bearing)) < math.atan2(OCCLUDER_HALF_M, near):
        return True
    return False

  def update(self, proposals, shown, now: float, v_ego: float | None, yaw_rate: float | None, leads=(), tracks=()):
    """proposals: [(alpha, (x, y, heading), track_id)] this frame. shown: the tracker's Shown list. tracks: its
    remembered objects, whose last raw sightings feed the motion fit. Returns [(alpha, (x, y, heading), key)]."""
    last = self._clock
    self._advance(now, v_ego, yaw_rate)
    dt = 0.0 if last is None else min(max(now - last, 0.0), 0.5)
    ph = self._pose[2]
    info = {o.track_id: o for o in shown}
    raw = {o.track_id: o for o in tracks}
    live = {}
    unclaimed = []
    for alpha, (x, y, h), tid in proposals:
      key = self._by_track.get(tid) if tid else None
      if key is not None and key in self.bodies and key not in live:
        live[key] = (alpha, x, y, h, tid)
      else:
        unclaimed.append((alpha, x, y, h, tid))
    # A car that dropped out and came back as a new track keeps its body.
    for alpha, x, y, h, tid in unclaimed:
      wx, wy = self._to_world(x, y)
      best, best_d = None, HANDOVER_M + HANDOVER_PER_M * max(x, 0.0)
      for key, b in self.bodies.items():
        if key in live or now - b.seen > HANDOVER_S:
          continue
        vx, vy = self._coast(b, v_ego)
        px, py = b.wx + vx * dt, b.wy + vy * dt
        d = math.hypot(wx - px, wy - py)
        if d < best_d:
          best, best_d = key, d
      if best is None:
        best = self._next
        self._next += 1
        self.bodies[best] = _Body(best, tid, wx, wy, h + ph, now, now)
      if tid:
        self._by_track[tid] = best
      live[best] = (alpha, x, y, h, tid)

    blockers = None
    out = []
    c, s = self._turn
    ease, ease_speed = -math.expm1(-dt / POSITION_TAU_S), -math.expm1(-dt / VELOCITY_TAU_S)
    for key in list(self.bodies):
      b = self.bodies[key]
      if key in live:
        alpha, x, y, h, tid = live[key]
        o = info.get(tid)
        b.track_id = tid
        wx, wy = self._to_world(x, y)
        r = raw.get(tid)
        fresh = r is not None and r.last_seen != b.sighted
        if fresh:
          b.sighted = r.last_seen
          b.history.append((r.last_seen - r.age_s, *self._to_world(r.rx, r.ry)))
        elif r is None and o is not None and o.unseen < 0.01 and (not b.history or now - b.history[-1][0] > 0.1):
          b.history.append((now, *self._to_world(o.x, o.y)))
        if o is not None:
          b.score = max(b.score * 0.9, o.score)
        # Refit on a new sample, or once too few are left to call it moving.
        expired = False
        while b.history and now - b.history[0][0] > HISTORY_S:
          b.history.popleft()
          expired = len(b.history) < FIT_MIN_POINTS
        if fresh or expired or r is None:
          self._fit(b, now)
        # The proposal rides on the tracker's velocity between sightings. Move the body the same way and only ease
        # in what a new sighting changed, so range noise never arrives as a jump.
        driven = o is not None and (o.moving or bool(o.crossing))
        vx, vy = (c * o.vx - s * o.vy, s * o.vx + c * o.vy) if driven else (0.0, 0.0)
        if driven and not b.driven:
          b.mx, b.my, b.driven = vx, vy, True
        else:
          b.mx += ease_speed * (vx - b.mx)
          b.my += ease_speed * (vy - b.my)
          b.driven = driven
        px, py = b.wx + b.mx * dt, b.wy + b.my * dt
        ex, ey = wx - px, wy - py
        off, reach = math.hypot(ex, ey), max(x, 0.0)
        if b.shown_since is None or off > SNAP_M + SNAP_PER_M * reach:
          b.wx, b.wy = wx, wy
        else:
          k = min(ease, (CORRECT_MPS + CORRECT_PER_M * reach) * dt / off) if off > 1e-6 else 0.0
          b.wx, b.wy = px + k * ex, py + k * ey
        if fresh or (r is None and o is not None and o.unseen < 0.01):
          # The tracker's own speed counts when it is clearly fast on two updates running and they agree.
          speed = math.hypot(o.vx, o.vy) if o is not None else 0.0
          direction = math.atan2(o.vy, o.vx) + ph if o is not None and speed >= SUPPORT_MPS else None
          b.agreed = direction is not None and b.tracked is not None and math.cos(direction - b.tracked) > 0.7
          b.fast = b.agreed and o is not None and speed >= TRACKED_MPS and o.moving
          b.tracked = direction
        tracked = b.tracked if b.fast else None
        support = b.tracked if b.agreed else None
        facing = None
        if o is not None and abs(getattr(o, 'face', 0)) >= FACE_MIN_VOTES:
          toward = math.atan2(-y, -x) + ph
          facing = toward if o.face > 0 else toward + math.pi
        self._steer(b, h + ph, now, dt, tracked, support, facing)
        b.seen = now
        clear = b.score >= CLEAR_SCORE
        age = now - b.first
        known = b.moving or b.leaning or facing is not None or (v_ego is not None and v_ego < 1.0 and len(b.history) >= FIT_MIN_POINTS)
        if b.shown_since is None and ((age >= SHOW_AFTER_S and (known or x < NEAR_M)) or age >= KNOWN_AFTER_S or (clear and x < NEAR_M)):
          b.shown_since = now
        if b.shown_since is None:
          continue
        fade = min(1.0, (now - b.shown_since) / FADE_IN_S) if not clear else 1.0
        stale = False
        # Fade a body the camera should see but doesn't.
        if o is not None and o.unseen > STALE_IN_VIEW_S:
          cx, cy = self._to_car(b.wx, b.wy)
          if blockers is None:
            blockers = [(x, y) for _, (x, y, _), _ in proposals] + [(x, y) for x, y, _ in leads]
          stale = in_view(cx, cy) and not self._occluded(cx, cy, blockers)
          if stale:
            fade *= max(0.0, 1.0 - (o.unseen - STALE_IN_VIEW_S) / STALE_FADE_S)
        target = alpha * fade
        if tid > 0 and not stale:
          # A car the tracker briefly doubts dims slowly instead of blinking.
          target = max(target, b.alpha - dt / DIM_S)
        if b.recovering:
          b.alpha = min(target, b.alpha + dt / FADE_IN_S)
          b.recovering = b.alpha < target
        else:
          b.alpha = target
        if b.alpha <= 0.01:
          continue
      else:
        gone = now - b.seen
        b.recovering = True
        vx, vy = self._coast(b, v_ego)
        b.wx += vx * dt
        b.wy += vy * dt
        if b.shown_since is None or b.seen - b.shown_since < MIN_SHOWN_S or gone >= HOLD_S:
          b.alpha = 0.  # not drawn while missing: if the car comes back, it fades back in
          if gone > HANDOVER_S:
            del self.bodies[key]
            self._by_track = {t: k for t, k in self._by_track.items() if k != key}
          continue
        # Crossing profiles (negative IDs) already coast and fade in CrossTraffic: no second hold.
        if b.track_id < 0 or b.alpha <= .01:
          b.alpha = 0.
          continue
        # Taken-over tracks drop at once and shown but unproposed ones fade fast. One hidden only for missed frames
        # dims slowly, because the camera usually finds it again.
        r = raw.get(b.track_id)
        suppressed = r is not None
        if suppressed:
          shown_still = b.track_id in info
          doubted = not shown_still and r.missed_frames >= DOUBTED_MISSES and not r.superseded
          if not (shown_still or doubted) or self._by_track.get(b.track_id) != key:
            b.alpha = 0.
            continue
          b.alpha = max(0., b.alpha - dt / (DIM_S if doubted else SUPPRESSED_FADE_S))
          if b.alpha <= .01:
            b.alpha = 0.
            continue
        x, y = self._to_car(b.wx, b.wy)
        if x < -5.0 or any(abs(x - lx) < LEAD_CLEAR[0] and abs(y - ly) < LEAD_CLEAR[1] for lx, ly, _ in leads):
          continue
        out.append((b.alpha if suppressed else b.alpha * min(1.0, (HOLD_S - gone) / (HOLD_S - HOLD_SOLID_S)), (x, y, _wrap(b.heading - ph)), key))
        continue
      x, y = self._to_car(b.wx, b.wy)
      out.append((b.alpha, (x, y, _wrap(b.heading - ph)), key))
    out.sort(key=lambda item: -item[1][0])
    return out
