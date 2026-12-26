"""Birds-eye strip drawing helpers and the extra model / curvature / speed-limit data, without a GL context."""
import math
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.selfdrive.ui.tests.test_birds_eye_math import RECT, _SM, _draw_ops, _layers, _model, _op_points, _renderer_with_scene, _xyz


def _lead_v3(prob, x0, y0, dx=(0.0, -4.0, -8.0, -12.0, -16.0, -20.0), dy=(0.0, 0.3, 0.6, 0.9, 1.2, 1.5)):
  return SimpleNamespace(prob=prob, probTime=0.0, x=[x0 + d for d in dx], y=[y0 + d for d in dy], v=[20.0] * 6, a=[0.0] * 6)


def _rich_model(**meta):
  model = _model()
  model.laneLineStds = [0.1, 0.2, 0.9, 0.5]
  model.meta = SimpleNamespace(laneChangeState=meta.get('state', 'off'), laneChangeDirection=meta.get('direction', 'none'),
                               hardBrakePredicted=meta.get('hard', False))
  model.action = SimpleNamespace(shouldStop=meta.get('stop', False))
  model.velocity = SimpleNamespace(x=[20.0] * 33)
  model.orientationRate = SimpleNamespace(z=[0.0] * 16 + [0.4] * 17)  # 0.02 1/m from ~58 m on, turning right
  return model


# ---- strip helpers -------------------------------------------------------------------------------

def test_strip_points_interleave_left_and_right():
  left, right = np.array([[0.0, 0.0], [0.0, 1.0]]), np.array([[2.0, 0.0], [2.0, 1.0]])
  pts = bem.strip_points(left, right)
  assert pts.dtype == np.float32 and pts.flags.c_contiguous
  assert pts.tolist() == [[0, 0], [2, 0], [0, 1], [2, 1]]


def test_ring_strip_is_a_closed_stroke_of_the_given_width():
  square = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]])
  ring = bem.ring_strip(square, 2.0)
  assert ring.shape == (10, 2) and np.allclose(ring[:2], ring[-2:]), 'closed: the first pair repeats'
  outer, inner = ring[0:8:2], ring[1:8:2]
  # Centered on the edges: one point of each corner pair lies 1 px outside the square, the other 1 px inside.
  spans = sorted([np.ptp(outer[:, 0]), np.ptp(inner[:, 0])])
  assert spans == pytest.approx([8.0, 12.0])


def test_soft_end_length_and_taper():
  assert bem.end_fade_length(-5.0, 10.0) == pytest.approx(4.0), 'standstill: 25 % of 15 m is under the 4 m minimum'
  assert bem.end_fade_length(-5.0, 35.0) == pytest.approx(10.0), '25 % of the drawn length'
  assert bem.end_fade_length(-5.0, 100.0) == 12.0, 'capped at 12 m'
  assert bem.end_fade_length(0.0, 2.0) == 2.0, 'never longer than the line'
  assert bem.taper([0.0, 7.0, 8.5, 10.0, 11.0], 10.0, 3.0).tolist() == pytest.approx([1.0, 1.0, 0.5, 0.0, 0.0])


def test_alpha_groups_cover_every_row_within_half_a_step():
  alpha = np.interp(np.linspace(0, 1, 80), [0.0, 0.35, 0.9, 1.0], [1.0, 0.8, 0.0, 0.0])
  groups = bem.alpha_groups(alpha, 0.04)
  assert groups[0][0] == 0 and groups[-1][1] == alpha.size
  assert all(a[1] - 1 == b[0] for a, b in zip(groups, groups[1:], strict=False)), 'consecutive strips share a row'
  seg = (alpha[:-1] + alpha[1:]) / 2
  for start, end, value in groups:
    assert np.abs(seg[start:end - 1] - value).max() <= 0.02 + 1e-9
  assert len(groups) <= 1 / 0.04 + 2


# ---- model data ----------------------------------------------------------------------------------

def test_lane_change_codes_accept_names_and_raw_values():
  assert [bem.lane_change_code(s) for s in ('off', 'preLaneChange', 'laneChangeStarting', 'laneChangeFinishing')] == [0, 1, 2, 3]
  assert bem.lane_change_code(2) == 2 and bem.lane_change_code(7) == 0 and bem.lane_change_code(None) == 0
  assert [bem.lane_change_side(d) for d in ('none', 'left', 'right', 1, 2, 0)] == [0, -1, 1, -1, 1, 0]


def test_lane_width_from_the_lane_lines_with_a_fallback():
  grid = bem.sample_grid()
  lanes = [np.full(grid.shape, off) for off in (-5.4, -1.8, 1.8, 5.0)]
  assert bem.lane_width(lanes, grid, 1.5, -1) == pytest.approx(3.6)
  assert bem.lane_width(lanes, grid, 1.5, 1) == pytest.approx(3.2)
  lanes[3] = np.full(grid.shape, np.nan)
  assert bem.lane_width(lanes, grid, 1.5, 1) == bem.DEFAULT_LANE_WIDTH, 'a missing line'
  lanes[3] = np.full(grid.shape, 30.0)
  assert bem.lane_width(lanes, grid, 1.5, 1) == bem.DEFAULT_LANE_WIDTH, 'an implausible width'
  assert bem.lane_width([], grid, 1.5, -1) == bem.DEFAULT_LANE_WIDTH


def test_std_alpha_and_closing_speed_label():
  assert [bem.std_alpha(s) for s in (0.0, 0.3, 0.9, 5.0, math.nan)] == pytest.approx([1.0, 0.7, 0.35, 0.35, 1.0])
  assert bem.closing_speed_label(-2.235, metric=False) == '-5 mph'
  assert bem.closing_speed_label(-2.235, metric=True) == '-8 km/h'
  assert bem.closing_speed_label(1.0) == '+4 km/h'
  assert bem.closing_speed_label(0.4) is None and bem.closing_speed_label(math.nan) is None


def test_model_lead_tracks():
  leads = [_lead_v3(0.9, 31.5, 0.2), _lead_v3(0.3, 50.0, 0.0), SimpleNamespace(prob=0.9, x=[math.nan] * 6, y=[0.0] * 6)]
  tracks = bem.model_lead_tracks(leads, 0.5)
  assert len(tracks) == 1 and tracks[0][0][0] == 31.5


def test_path_curvature_is_signed_rate_over_speed():
  model = SimpleNamespace(position=_xyz(np.arange(5.0) * 10, np.zeros(5)), velocity=SimpleNamespace(x=[2.0, 10.0, 10.0, 20.0, 20.0]),
                          orientationRate=SimpleNamespace(z=[0.5, 0.05, -0.2, 0.1, 5.0]))
  xs, kappa = bem.path_curvature(model)
  assert xs.tolist() == [0, 10, 20, 30, 40]
  assert kappa.tolist() == pytest.approx([0.0, 0.005, -0.02, 0.005, 0.1]), 'zero below 3 m/s, capped at 0.1'
  assert bem.path_curvature(SimpleNamespace(position=model.position)) is None


