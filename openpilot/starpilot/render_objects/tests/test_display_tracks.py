import math
from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.render_objects import channel
from openpilot.starpilot.render_objects.classes import HEADLIGHTS, TAILLIGHTS, TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.render_objects.detect import Box, Letterbox, observed_lamp, vehicle_lights
from openpilot.starpilot.render_objects.display_tracks import DisplayTracks
from openpilot.starpilot.render_objects.memory import ObjectMemory

DT = 0.05


def _shown(tid, x, y, vx=0., vy=0., moving=False, score=0.9, unseen=0., face=0):
  return SimpleNamespace(track_id=tid, x=x, y=y, vx=vx, vy=vy, moving=moving, score=score, unseen=unseen, face=face,
                         crossing=0)


def _track(tid, t, x, y, missed_frames=0, superseded=False):
  return SimpleNamespace(track_id=tid, last_seen=t, age_s=0., rx=x, ry=y, missed_frames=missed_frames, superseded=superseded)


def _drive(frames, v_ego=0., yaw=0.):
  """frames: [(t, [(tid, x, y, heading, vx, vy, face)])] with a fresh camera sighting every third frame."""
  d = DisplayTracks()
  out = []
  for k, (t, cars) in enumerate(frames):
    fresh = k % 3 == 0
    shown = [_shown(tid, x, y, vx, vy, math.hypot(vx, vy) >= 3., unseen=0. if fresh else DT * (k % 3), face=face)
             for tid, x, y, h, vx, vy, face in cars]
    tracks = [_track(tid, t if fresh else t - DT * (k % 3), x, y) for tid, x, y, h, vx, vy, face in cars]
    proposals = [(1., (x, y, h), tid) for tid, x, y, h, vx, vy, face in cars]
    out.append(d.update(proposals, shown, t, v_ego, yaw, (), tracks))
  return out


def _headings(out):
  return [[h for _, (_, _, h), _ in frame] for frame in out]