# ---- renderer ingest and geometry ----------------------------------------------------------------

def test_ingest_reads_the_extra_model_data():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  view = BirdsEyeRenderer(text=object())
  model = _rich_model(state='laneChangeStarting', direction='left', hard=True, stop=True)
  model.leadsV3 = [_lead_v3(0.9, 31.5, 0.2), _lead_v3(0.8, 33.0, 0.4), _lead_v3(0.7, 60.0, 3.7)]
  view.ingest(model, None, SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=True, rightBlinker=False, leftBlindspot=True,
                                           rightBlindspot=False, vEgo=20.0))
  scene = view.scene
  assert (scene.lane_change_state, scene.lane_change_direction) == (2, -1)
  assert scene.hard_brake and scene.should_stop and scene.left_blindspot and not scene.right_blindspot
  assert scene.lane_stds.tolist() == pytest.approx([0.1, 0.2, 0.9, 0.5])
  assert len(scene.model_leads) == 3
  assert [(round(lead.d_rel), lead.radar) for lead in scene.leads] == [(30, False), (58, False)], \
    'every confident model lead, one glyph per car (the 2nd entry is the same car)'
  marked = scene.grid[np.abs(np.nan_to_num(scene.path_curvature)) >= bem.CURVE_MARK]
  assert marked.size and marked.min() > 55.0 and (scene.path_curvature[np.isfinite(scene.path_curvature)] >= 0).all()
  # Lane line certainty: the third line (std 0.9) is drawn at 35 % of its alpha.
  styles = view._line_styles(scene)[len(scene.edges):]
  plain = BirdsEyeRenderer(text=object())
  plain.ingest(_model(), None, None)
  base = plain._line_styles(plain.scene)[len(plain.scene.edges):]
  assert [s[4] / b[4] for s, b in zip(styles, base, strict=True)] == pytest.approx([0.9, 0.8, 0.35, 0.5])
  # A model frame without the fields reads as absent, and keyword-only callers still work.
  view.ingest(_model(), None, None, engaged=True)
  assert scene.lane_change_state == 0 and not scene.hard_brake and not scene.should_stop and scene.path_curvature is None


def test_path_ends_short_of_a_lead_on_it_not_one_beside_it():
  view, radar = _renderer_with_scene()  # radar lead at 30 m, y 0: camera rule would end the path at 50 m
  _, path = _layers(view)
  assert path.end[0] == pytest.approx(30.0 + 1.5 - 1.0), 'rear bumper - 1 m'
  radar.leadOne.yRel = -3.6
  view.ingest(None, radar, None)
  view.scene.leads = [view.scene.leads[0].__class__(30.0, 3.6, -2.0)]
  _, path = _layers(view)
  assert path.end[0] == pytest.approx(50.0, abs=0.3), 'a lead one lane over keeps the camera rule'


def _standstill_view():
  view, radar = _renderer_with_scene()
  radar.leadOne.present = False
  short = _model()
  short.position = _xyz(np.linspace(0, 4, 33), np.zeros(33))  # standstill: the camera draws 10 m
  view.ingest(short, radar, SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=False, vEgo=0.0))
  view.scene.leads = []
  stream = SimpleNamespace(x=0.0, y=0.0, width=1280.0, height=720.0)
  return view, stream, view._reference(stream.height, bem.ZOOM_NEAR_X_MAX)


def test_stopped_lane_lines_reach_on_and_fade_while_the_path_stays_short():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  assert ber.SOFT_ENDS is False and ber.ROAD_SOFT_ENDS is True
  view, stream, reference = _standstill_view()
  road = view._road_draw(view.scene, reference)
  for ops in (road.road, road.lines):
    far = max(_op_points(op)[:, 0].max() for op in _draw_ops(ops))
    assert far == pytest.approx(ber.ROAD_MIN_REACH, abs=0.6), 'the road reaches on past the 10 m the camera view draws'
  alphas = {op[3].a for op in _draw_ops(road.lines)}
  assert len(alphas) > 2, 'each line fades out over its last meters in a few steps instead of cutting off'
  path = view._path_draw(view.scene, reference)
  strips = _draw_ops(path.strips)
  assert len(strips) == 1, 'the path is one strip of one alpha'
  assert _op_points(strips[-1])[:, 0].max() <= 10.0 + 0.1, 'and still ends by the draw distance'


def test_each_line_ends_at_its_own_uncertainty_distance():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  model = _model()
  xs = np.asarray(model.laneLines[1].x)
  model.laneLines[1].yStd = list(0.03 * xs)  # passes 1 m at ~33 m
  model.laneLines[2].yStd = list(0.02 * xs)  # at 50 m
  view = BirdsEyeRenderer(text=object())
  view.ingest(model, None, None, lat_active=True, lane_centering_direction=-1)  # lines 1 and 2: blue and green
  grid = view.scene.grid
  ends = [bem.std_end(grid, std) for std in view.scene.lane_ystds]
  assert ends[0] == ends[3] == math.inf, 'no yStd published: the global cutoff only'
  assert 33.0 <= ends[1] < 37.0 and 50.0 <= ends[2] < 55.0
  road = view._build_road(view.scene, view._reference(720.0, view.config.x_max), 100.0)
  styles = view._line_styles(view.scene)
  first_lane = len(view.scene.edges)
  reached = []
  ops = _draw_ops(road.lines)
  for i in (1, 2):
    rgb = styles[first_lane + i][3]
    mine = [op for op in ops if (op[3].r, op[3].g, op[3].b) == tuple(int(c) for c in rgb)]
    reached.append(max(_op_points(op)[:, 0].max() for op in mine))
  assert reached[0] == pytest.approx(ends[1], abs=0.3) and reached[1] == pytest.approx(ends[2], abs=0.3), 'two different ends'
  assert bem.std_end(grid, np.zeros(grid.size)) == math.inf, 'all-zero stds (not filled) fall back'


@pytest.mark.parametrize('fallback', [False, True])
@pytest.mark.parametrize('map_edges', [True, False])
def test_road_fill_ends_before_crossed_boundaries(monkeypatch, map_edges, fallback):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  if fallback:
    monkeypatch.setattr(ber, '_native_strips', None)
  view, _ = _renderer_with_scene()
  view.road_fill = True
  scene = view.scene
  grid = scene.grid
  # A bad extrapolation behind the car and a brief inversion ahead of it.
  left = np.full_like(grid, -3.0)
  left[(grid < -3) | ((grid >= 20) & (grid < 25))] = 4.0
  scene.edges = [left, np.full_like(grid, 3.0)]
  road = view._build_road(scene, view._reference(720.0, view.config.x_max), 60.0, (ber.OWN_ROAD, 255), map_edges)
  points = np.concatenate([_op_points(op) for op in _draw_ops(road.road)])
  assert -3 <= points[:, 0].min() <= 0
  assert 15 < points[:, 0].max() < 20
  assert np.all(points[::2, 1] < points[1::2, 1])
  assert max(_op_points(op)[:, 0].max() for op in _draw_ops(road.lines)) > 25


def test_far_lines_are_widened_to_a_minimum_pixel_width():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  reference = view._reference(720.0, view.config.x_max)
  road = view._road_draw(view.scene, reference)
  body = [op for op in road.lines if op[0] is not ber._keep and op[3].a == max(o[3].a for o in road.lines[-6:] if o[0] is not ber._keep)][-1]
  points = _op_points(body)  # the last lane line's body strip (its most opaque one): [L0, R0, L1, R1, ..]
  xs, widths = points[0::2, 0], np.abs(points[0::2, 1] - points[1::2, 1])
  near, far = np.argmin(np.abs(xs - 0.0)), np.argmax(xs)
  assert widths[near] == pytest.approx(max(ber.LANE_WIDTH, ber.LANE_MIN_PX * float(bem.meters_per_pixel(xs[near], reference.view))), rel=1e-3)
  far_scale = float(bem.scale_at(xs[far], reference.view))
  assert ber.LANE_WIDTH * far_scale < ber.LANE_MIN_PX
  assert widths[far] * far_scale == pytest.approx(ber.LANE_MIN_PX, rel=1e-3)


def test_lane_change_ghost_sits_one_lane_over_and_turns_red_on_a_blind_spot(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  assert view._lane_change_ghost(view.scene) == [], 'nothing without a lane change (blinkers alone are the HUD)'
  for state, blind, rgb in (('preLaneChange', False, ber.GHOST_PRE), ('laneChangeStarting', False, ber.GHOST_GO),
                            ('laneChangeStarting', True, ber.GHOST_BLOCKED)):
    view.ingest(_rich_model(state=state, direction='right'), None,
                SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=True, leftBlindspot=False, rightBlindspot=blind))
    fill, outline = view._lane_change_ghost(view.scene)
    assert _op_points(fill)[:, 1].mean() == pytest.approx(3.6, abs=0.05), 'laneLines[3] - [2] at the ego, on the ground in meters'
    assert (outline[3].r, outline[3].g, outline[3].b) == rgb


def _slc_sm(now_ns, *, limit=None, curve=None, stamp_ns=None):
  from openpilot.cereal import messaging
  msg = messaging.new_message('slcState')
  slc = msg.slcState
  if limit is not None:
    slc.observationKind = 'valid'
    slc.speedLimit = limit
    slc.sessionId = 'abc'
  if curve is not None:
    stamp = now_ns - 1000
    slc.curve = {'version': 1, 'sessionId': 'cafe', 'sequence': 3, 'observedMonoTime': stamp, 'validUntilMonoTime': stamp + 50_000_000,
                 'modelMonoTime': stamp - 1000, 'configured': True, 'documentValid': True, 'comfortAccel': 2.0,
                 'calibrationProgress': 50.0, 'bindingDistance': curve['distance'], 'plannerStatus': 'selected',
                 'hasCandidate': True, 'candidateMps': curve['candidate'], 'hasCeiling': 'ceiling' in curve,
                 'ceilingMps': curve.get('ceiling', 0.0), 'applied': curve.get('controlling', False),
                 'controlling': curve.get('controlling', False)}
  sm = _SM({'slcState': slc}, frame=12, updated=True)
  sm.alive = {'slcState': True}
  sm.logMonoTime = {'slcState': now_ns - 1000 if stamp_ns is None else stamp_ns}
  return sm


def test_poll_reads_curve_and_speed_limit_through_the_qualified_readers():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer, CurveMark
  now = 10_000_000_000
  view = BirdsEyeRenderer(text=object())
  view.clock_ns = lambda: now
  view.poll(_slc_sm(now, limit=24.6, curve={'distance': 80.0, 'candidate': 20.0, 'ceiling': 18.0, 'controlling': True}), 10)
  assert view.scene.speed_limit_mps == pytest.approx(24.6)
  assert view.scene.curve == CurveMark(pytest.approx(18.0), pytest.approx(80.0), True, True), 'the ceiling wins'
  view.poll(_slc_sm(now, curve={'distance': 40.0, 'candidate': 20.0}), 10)
  assert view.scene.speed_limit_mps is None, 'no valid observation, no sign'
  assert view.scene.curve == CurveMark(pytest.approx(20.0), pytest.approx(40.0), False, False)
  view.poll(_slc_sm(now, limit=24.6, curve={'distance': 40.0, 'candidate': 20.0}, stamp_ns=now - 1_000_000_000), 10)
  assert view.scene.speed_limit_mps is None and view.scene.curve is None, 'stale slcState shows nothing'
  view.poll(_SM({}, frame=12, updated=True), 10)
  assert view.scene.curve is None and view.scene.speed_limit_mps is None