def test_a_parked_car_does_not_flip_when_its_proposal_toggles():
  frames = []
  for k in range(60):
    h = 0. if (k // 3) % 2 == 0 else -math.pi / 2
    frames.append((k * DT, [(7, 20., 4., h, 0., 0., 0)]))
  hs = [f[0] for f in _headings(_drive(frames)) if f]
  assert hs and all(abs(h) < 0.05 for h in hs)


def test_an_oncoming_car_faces_us_once_its_motion_is_clear():
  frames = [(k * DT, [(3, 40. - 20. * k * DT, -3.5, 0., -10., 0., 0)]) for k in range(40)]
  out = _drive(frames, v_ego=10.)
  shown = [f for f in _headings(out) if f]
  assert shown, 'the car is drawn'
  assert abs(abs(shown[-1][0]) - math.pi) < 0.1
  flips = sum(abs(math.remainder(b[0] - a[0], math.tau)) > 1. for a, b in zip(shown, shown[1:], strict=False))
  assert flips == 0, 'it is not drawn the wrong way first'


def test_headlights_turn_a_stopped_car_towards_us():
  frames = [(k * DT, [(4, 30., -4., 0., 0., 0., 3)]) for k in range(30)]
  shown = [f for f in _headings(_drive(frames)) if f]
  assert shown and all(abs(abs(h[0]) - math.pi) < 0.1 for h in shown)


def test_taillights_keep_a_stopped_car_facing_away():
  frames = [(k * DT, [(4, 30., 4., math.pi, 0., 0., -3)]) for k in range(30)]
  shown = [f for f in _headings(_drive(frames)) if f]
  assert shown and all(abs(h[0]) < 0.1 for h in shown)


def test_a_car_that_returns_as_a_new_track_keeps_its_body():
  frames = [(k * DT, [(1, 25., 3., 0., 0., 0., 0)]) for k in range(30)]
  frames += [(k * DT, []) for k in range(30, 33)]
  frames += [(k * DT, [(2, 25.3, 3.1, 0., 0., 0., 0)]) for k in range(33, 45)]
  out = _drive(frames)
  keys = {key for frame in out for _, _, key in frame}
  assert len(keys) == 1
  assert all(frame for frame in out[10:]), 'no gap while the track is replaced'


def test_a_one_frame_box_is_never_drawn():
  frames = [(0., [(9, 30., 2., 0., 0., 0., 0)])] + [(k * DT, []) for k in range(1, 30)]
  assert not any(_drive(frames))


def test_a_car_unseen_right_in_front_of_the_camera_fades():
  d = DisplayTracks()
  for k in range(80):
    t = k * DT
    unseen = max(0., t - 1.)
    shown = [_shown(5, 20., 0.5, unseen=unseen)]
    out = d.update([(1., (20., 0.5, 0.), 5)], shown, t, 0., 0., (), [_track(5, min(t, 1.), 20., 0.5)])
  assert not out


def test_a_held_car_never_covers_a_lead():
  d = DisplayTracks()
  for k in range(30):
    d.update([(1., (20., 0., 0.), 5)], [_shown(5, 20., 0.)], k * DT, 0., 0., (), [_track(5, k * DT, 20., 0.)])
  out = d.update([], [], 30 * DT, 0., 0., [(19., 0.2, 0.)], [])
  assert not out


def _night(lamps, body=20):
  patch = np.full((20, 40, 3), body, np.uint8)
  for (r, c), color in lamps:
    patch[r:r + 2, c:c + 2] = color
  return patch


def test_vehicle_lights_reads_lit_lamps_only_on_dark_cars():
  white, red = (255, 255, 255), (30, 30, 220)
  assert vehicle_lights(_night([((14, 4), white), ((14, 34), white)])) == HEADLIGHTS
  assert vehicle_lights(_night([((14, 4), red), ((14, 34), red)])) == TAILLIGHTS
  assert vehicle_lights(_night([((14, 4), white), ((14, 34), red)])) == 0
  assert vehicle_lights(_night([((14, 4), white), ((14, 34), white)], body=150)) == 0, 'daylight'
  assert vehicle_lights(np.full((20, 40, 3), 255, np.uint8)) == 0, 'a white car is not a lamp'


def test_observed_lamp_skips_cars_cut_by_the_image_edge():
  host = np.zeros((1, 3, 40, 80), np.uint8)
  host[0, :, 30:32, 10:12] = 255
  host[0, :, 30:32, 40:42] = 255
  lb = Letterbox(80, 40, 1., 1.)
  assert observed_lamp(host, lb, Box(VEHICLE, .8, 5, 15, 50, 38)) == HEADLIGHTS
  assert observed_lamp(host, lb, Box(VEHICLE, .8, 0, 15, 50, 38)) == 0


def test_the_channel_keeps_vehicle_lamps_apart_from_signal_colours(tmp_path):
  path = str(tmp_path / 'ch')
  seen = [channel.Seen(VEHICLE, .9, 20., 1., lamp=HEADLIGHTS), channel.Seen(VEHICLE, .9, 30., 1., lamp=1),
          channel.Seen(TRAFFIC_LIGHT, .9, 30., 1., lamp=HEADLIGHTS), channel.Seen(TRAFFIC_LIGHT, .9, 30., 3., lamp=2)]
  channel.publish(seen, stamp_ns=1, frame_id=1, path=path)
  with open(path, 'rb') as f:
    frame = channel._parse(f.read())
  assert frame is not None
  assert [o.lamp for o in frame.objects] == [HEADLIGHTS, 0, 0, 2]


def test_memory_counts_lamp_votes_on_a_car():
  m = ObjectMemory()
  for k in range(6):
    t = k * 0.15
    m.advance(t, 0., 0.)
    m.observe(t, k, [channel.Seen(VEHICLE, .9, 20., 1., lamp=HEADLIGHTS if k < 5 else TAILLIGHTS)])
  shown = m.visible(0.9)
  assert shown and shown[0].face == 3


def test_suppressed_and_expired_crossing_tracks_do_not_coast_twice():
  for tid in (7, -1):
    display = DisplayTracks()
    for i in range(12):
      now = i * .1
      raw = [_track(tid, now, 12., 4.)] if tid > 0 else []
      bodies = display.update([(1., (12., 4., 0.), tid)], [_shown(tid, 12., 4.)], now, 0., 0., tracks=raw)
    assert bodies
    if tid > 0:
      # Shown but unproposed: a brief fade in place.
      faded = display.update([], [_shown(tid, 12., 4.)], now + .05, 0., 0., tracks=raw)
      assert len(faded) == 1 and .6 < faded[0][0] < .9 and faded[0][1][:2] == (12., 4.)
      # Tracked but not shown: no copy.
      assert not display.update([], [], now + .1, 0., 0., tracks=raw)
    else:
      assert not display.update([], [], now + .1, 0., 0., tracks=raw)


def test_a_car_claimed_by_a_crossing_profile_leaves_no_copy():
  display = DisplayTracks()
  for i in range(12):
    raw = [_track(7, i * .1, 20., 0.)]
    display.update([(1., (20., 0., 0.), 7)], [_shown(7, 20., 0.)], i * .1, 0., 0., tracks=raw)
  for k in range(1, 8):
    now = 1.1 + k * .05
    bodies = display.update([(1., (27., 6., 1.57), -1)], [_shown(-1, 27., 6.)], now, 0., 0., tracks=raw)
    assert len(bodies) <= 1


def test_a_hidden_car_fades_back_in_instead_of_popping():
  display = DisplayTracks()
  raw = [_track(7, 0., 12., 4.)]
  for i in range(12):
    bodies = display.update([(1., (12., 4., 0.), 7)], [_shown(7, 12., 4.)], i * .1, 0., 0., tracks=raw)
  assert bodies[0][0] == 1.
  assert not display.update([], [_shown(7, 12., 4.)], 1.5, 0., 0., tracks=raw)
  alphas = [display.update([(1., (12., 4., 0.), 7)], [_shown(7, 12., 4.)], 1.5 + k * .05, 0., 0., tracks=raw)[0][0]
            for k in range(1, 7)]
  assert alphas[0] < .25 and alphas == sorted(alphas) and alphas[-1] == 1.


def test_a_noisy_range_eases_in_instead_of_jumping():
  display = DisplayTracks()
  xs = []
  for i in range(40):
    x = 40. if i < 20 else 43.
    out = display.update([(1., (x, 3., 0.), 7)], [_shown(7, x, 3.)], i * .08, 0., 0., tracks=[_track(7, i * .08, x, 3.)])
    xs.append(out[0][1][0] if out else math.nan)
  steps = np.diff(xs[15:])
  assert steps.max() < .7 and abs(xs[-1] - 43.) < .2


def test_a_moving_car_keeps_up_with_its_track_between_sightings():
  display = DisplayTracks()
  for i in range(30):
    t = i * .08
    x = 30. + 5. * t
    out = display.update([(1., (x, 3., 0.), 7)], [_shown(7, x, 3., vx=25., moving=True)], t, 20., 0., tracks=[_track(7, t, x, 3.)])
  assert abs(out[0][1][0] - x) < .3


def test_a_doubted_car_dims_while_a_replaced_one_drops():
  for superseded in (False, True):
    display = DisplayTracks()
    for i in range(12):
      now = i * .1
      assert display.update([(1., (30., 4., 0.), 7)], [_shown(7, 30., 4.)], now, 0., 0., tracks=[_track(7, now, 30., 4.)]) or i < 6
    hidden = [_track(7, now, 30., 4., missed_frames=3, superseded=superseded)]
    bodies = display.update([], [], now + .08, 0., 0., tracks=hidden)
    assert (len(bodies) == 0) if superseded else (.6 < bodies[0][0] < 1.)
    assert not display.update([], [], now + .5, 0., 0., tracks=hidden)


def test_a_lost_car_of_unknown_motion_paces_us_on_a_fast_road():
  display = DisplayTracks()
  for i in range(12):
    now = i * .1
    display.update([(1., (30., 4., 0.), 7)], [_shown(7, 30., 4.)], now, 25., 0., tracks=[_track(7, now, 30., 4.)])
  before = display.update([(1., (30., 4., 0.), 7)], [_shown(7, 30., 4.)], now + .05, 25., 0., tracks=[_track(7, now, 30., 4.)])
  after = display.update([], [], now + .25, 25., 0.)
  assert abs(after[0][1][0] - before[0][1][0]) < .1


def _circling(turn_rate, frames=50, speed=8.):
  """A car starting along our road and turning off it at turn_rate; its proposal keeps saying the road's direction."""
  out, x, y, h = [], 20., 3., 0.
  for k in range(frames):
    out.append((k * DT, [(7, x, y, 0., speed * math.cos(h), speed * math.sin(h), 0)]))
    x, y = x + speed * math.cos(h) * DT, y + speed * math.sin(h) * DT
    h += turn_rate * DT
  return out, h


def test_a_car_turning_off_the_road_turns_its_body_with_its_motion():
  frames, course = _circling(.35)
  hs = [f[0] for f in _headings(_drive(frames)) if f]
  assert .6 < course < .95 and abs(hs[-1] - course) < .3, 'long before its motion is 40 degrees off the road'
  assert max(abs(b - a) for a, b in zip(hs, hs[1:], strict=False)) < .13, 'it turns, it does not snap'


def test_a_car_keeping_its_lane_stays_on_the_roads_direction():
  rng = np.random.default_rng(2)
  frames = [(k * DT, [(7, 20. + 8. * k * DT + rng.normal(0, .15), 3. + rng.normal(0, .08), 0., 8., 0., 0)]) for k in range(80)]
  assert all(abs(f[0]) < .06 for f in _headings(_drive(frames)) if f)