def test_lead_labels_show_the_distance_only_and_pulse_on_hard_brake(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  drawn = []
  view, radar = _renderer_with_scene()
  view.text = SimpleNamespace(measure=lambda text, size: (0.5 * size * len(text), size),
                              draw=lambda text, size, x, y, color: drawn.append((text, color)))
  view.metric = False
  view.clock = lambda: 0.125  # the pulse at its peak
  monkeypatch.setattr(ber, '_run', lambda *a: None)
  monkeypatch.setattr(ber.rl, 'draw_rectangle_rounded', lambda *a: pytest.fail('labels are outlined text, not pills'))
  monkeypatch.setattr(ber.rl, 'draw_circle_v', lambda *a: pytest.fail('no prediction dots ahead of a lead'))
  pv = bem.view_params(RECT, view.config)
  view._leads(view.scene, RECT, pv)
  assert [text for text, _ in drawn] == ['33 yd'] * 9, 'no closing-speed line under the distance; eight outline passes and the text'
  assert all((c.r, c.g, c.b) == (0, 0, 0) for _, c in drawn[:8])
  calm = drawn[-1][1]
  view.scene.hard_brake = True
  drawn.clear()
  view._leads(view.scene, RECT, pv)
  assert (drawn[-1][1].r, drawn[-1][1].g, drawn[-1][1].b) == ber.STOP_RED != (calm.r, calm.g, calm.b), 'the distance pulses red'
  # A second car ahead of the lead is drawn, but only the closest lead carries a distance.
  cars = []
  monkeypatch.setattr(ber, '_run', lambda ops: cars.append(ops))
  view.scene.leads = [*view.scene.leads, ber.BirdsEyeLead(48.0, 0.0, 0.0, radar=True)]
  drawn.clear()
  view._leads(view.scene, RECT, pv)
  assert len(cars) == 2 and {text for text, _ in drawn} == {'33 yd'}
  assert [pose[0] for _, pose in view._lead_poses(view.scene, pv)] == sorted((pose[0] for _, pose in view._lead_poses(view.scene, pv)), reverse=True), \
    'far to near, so a nearer car covers a farther one'
  shadows = view._shadows([pose for _, pose in view._lead_poses(view.scene, pv)])
  assert [op[0] for op in _draw_ops(shadows)] == [ber._raw.DrawTriangleStrip] * 3 + [ber._raw.DrawTriangleFan] + \
    [ber._raw.DrawTriangleStrip] * 3 + [ber._raw.DrawTriangleFan], 'three soft rings and the footprint per car'
  layers = [ber.SHADOW_ALPHA / 255 * share for _, share in ber.SHADOW_LAYERS]
  covered = [255 * (1 - np.prod([1 - a for a in layers[:i + 1]])) for i in range(4)]
  assert [op[3].a for op in shadows[:4]] == pytest.approx(covered, abs=1), 'each ring carries the layers over it'
  ring = _op_points(shadows[0])
  assert len(ring) == 50 and np.allclose(ring[-2:], ring[:2], atol=1e-5), 'a closed ring'


def test_curve_mark_draws_a_bar_and_its_speed_tag(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  drawn = []
  view, _ = _renderer_with_scene()
  view.text = SimpleNamespace(measure=lambda text, size: (0.5 * size * len(text), size),
                              draw=lambda text, size, x, y, color: drawn.append(text))
  view.ingest(curve=ber.CurveMark(18.0, 40.0, True, True))
  view.scene.should_stop = True
  path = SimpleNamespace(end=(20.0, 0.0, 0.0))
  reference = view._reference(RECT.height, view.config.x_max)
  bars = view._marks(view.scene, reference, path)
  view._curve_label(view.scene, RECT, reference.view)
  assert len(bars) == 2, 'the shouldStop bar and the curve bar'
  stop = _op_points(bars[0])
  assert stop[:, 0].mean() == pytest.approx(20.0) and np.ptp(stop[:, 1]) == pytest.approx(ber.PATH_WIDTH * 1.5), 'across the path end, in meters'
  assert set(drawn) == {'Curve 65 km/h in 40 m'}, 'the tag reads the curve speed (18 m/s) and where it binds'
  drawn.clear()
  view.metric = False
  view.ingest(curve=ber.CurveMark(18.0, 0.2, True, True))
  view._curve_label(view.scene, RECT, reference.view)
  assert set(drawn) == {'Curve 40 mph'}
  curve = _op_points(bars[1])
  assert curve[:, 0].mean() == pytest.approx(ber.EGO_FRONT + ber.CURVE_PIN), 'pinned ahead, not slid to the binding distance'


def test_the_lane_change_ghost_shows_one_lane_over():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  view.ingest(_rich_model(state='laneChangeStarting', direction='right'), None,
              SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=True, leftBlindspot=False, rightBlindspot=False))
  ghost = view._lane_change_ghost(view.scene)
  assert len(ghost) == 2 and _op_points(ghost[0])[:, 1].mean() > 1.0, 'an outline on the right'
  assert ber.GHOST_GO


def test_radar_lead_without_a_finite_lateral_position_is_not_drawn():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import scene_leads
  def lead(**values):
    return SimpleNamespace(**{'present': True, 'dRel': 30.0, 'yRel': 0.5, 'vRel': -1.0, **values})
  radar = SimpleNamespace(leadOne=lead(yRel=math.nan), leadTwo=lead(dRel=50.0, vRel=math.nan))
  leads = scene_leads(radar, None, [])
  assert [(found.d_rel, found.y, found.v_rel) for found in leads] == [(50.0, -0.5, 0.0)]



def test_camera_listed_vehicles_are_drawn_beside_the_leads():
  from opendbc.car.honda.camera_objects import CAMERA_TRACK_ID_BASE
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import scene_leads
  idle = SimpleNamespace(present=False, dRel=0.0, yRel=0.0, vRel=0.0, aLeadK=0.0, radarTrackId=-1)
  lead = SimpleNamespace(present=True, dRel=30.0, yRel=0.0, vRel=-1.0, aLeadK=0.0, radarTrackId=CAMERA_TRACK_ID_BASE)
  def point(track, d, y_left, v=0.5):
    return SimpleNamespace(trackId=track, dRel=d, yRel=y_left, vRel=v)
  points = [point(CAMERA_TRACK_ID_BASE, 30.0, 0.0),        # the lead itself
            point(CAMERA_TRACK_ID_BASE + 1, 12.0, -3.6),   # one lane right
            point(CAMERA_TRACK_ID_BASE + 2, 31.0, 0.5),    # within 6 m / 2 m of the lead
            point(7, 50.0, 3.6),                           # a radar point, not the camera's
            point(CAMERA_TRACK_ID_BASE + 3, 20.0, math.nan)]
  leads = scene_leads(SimpleNamespace(leadOne=lead, leadTwo=idle), None, [], points)
  assert [(found.d_rel, found.y, found.v_rel, found.radar) for found in leads] == [(30.0, 0.0, -1.0, True), (12.0, 3.6, 0.5, True)]


def test_a_far_lead_and_the_cameras_range_for_it_are_one_car():
  from opendbc.car.honda.camera_objects import CAMERA_TRACK_ID_BASE
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import scene_leads
  idle = SimpleNamespace(present=False, dRel=0.0, yRel=0.0, vRel=0.0, aLeadK=0.0, radarTrackId=-1)
  def drawn(*points):
    points = [SimpleNamespace(trackId=CAMERA_TRACK_ID_BASE + i, dRel=d, yRel=y, vRel=0.) for i, (d, y) in enumerate(points)]
    return [found.d_rel for found in scene_leads(SimpleNamespace(leadOne=_radar_lead(73.8), leadTwo=idle), None, [], points)]
  assert drawn((86.9, 0.3)) == [73.8]
  assert drawn((86.9, 3.6)) == [73.8, 86.9], 'the next lane'
  assert drawn((75.0, 0.0), (90.0, 0.0)) == [73.8, 90.0], 'the camera already has the lead: this is the car ahead of it'
  assert drawn((80.5, 0.0), (90.0, 0.0)) == [73.8, 90.0], 'one lead takes one car'


def test_road_of_a_stopped_or_earlier_model_is_dropped():
  renderer, _ = _renderer_with_scene()
  assert renderer.scene.valid
  names = ('modelV2', 'radarState', 'carState', 'selfdriveState', 'longitudinalPlan', 'carControl')
  def messages(frame, alive):
    return SimpleNamespace(valid=dict.fromkeys(names, False), updated=dict.fromkeys(names, False),
                           recv_frame=dict.fromkeys(names, frame), alive={**dict.fromkeys(names, True), 'modelV2': alive},
                           seen=dict.fromkeys(names, False))
  renderer._lane_centering_direction = lambda *args: 0
  renderer._read_speed_limit = lambda *args: None
  renderer.poll(messages(10, True), 5)
  assert renderer.scene.valid, 'between model messages the road stays'
  renderer.poll(messages(10, False), 5)
  assert not renderer.scene.valid, 'the model stopped'
  renderer.scene.valid = True
  renderer.poll(messages(10, True), 20)
  assert not renderer.scene.valid, 'the model is from before this drive'


def test_ego_shadow_is_reused_until_opacity_changes():
  view, _ = _renderer_with_scene()
  ops = []
  view._ego_ground(ops.append)
  view._ego_ground(ops.append)
  assert ops[0] is ops[2]
  view.opacity = 0.5
  view._ego_ground(ops.append)
  assert ops[0] is not ops[4]


def test_front_tyres_turn_with_the_steering_wheel():
  view, _ = _renderer_with_scene()
  straight = view._front_tyres(0.0)
  assert len(straight) == 2
  left, right = (_op_points(op) for op in straight)
  assert left[:, 1].mean() < 0 < right[:, 1].mean(), 'one tyre each side'
  assert np.ptp(left[:, 1]) == pytest.approx(0.26, abs=1e-3), 'straight: the tyre runs along the car'
  turned = _op_points(view._front_tyres(-90.0)[1])  # steeringAngleDeg is left-positive: -90 turns right
  assert np.ptp(turned[:, 1]) > 0.3, 'turned: the tyre swings across'
  order = np.argsort(turned[:, 0])
  assert turned[order[2:], 1].mean() > turned[order[:2], 1].mean(), 'a right turn points the tyre front to the right'


def test_blinkers_flash_only_on_the_blinking_side(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  circles = []
  monkeypatch.setattr(ber.rl, 'draw_circle_v', lambda centre, radius, color: circles.append((centre.x, radius, color.a)))
  view, _ = _renderer_with_scene()
  pv = bem.view_params(RECT, view.config)
  view.scene.left_blinker, view.scene.right_blinker = False, True
  view.clock = lambda: 0.1
  view._blinkers(view.scene, pv)
  assert len(circles) == 4, 'front and rear lamp, each a glow and a core'
  centre_x = float(bem.car_to_widget([(ber.EGO_FRONT, 0.0, 0.62)], None, view=pv)[0, 0])
  assert all(x > centre_x for x, _, _ in circles), 'on the right side'
  circles.clear()
  view.clock = lambda: 0.1 + 0.5 / ber.BLINKER_HZ
  view._blinkers(view.scene, pv)
  assert circles == [], 'dark for the other half of the flash'
  view.scene.right_blinker = False
  view.clock = lambda: 0.1
  view._blinkers(view.scene, pv)
  assert circles == []


def _radar_lead(d, y_left=0.0, a=0.0):
  return SimpleNamespace(present=True, dRel=d, yRel=y_left, vRel=-1.0, aLeadK=a)


def test_a_braking_radar_lead_lights_its_brake_lights():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import scene_leads
  idle = SimpleNamespace(present=False, dRel=0.0, yRel=0.0, vRel=0.0, aLeadK=0.0)
  hard = scene_leads(SimpleNamespace(leadOne=_radar_lead(30.0, a=-3.0), leadTwo=idle), None)
  soft = scene_leads(SimpleNamespace(leadOne=_radar_lead(30.0, a=-0.5), leadTwo=idle), None)
  unknown = scene_leads(SimpleNamespace(leadOne=SimpleNamespace(present=True, dRel=30.0, yRel=0.0, vRel=-1.0), leadTwo=idle), None)
  assert hard[0].braking and not soft[0].braking and not unknown[0].braking


def test_a_lead_carries_the_model_step_two_seconds_on_and_keeps_it_through_smoothing():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  idle = SimpleNamespace(present=False, dRel=0.0, yRel=0.0, vRel=0.0, aLeadK=0.0)
  model = SimpleNamespace(leadsV3=[_lead_v3(0.9, 30.0 + ber.EGO_FRONT, 0.0, dx=(0.0, -6.0, -12.0, -18.0, -24.0, -30.0),
                                            dy=(0.0, 1.0, 2.0, 3.0, 4.0, 5.0))])
  leads = ber.scene_leads(SimpleNamespace(leadOne=_radar_lead(30.0), leadTwo=idle), model)
  assert len(leads) == 1 and leads[0].ahead == pytest.approx((-6.0, 1.0))
  smoothed = ber.BirdsEyeRenderer._smooth_leads(leads, [replace_lead(leads[0], d_rel=31.0)])
  assert smoothed[0].ahead == pytest.approx((-6.0, 1.0)) and smoothed[0].d_rel == pytest.approx(30.5)


def replace_lead(lead, **changes):
  from dataclasses import replace
  return replace(lead, **changes)


def test_lead_preview_draws_only_when_the_lead_will_move():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  moving = ber.BirdsEyeLead(30.0, 0.0, -2.0, ahead=(-8.0, 1.5))
  still = ber.BirdsEyeLead(30.0, 0.0, 0.0, ahead=(0.5, 0.1))
  unknown = ber.BirdsEyeLead(30.0, 0.0, 0.0)
  passing = ber.BirdsEyeLead(4.0, 0.0, -9.0, ahead=(-20.0, 0.0))
  pose = (30.0 + ber.EGO_FRONT + ber.LEAD_LENGTH / 2, 0.0, 0.0)
  ops = view._lead_previews(view.scene, [(moving, pose)])
  assert len(ops) == 3
  outline = _op_points(ops[1])
  assert outline[:, 0].mean() == pytest.approx(pose[0] - 8.0, abs=0.3) and outline[:, 1].mean() == pytest.approx(1.5, abs=0.2)
  assert view._lead_previews(view.scene, [(still, pose), (unknown, pose)]) == []
  assert view._lead_previews(view.scene, [(passing, (4.0 + ber.EGO_FRONT + 2.3, 0.0, 0.0))]) == [], 'not drawn over your own car'


def test_planned_stop_and_plan_distances():
  from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
  assert bem.planned_stop([10.0, 6.0, 2.0, 0.5, 0.0], [0.0, 10.0, 20.0, 30.0, 35.0]) == pytest.approx(20.0 + 10.0 * (2.0 - 1.0) / 1.5)
  assert bem.planned_stop([10.0, 9.0], [0.0, 10.0]) is None
  assert bem.planned_stop([0.2, 0.0], [0.0, 1.0]) == 0.0
  assert bem.plan_distances([2.0, 2.0, 4.0], [0.0, 1.0, 2.0]) == pytest.approx([0.0, 2.0, 5.0])
  assert bem.plan_distances([1.0], [0.0]) is None and bem.plan_distances([1.0, 2.0], [0.0]) is None


def _stopping_model(stop_at):
  xs = [float(x) for x in range(0, 100, 5)]
  vx = [max(0.0, 10.0 * (1 - x / stop_at)) for x in xs]
  return SimpleNamespace(velocity=SimpleNamespace(x=vx), position=SimpleNamespace(x=xs))


def test_stop_line_shows_only_once_the_planned_stop_persists_and_no_lead_explains_it():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  for frame in range(ber.STOP_LINE_FRAMES):
    assert view.scene.stop_d is None, frame
    view._ingest_stop(_stopping_model(40.0), None)
  assert view.scene.stop_d == pytest.approx(36.0, abs=1.0)
  idle = SimpleNamespace(present=False, dRel=0.0)
  lead = SimpleNamespace(leadOne=SimpleNamespace(present=True, dRel=40.0), leadTwo=idle)
  view._ingest_stop(_stopping_model(40.0), lead)
  assert view.scene.stop_d is None, 'a lead just past the stop is what it stops for'
  for _ in range(ber.STOP_LINE_FRAMES):
    view._ingest_stop(_stopping_model(4.0), None)
  assert view.scene.stop_d is None, 'too close: the car is already stopping there'


def test_plan_accel_lands_on_the_grid_by_distance_and_tints_the_path():
  from openpilot.selfdrive.modeld.constants import ModelConstants
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  t = ModelConstants.T_IDXS
  plan = SimpleNamespace(speeds=[10.0] * len(t), accels=[-2.0 if ti > 3 else 0.5 for ti in t])
  grid = np.arange(0.0, 150.0, 1.0)
  accel = ber.plan_accel_on_grid(plan, grid)
  assert accel[grid == 10.0][0] == pytest.approx(0.5) and accel[grid == 80.0][0] == pytest.approx(-2.0)
  assert np.isnan(accel[grid > 102.0]).all(), 'nothing past where the plan reaches'
  assert ber.plan_accel_on_grid(SimpleNamespace(speeds=[], accels=[]), grid) is None
  view, _ = _renderer_with_scene()
  view.scene.engaged, view.scene.experimental = True, False
  view.scene.plan_accel = np.interp(view.scene.grid, grid, np.nan_to_num(accel))
  assert view._per_vertex_path(view.scene)
  rows = view._path_rows(view.scene, np.linspace(0, 1, 3), np.array([-2.0, 0.0, 1.0]))
  assert rows[0, 0] > rows[0, 2] and tuple(rows[2, :3]) == ber.THROTTLE[0], 'warm where it slows, violet elsewhere'
  assert tuple(rows[1]) == tuple(rows[2]), 'speeding up keeps the normal path colour'
  view.scene.plan_accel = np.full(view.scene.grid.shape, 0.2)
  assert not view._per_vertex_path(view.scene), 'a gentle plan leaves the path one colour'


def test_the_path_ends_at_the_stop_line():
  view, _ = _renderer_with_scene()
  view.scene.leads, view.scene.lead_one_d = [], None
  assert view._path_end(view.scene, 200.0) > 40.0
  view.scene.stop_d = 32.0
  assert view._path_end(view.scene, 200.0) == pytest.approx(32.0)


def _nav(distance, modifier='right', maneuver='turn', lanes=(), arrived=False):
  from openpilot.starpilot.ui.navigation_state import NavigationDisplay
  return NavigationDisplay(('s', 1), 'Turn', maneuver, modifier, distance, 500.0, 60.0, arrived, lanes=lanes)


def _nav_view():
  view, _ = _renderer_with_scene()
  view.scene.draw_distance = 120.0
  return view, view._reference(RECT.height, 120.0)


def _fan_points(ops):
  return np.concatenate([_op_points(op) for op in ops])


def test_nav_bend_reads_both_spellings():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import nav_bend
  assert nav_bend('slight right') == nav_bend('slightRight') > 0 > nav_bend('left')
  assert nav_bend('straight') == 0.0 and nav_bend('none') is None and nav_bend(None) is None


def test_upright_chevrons_point_toward_the_turn(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, reference = _nav_view()
  strokes = []
  monkeypatch.setattr(ber.rl, 'draw_spline_segment_bezier_cubic', lambda tail, shoulder, nose, tip, width, color:
                      strokes.append((tip.x - tail.x, nose.x, tip.x, color)))
  for modifier, sign in [('left', -1), ('right', 1)]:
    view.navigation = _nav(40., modifier)
    view._advance_maneuver()
    view._turn_chevrons(RECT, reference.view)
    assert len(strokes) == 24
    assert all(dx * sign > 0 and nose == tip and color.b > color.r > color.g for dx, nose, tip, color in strokes)
    strokes.clear()
  view.navigation = None
  view._advance_maneuver()
  view._turn_chevrons(RECT, reference.view)
  assert not strokes


def test_exit_progresses_between_fixes_and_eases_updated_distance():
  from dataclasses import replace
  view, _ = _nav_view()
  now = [0.]
  view.clock = lambda: now[0]
  view.scene.v_ego = 25.
  view.navigation = _nav(200., maneuver='off ramp')
  view._advance_maneuver()
  for i in range(1, 11):
    now[0] = i / 10
    view._advance_maneuver()
    assert view._maneuver.distance == pytest.approx(200 - 25 * now[0])
  view.navigation = replace(view.navigation, distance_m=165.)
  now[0] += 0.1
  view._advance_maneuver()
  assert 165 < view._maneuver.distance < 172.5


def test_lane_arrows_are_painted_in_the_lanes_before_the_maneuver():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, reference = _nav_view()
  now = [0.]
  view.clock = lambda: now[0]
  view.scene.v_ego = 10.
  edge = np.where(np.isfinite(view.scene.grid), 1.0, np.nan)
  lanes = ((False, ('left',), ''), (True, ('straight', 'right'), 'right'), (False, ('straight',), ''))

  def ops(lanes):
    for _ in range(50):
      now[0] += .05
      view.navigation = _nav(70.0, 'straight', lanes=lanes)
      view.scene.edges = [edge * -6.6, edge * 6.6]
      view._advance_maneuver()
      view._guide_lanes()
    return _draw_ops(view._nav_arrows(view.scene, reference))
  painted = ops(lanes)
  bright = [op for op in painted if op[-1].a > 200]
  assert bright and len(bright) < len(painted), 'only the lane to be in is bright'
  assert np.abs(_fan_points(bright)[:, 1]).max() < 1.85, 'and it is the middle one, the whole arrow'
  assert _fan_points(painted)[:, 0].max() < 70.0 + ber.NAV_LANE_LENGTH, 'lanes come before the turn'
  assert ops(lanes[:1]) == [], 'one lane is no guidance'


def test_route_remains_visible_on_the_road_and_dashes_without_alignment():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.starpilot.ui import birds_eye_map as bm
  view, _ = _nav_view()
  edge = np.where(np.isfinite(view.scene.grid), 1.0, np.nan)
  view.scene.edges = [edge * -5.4, edge * 5.4]
  forward = np.arange(0.0, 41.0, 4.0)
  on_road = np.column_stack((forward, np.zeros_like(forward)))
  ramp = np.column_stack((np.arange(40.0, 81.0, 4.0), np.linspace(1.0, 25.0, 11)))
  line = np.concatenate((on_road, ramp))
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((bm.LINK, line),), bm.segments_of([(bm.LINK, line)]))
  view._map_locked = True
  ops = view._route_ops(view.scene, anchor, (0.0, 0.0, 0.0), 0.0, 0.0, 120.0)
  assert len(ops) == 1 and ops[0][0] is ber._raw.DrawTriangleStrip
  centre = _op_points(ops[0]).reshape(-1, 2, 2).mean(axis=1)
  assert centre[:, 1].min() == pytest.approx(0), 'route continues through the model road'
  assert (centre[:, 1] > 20.0).any(), 'the ramp beyond the edge is lit'
  view._map_locked = False
  assert len(view._route_ops(view.scene, anchor, (0.0, 0.0, 0.0), 0.0, 0.0, 120.0)) > 1
  assert view._route_approximate


def test_the_route_shows_how_it_drives_and_marks_what_is_not_known():
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.starpilot.navigation import traffic
  from openpilot.starpilot.ui import birds_eye_map as bm
  view, _ = _nav_view()
  line = np.array([[-20.0, 0.0], [30.0, 0.0], [90.0, 0.0]])
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((bm.LINK, line),), bm.segments_of([(bm.LINK, line)]), places=(np.array([4.0, 5.0, 6.0]),))
  view._map_locked = True
  plain = _nav(70.0)

  def drawn(drives):
    view.navigation = replace(plain, traffic=drives)
    out = []
    for op in view._route_ops(view.scene, anchor, (0.0, 0.0, 0.0), 0.0, 0.0, 100.0):
      x = _op_points(op)[:, 0]
      out.append(((op[3].r, op[3].g, op[3].b), round(float(x.min())), round(float(x.max()))))
    return out
  levels = ((4.6, traffic.CLEAR), (5.0, traffic.UNKNOWN), (5.5, traffic.SLOW), (9.0, traffic.JAM))
  got = drawn(levels)
  assert [rgb for rgb, _, _ in got] == [ber.TRAFFIC_RGB[level] for _, level in levels]
  assert len({rgb for rgb, _, _ in got}) == 4
  assert [x for _, _, x in got] == [10, 30, 60, 90] and [x for _, x, _ in got][1:] == [10, 30, 60], 'without a gap or an overlap'
  whole, = drawn(())
  assert whole[0] == ber.GPU_ROUTE_RGB, 'a route that says nothing about traffic looks as it did'
  assert drawn(((9.0, traffic.JAM),)) == [(ber.TRAFFIC_RGB[traffic.JAM], *whole[1:])], 'and nothing stays of the colors before'
  view._map_locked = False
  approximate = drawn(levels)
  assert view._route_approximate and len({rgb for rgb, _, _ in approximate}) == 1, 'a route that may be on another road shows none'


def test_a_cut_route_knows_where_it_is_in_the_whole_one():
  from openpilot.starpilot.navigation.road_tiles import world_xy
  from openpilot.starpilot.ui import birds_eye_map as bm
  route = tuple((36.0 + i * 0.01, -115.0) for i in range(5))  # 1.1 km apart
  anchor = bm.route_anchor(route, *world_xy(36.015, -115.0))
  (_, line), = anchor.lines
  places, = anchor.places
  assert len(places) == len(line) and places[1:-1].tolist() == [1.0, 2.0]
  assert places[[0, -1]] == pytest.approx([0.15, 2.85], abs=0.01), '1.5 km either side of a point between the second and the third'


def test_exit_sign_uses_navigation_range_and_accepts_unnumbered_off_ramps(monkeypatch):
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, reference = _nav_view()
  drawn = []
  monkeypatch.setattr(view.text, 'draw', lambda text, *args: drawn.append(text), raising=False)
  monkeypatch.setattr(view.text, 'measure', lambda text, size: (len(text) * size * 0.5, size), raising=False)
  monkeypatch.setattr(ber.rl, 'draw_rectangle_rounded', lambda *args: None)
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda *args: None)
  view.navigation = replace(_nav(50.0, 'slight right', 'off ramp'), exit='42')
  view._advance_maneuver()
  view._exit_sign(view.scene, RECT, reference.view)
  assert drawn == ['EXIT 42']
  view.scene.draw_distance = 20.0
  view.navigation = _nav(50.0, 'slight right', 'off ramp')
  drawn.clear()
  view._advance_maneuver()
  view._exit_sign(view.scene, RECT, reference.view)
  assert drawn == ['EXIT']
  for nav in (_nav(50.0, 'right', 'turn'), replace(_nav(0.0), exit='42'), replace(_nav(50.0, arrived=True), exit='42')):
    drawn.clear()
    view.navigation = nav
    view._advance_maneuver()
    view._exit_sign(view.scene, RECT, reference.view)
    assert drawn == [], nav


def test_curve_mark_hides_a_curve_that_would_not_slow_the_car():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  view.scene.v_ego = 25.0
  view.ingest(curve=ber.CurveMark(55.0, 40.0, False, True))
  assert not view._curve_shown(view.scene), 'a 123 mph curve while doing 56 mph is not shown'
  view.ingest(curve=ber.CurveMark(18.0, 40.0, False, False))
  assert view._curve_shown(view.scene), 'a curve below the current speed is shown'
  view.scene.v_ego = 10.0
  view.ingest(curve=ber.CurveMark(18.0, 40.0, True, True))
  assert view._curve_shown(view.scene), 'a controlling curve is always shown'


def test_ego_brake_lights_follow_openpilot_braking():
  view, _ = _renderer_with_scene()
  car = SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=False, vEgo=20.0, aEgo=-0.2, brakePressed=False)
  view.ingest(None, None, car)
  assert not view.scene.braking
  view.ingest(None, None, car, op_accel=-1.0)
  assert view.scene.braking, 'openpilot commanding a stop lights them'
  view.ingest(None, None, SimpleNamespace(**{**vars(car), 'aEgo': -0.9}))
  assert view.scene.braking, 'a measured deceleration lights them'


def test_path_rails_taper_and_aligned_route_shows_on_both_sides():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  _, path = _layers(view)
  rails = [_op_points(op).reshape(-1, 2, 2) for op in path.curve_edge[:2]]
  for rail in rails:
    assert np.linalg.norm(rail[0, 1] - rail[0, 0]) > 0.0
    np.testing.assert_allclose(rail[-1, 0], rail[-1, 1])
  anchor = SimpleNamespace(lines=[(0, np.array([[-20.0, 0.0], [90.0, 0.0]]))])
  view._map_locked = True
  route, = view._route_ops(view.scene, anchor, (0.0, 0.0, 0.0), 0.0, 0.0, 100.0)
  assert (route[3].r, route[3].g, route[3].b) == ber.GPU_ROUTE_RGB
  points = _op_points(route)
  assert points[:, 1].min() < -ber.PATH_WIDTH / 2 and points[:, 1].max() > ber.PATH_WIDTH / 2
  assert not view._route_approximate


def test_route_matches_offset_road_and_ignores_cross_street():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  route = np.column_stack((np.arange(40.0), np.zeros(40)))
  crossing = np.array([[[20., -30.], [20., 30.]]])
  parallel = np.array([[[0., 3.], [39., 3.]]])
  matched, = BirdsEyeRenderer._match_route([route], [parallel, crossing])
  np.testing.assert_allclose(matched, route + [0., 3.])
  unmatched, = BirdsEyeRenderer._match_route([route], [crossing])
  np.testing.assert_array_equal(unmatched, route)


def test_turn_marker_stays_at_the_same_map_point_as_the_car_moves():
  from dataclasses import replace
  view, reference = _nav_view()
  view.navigation = _nav(30.)
  view._advance_maneuver()
  anchor = SimpleNamespace(lines=[(0, np.array([[-10., 0.], [20., 0.], [20., 40.]]))])
  view._route_ops(view.scene, anchor, (0., 0., 0.), 0., 0., reference.view.x_max)
  initial = view._turn_position.copy()
  view.navigation = replace(view.navigation, distance_m=20.)
  view._advance_maneuver()
  view._route_ops(view.scene, anchor, (5., 0., 0.), 0., 0., reference.view.x_max)
  np.testing.assert_allclose(view._turn_position, initial - [5., 0.], atol=1e-6)


def test_highway_exit_sign_appears_early_at_the_far_edge_and_glides_in_slowly(monkeypatch):
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, reference = _nav_view()
  now = [0.]
  view.clock = lambda: now[0]
  view.scene.v_ego = 30.
  feet = []
  monkeypatch.setattr(view.text, 'draw', lambda *args: None, raising=False)
  monkeypatch.setattr(view.text, 'measure', lambda text, size: (len(text) * size * 0.5, size), raising=False)
  monkeypatch.setattr(ber.rl, 'draw_rectangle_rounded', lambda *args: None)
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda x, y, w, h, c: feet.append(y + h))
  view.navigation = replace(_nav(800.0, 'slight right', 'off ramp'), exit='42')
  view._advance_maneuver()
  assert not view._maneuver.horizon, 'too far for the turn guidance'
  view._exit_sign(view.scene, RECT, reference.view)
  assert feet, '800 m out at 30 m/s (27 s) the exit sign is already up'
  far = feet[-1]
  for i in range(1, 151):  # 15 s of driving: 450 m of road
    now[0] = i / 10
    view._advance_maneuver()
  view._exit_sign(view.scene, RECT, reference.view)
  assert far < feet[-1], 'it comes closer'
  assert view._maneuver.exit_horizon == pytest.approx(800.0)
  view.navigation = replace(_nav(3000.0, 'slight right', 'off ramp'), exit='43')
  view._advance_maneuver()
  feet.clear()
  view._exit_sign(view.scene, RECT, reference.view)
  assert not feet, 'not miles ahead'


def test_exit_sign_does_not_sway_with_the_far_road_edge(monkeypatch):
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, reference = _nav_view()
  view.scene.v_ego = 25.
  now = [1.]
  view.clock = lambda: now[0]
  monkeypatch.setattr(ber.rl, 'draw_rectangle_rounded', lambda *args: None)
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda *args: None)
  view.navigation = replace(_nav(700., 'slight right', 'off ramp'), exit='42')
  sides, edges = [], []
  for i in range(300):
    now[0] += .05
    edges.append(6. + 2. * math.sin(i / 20))  # the model's edge sways two meters either way every six seconds
    view.scene.edges = [np.full_like(view.scene.grid, -6.), np.full_like(view.scene.grid, edges[-1])]
    view._advance_maneuver()
    view._exit_sign(view.scene, RECT, reference.view)
    sides.append(view._exit_y[1])
  assert np.ptp(sides[100:]) < .35 * np.ptp(edges)
  assert min(np.subtract(sides, edges)) > 0., 'and it never stands on the road'


def test_exit_stays_on_approach_through_route_refresh_and_edge_jumps(monkeypatch):
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, reference = _nav_view()
  view.scene.v_ego = 22.
  now = [1.]
  view.clock = lambda: now[0]
  feet = []
  monkeypatch.setattr(ber.rl, 'draw_rectangle_rounded', lambda *args: None)
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda x, y, w, h, color: feet.append((x, y+h)))
  view.navigation = replace(_nav(285., 'slight right', 'off ramp'), exit='42')
  distances = []
  for i in range(110):
    now[0] += 1/11
    if i % 11 == 0:
      view.navigation = replace(view.navigation, text=f'Exit 42 in {i}', distance_m=285.-22*(i//11),
                                route=((1., 2.), (3., float(i))))
    if i == 60:
      view.scene.edges = [np.full_like(view.scene.grid, -6.), np.full_like(view.scene.grid, 50.)]
    if i == 61:
      view.scene.edges = []
    view._advance_maneuver()
    view._exit_sign(view.scene, RECT, reference.view)
    distances.append(view._maneuver.distance)
  assert view._maneuver.exit_horizon == 285.
  assert max(np.diff(distances)) <= 0
  assert len(feet) == 110 and feet[-1][1] > feet[0][1]
  assert np.max(np.abs(np.diff(feet, axis=0)[:, 0])) <= RECT.width * .22 / 11 + 1
  view.navigation = replace(view.navigation, exit='43', distance_m=2000.)
  view._advance_maneuver()
  assert view._exit_foot is None and not view._maneuver.exit_horizon


def test_the_lane_the_car_is_in_makes_a_fork_surer_or_less_so():
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.onroad.birds_eye_road import OwnRoad
  from openpilot.starpilot.ui import birds_eye_map as bm
  ramp = np.array([[20.0, 0.0], [60.0, 4.0], [100.0, 14.0], [200.0, 60.0]])

  def driven(side, way=1.0):
    """m driven until the ramp, to the right (way 1) or the left, replaces the road straight on, with the lane along the ramp."""
    view, _ = _nav_view()
    lines = [(bm.LINK, np.array([[-100.0, 0.0], [20.0, 0.0], [300.0, 0.0]])), (bm.LINK, ramp * (1.0, way))]
    anchor = bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines))
    placed = [(anchor, (0.0, 0.0, 0.0))]
    view._own_road = OwnRoad()
    view._own_road.follow(placed, 0, 0, bm.LINK, 0.0)
    view._map_turn_doubt, view._map_other_at, view._lane_split = 0.0, 0.0, SimpleNamespace(side=side)
    middle = np.interp(view.scene.grid, *(ramp * (1.0, way)).T)
    scene = SimpleNamespace(grid=view.scene.grid, lanes=[middle + y for y in (-5.4, -1.8, 1.8, 5.4)], draw_distance=95.0, v_ego=20.0)
    for i in range(200):
      if (road := view._other_road(scene, placed, i * 0.05)) is not None:
        assert view._own_road.beside(placed, road, 0.0, 80.0) * way > 5.0
        return i * 0.05 * 20.0
    return math.inf
  plain = driven(0)
  assert plain == pytest.approx(20.0, abs=6.0)
  for way in (1.0, -1.0):
    assert driven(way, way) == pytest.approx(plain / 2, abs=1.5) and driven(-way, way) == pytest.approx(plain * 2, abs=2.0)
