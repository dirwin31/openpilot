"""Waze's turn box read off the CarPlay picture: what it reads, when it shows a step, and that nothing ever acts on it."""
import json
import threading
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

cv2 = pytest.importorskip('cv2')
from PIL import Image, ImageDraw, ImageFont

from openpilot.common.basedir import BASEDIR
from openpilot.starpilot.navigation.notification import Resolution
from openpilot.starpilot.navigation.phone import PhoneNavigationPublisher, read_phone_navigation, select_navigation
from openpilot.starpilot.system.phone_projection import guidance as g
from openpilot.starpilot.system.phone_projection import waze_screen as ws
from openpilot.starpilot.system.phone_projection.guidance_log import GuidanceLog
from openpilot.starpilot.system.phone_projection.waze_screen import Arrival, Screen, Turn, WazeGuidance, WazeReader, read_screen

W, H = 1280, 1440
MILE = 1609.344


def text(image, x, y, words, cap, weight='Bold', ink=255):
  font = ImageFont.truetype(f'{BASEDIR}/openpilot/selfdrive/assets/fonts/Inter-{weight}.ttf', round(cap / .727))
  canvas = Image.fromarray(image)
  ImageDraw.Draw(canvas).text((x, y - font.getbbox('H')[1]), words, ink, font=font)
  image[:] = np.array(canvas)


def mark(image, x, y, arrow, height, ink=255):
  names, _ = ws.arrows()
  drawn = arrow if isinstance(arrow, np.ndarray) else ARROWS[arrow]
  assert isinstance(arrow, np.ndarray) or arrow in names
  ys, xs = np.nonzero(drawn > 60)
  drawn = drawn[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
  drawn = cv2.resize(drawn, (round(drawn.shape[1] * height / drawn.shape[0]), height), interpolation=cv2.INTER_AREA)
  image[y:y + height, x:x + drawn.shape[1]] = (drawn * (ink / 255.)).astype(np.uint8)


RIGHT = ws._draw(np.vstack(([(.06, .94)], ws._bend((.06, .16), (.06, .68), (.56, .16)), [(.86, .16)])), .115, .22, .20)
UTURN = ws._draw(np.vstack(([(.6, .94)], ws._bend((.6, .05), (.6, .35), (.33, .08)), ws._bend((.06, .05), (.33, .08), (.06, .35)),
                            [(.06, .7)])), .115, .22, .18)
ARROWS = {'right': RIGHT, 'left': RIGHT[:, ::-1], 'straight': ws._draw([(.22, .94), (.22, .5), (.22, .02)], .13, .25, .20),
          'arrive': ws._flag()}


def picture(arrow='right', distance='0.2 mi', road='Maple Hollow Dr', lanes=(), card=('6:38', '4 min  0.9 mi'), dark=False, shift=0):
  """A CarPlay frame's luma, in video range, with the box where Waze puts it."""
  image = np.full((H, W), 30 if dark else 205, np.uint8)
  image[::90, :] = 60 if dark else 240
  left, right, top, bottom, r = 15 + shift, 634 + shift, 15, 165 + 75 * bool(road) + 90 * bool(lanes), 71
  cv2.rectangle(image, (left + r, top), (right - r, bottom), 0, -1)
  cv2.rectangle(image, (left, top + r), (right, bottom - r), 0, -1)
  for x in (left + r, right - r):
    for y in (top + r, bottom - r):
      cv2.circle(image, (x, y), r, 0, -1)
  if arrow is not None:
    mark(image, left + 45, 45, arrow, 92)
    text(image, left + 175, 68, distance, 48)
  y = 165
  for i, (direction, lit) in enumerate(lanes):
    mark(image, left + 60 + 130 * i, y, direction, 58, 255 if lit else 145)
  text(image, left + 45, y + 90 * bool(lanes), road, 37)
  if card:
    cv2.rectangle(image, (30, 1040), (530, 1250), 20 if dark else 250, -1)
    for row, words in enumerate(card):
      ink = Image.new('L', (W, H), 0)
      ink = np.array(ink)
      text(ink, 60, 1085 + 70 * row, words, 34, 'Regular')
      image[:] = np.maximum(image, ink) if dark else np.minimum(image, 255 - ink)
  return np.rint(image * (219 / 255) + 16).astype(np.uint8)


# ---- reading --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('dark', [False, True])
@pytest.mark.parametrize('arrow, distance, meters, road', [
  ('right', '0.2 mi', .2 * MILE, 'Maple Hollow Dr'), ('left', '450 ft', 137.16, 'W Quincy Pkwy'),
  ('left', '12 mi', 12 * MILE, 'I-815 N'), ('right', '75 ft', 22.86, 'E Jackrabbit Blvd'),
  ('right', '300 ft', 91.44, ''), ('straight', '1.6 km', 1600., 'Zephyr Rd')])
def test_reads_the_turn_box_on_either_map(arrow, distance, meters, road, dark):
  turn = read_screen(picture(arrow, distance, road, dark=dark)).turn
  assert (turn.arrow, turn.road) == (arrow, road)
  assert turn.distance == pytest.approx(meters)


@pytest.mark.parametrize('dark', [False, True])
def test_reads_the_arrival_card(dark):
  assert read_screen(picture(dark=dark)).arrival == Arrival(pytest.approx(.9 * MILE), 240.)
  assert read_screen(picture(dark=dark, card=('6:38', '1 h 5 min  52 mi'))).arrival == Arrival(pytest.approx(52 * MILE), 3900.)
  assert read_screen(picture(dark=dark, card=None)).arrival is None
  for minutes, miles in ((12, 5), (13, 13), (15, 15), (21, 18)):   # the gap after a 1 is nearly as wide as a space
    assert read_screen(picture(dark=dark, card=('6:38', f'{minutes} min  {miles} mi'))).arrival == Arrival(pytest.approx(miles * MILE), 60. * minutes)


def with_road(draw):
  """The usual picture with the street row drawn by draw(image) in full range."""
  image = np.zeros((H, W), np.uint8)
  draw(image)
  return np.maximum(picture(road=' '), np.rint(image * (219 / 255) + 16).astype(np.uint8))


@pytest.mark.parametrize('small', [27, 28, 30, 33])
@pytest.mark.parametrize('word', ['North', 'South', 'East', 'West'])
def test_reads_a_direction_in_small_capitals(word, small):
  def draw(image):   # freeway signs write a large N, then ORTH smaller on the same line
    text(image, 60, 165, word[0], 37)
    left = int(np.nonzero(image.any(0))[0].max()) + 4
    text(image, left, 165 + 37 - small, word[1:].upper(), small)
    text(image, int(np.nonzero(image.any(0))[0].max()) + 16, 165, 'HOV', 37)
  turn = read_screen(with_road(draw)).turn
  assert turn.road == f'{word} HOV' and turn.unread == ()


def shield(image, x, y, number, us=True):
  """A route sign: black on a white US outline, or white on a dimmer Interstate one with a white edge."""
  h, w = (54, 59) if us else (65, 76)
  top = [(.50, .05), (.40, .08), (.28, .08), (.19, .00), (.04, .17), (.09, .30), (.02, .48), (.01, .64), (.08, .79), (.22, .88), (.38, .92), (.50, 1.)]
  if not us:
    top = [(.50, .06), (.30, .06), (.14, .00), (.00, .30), (.04, .58), (.20, .82), (.50, 1.)]
  points = np.array(top + [(1. - px, py) for px, py in top[-2:0:-1]]) * (w - 1, h - 1) + (x, y)
  outline = [np.round(points).astype(np.int32)]
  cv2.fillPoly(image, outline, 255 if us else 110, cv2.LINE_AA)
  if not us:
    cv2.polylines(image, outline, True, 255, 3, cv2.LINE_AA)
  cap = 20 if us else 30
  font = ImageFont.truetype(f'{BASEDIR}/openpilot/selfdrive/assets/fonts/Inter-Bold.ttf', round(cap / .727))
  text(image, round(x + (w - font.getlength(number)) / 2), y + (h - cap) // 2, number, cap, ink=0 if us else 255)
  return x + w


@pytest.mark.parametrize('us, number, name', [(True, '95', 'US-95'), (True, '6', 'US-6'), (False, '15', 'I-15'), (False, '11', 'I-11')])
def test_reads_a_route_sign_before_the_direction(us, number, name):
  def draw(image):
    text(image, shield(image, 60, 150, number, us) + 20, 160, 'North', 37)
  turn = read_screen(with_road(draw)).turn
  assert turn.road == f'{name} North' and turn.unread == ()


def test_reads_two_route_signs_and_leaves_out_the_exit_side_tab():
  def draw(image):
    cv2.rectangle(image, (40, 150), (240, 214), 184, -1)
    text(image, 105, 165, 'LEFT', 34)
    shield(image, shield(image, 255, 150, '11', us=False) + 16, 154, '95')
  turn = read_screen(with_road(draw)).turn
  assert turn.road == 'I-11 / US-95' and turn.unread == ()


def test_reads_where_a_road_leads():
  def draw(image):
    text(image, 60, 142, 'to I-15 N » Lake', 37)
    text(image, 60, 187, 'Mead', 37)
  turn = read_screen(with_road(draw)).turn
  assert turn.road == 'to I-15 N toward Lake Mead' and turn.unread == ()


@pytest.mark.parametrize('body, ink', [(255, 0), (110, 255)])
def test_a_number_on_an_unknown_sign_keeps_only_its_number(body, ink):
  image = np.zeros((60, 60), np.uint8)
  cv2.rectangle(image, (2, 2), (57, 57), body, -1)
  font = ImageFont.truetype(f'{BASEDIR}/openpilot/selfdrive/assets/fonts/Inter-Bold.ttf', round(20 / .727))
  text(image, round(30 - font.getlength('95') / 2), 20, '95', 20, ink=ink)
  assert ws.read_shield(image) == '95'


def test_an_unclear_route_sign_is_never_guessed():
  image = np.zeros((60, 80), np.uint8)
  shield(image, 2, 2, '95')
  image[20:40, 10:32] = cv2.GaussianBlur(image, (0, 0), 6)[20:40, 10:32]
  assert ws.read_shield(image[2:56, 2:61]) == ''


@pytest.mark.parametrize('first', [True, False])
def test_a_sign_beside_a_street_name_does_not_lose_the_name(first):
  def draw(image):
    text(image, 130 if first else 60, 165, 'Maple Hollow', 37)
    left = 60 if first else int(np.nonzero(image.any(0))[0].max()) + 20
    cv2.rectangle(image, (left, 160), (left + 48, 206), 255, 3)
    text(image, left + 12, 173, '93', 20)
  turn = read_screen(with_road(draw)).turn
  assert turn.road == 'Maple Hollow' and len(turn.unread) == 1   # kept as a picture to learn from


def test_reads_lanes_and_drops_them_all_when_one_is_unknown():
  lanes = (('left', False), ('straight', False), ('right', True))
  assert read_screen(picture(lanes=lanes)).turn.lanes == lanes
  turn = read_screen(picture(lanes=((UTURN, False), *lanes[1:]))).turn
  assert turn.lanes == () and turn.arrow == 'right'


def test_an_unknown_arrow_is_never_guessed():
  turn = read_screen(picture(arrow=UTURN)).turn
  assert turn.arrow == '' and turn.unknown is not None and turn.road == 'Maple Hollow Dr'


def test_no_turn_without_a_settled_box_that_shows_a_distance():
  assert read_screen(np.full((H, W), 200, np.uint8)) == Screen()
  assert read_screen(np.full((H, W), 16, np.uint8)) == Screen()     # a black screen
  assert read_screen(picture(shift=120)).turn is None               # sliding in
  assert read_screen(picture(distance='Proceed')).turn is None
  assert read_screen(picture(arrow=None)).turn is None


# ---- showing --------------------------------------------------------------------------------------------------
class Timer:
  def __init__(self, delay, fn, args=()):
    self.daemon = False

  def start(self):
    pass


@pytest.fixture
def unit(tmp_path):
  clock = NS(now=time.monotonic_ns())
  publisher = PhoneNavigationPublisher(path=tmp_path / 'phone.json', mono_clock=lambda: clock.now)
  guidance = WazeGuidance(publisher=publisher, log=lambda m: None, timer=Timer, mono_clock=lambda: clock.now)

  def see(turn, arrival=None, seconds=1.):
    clock.now += int(seconds * 1e9)
    guidance.update(Screen(turn, arrival))
    return read_phone_navigation(clock.now, publisher.path)
  return NS(guidance=guidance, publisher=publisher, clock=clock, see=see, read=lambda: read_phone_navigation(clock.now, publisher.path))


MAPLE = Turn('right', 322., 'Maple Hollow Dr')


def test_a_step_shows_after_two_reads_and_its_distance_at_once(unit):
  assert unit.see(MAPLE) is None
  phone = unit.see(MAPLE, Arrival(1448., 240.))
  assert (phone['source'], phone['maneuverType'], phone['maneuverModifier']) == ('wazeScreen', 'turn', 'right')
  assert (phone['roadName'], phone['distanceMeters'], phone['remainingMeters'], phone['remainingSeconds']) == ('Maple Hollow Dr', 322., 1448, 240)
  assert unit.see(Turn('right', 161., 'Maple Hollow Dr'))['distanceMeters'] == 161.


def miles(tenths):
  return Turn('right', tenths * 160.9344, 'Maple Hollow Dr')


def test_a_mile_reading_that_just_changed_is_a_tenth_short(unit):
  unit.see(miles(4))
  assert 'junctionMeters' not in unit.see(miles(4))   # anywhere from 0.4 to 0.5 miles
  phone = unit.see(miles(3))
  assert (phone['distanceMeters'], phone['junctionMeters']) == (482.8, 643.7)
  later = unit.see(miles(3), Arrival(1448., 240.))    # new totals do not lose it
  assert (later['junctionMeters'], later['remainingSeconds']) == (643.7, 240)
  assert 'junctionMeters' not in unit.see(miles(1))   # a tenth went unseen: when it changed is not known
  assert 'junctionMeters' not in unit.see(Turn('right', 152.4, 'Maple Hollow Dr'))   # feet
  assert 'junctionMeters' not in unit.see(Turn('left', 321.9, 'Zephyr Rd'))
  assert 'junctionMeters' not in unit.see(Turn('left', 160.9344, 'Zephyr Rd'))       # a new step, then its second read


def test_the_real_distance_is_not_sent_again_after_a_long_stop(unit):
  unit.see(miles(4))
  unit.see(miles(4))
  assert unit.see(miles(3))['junctionMeters'] == 643.7
  unit.clock.now += 120_000_000_000
  unit.guidance._keep_alive()
  assert unit.read() is None
  phone = unit.see(miles(3))
  assert phone['distanceMeters'] == 482.8 and 'junctionMeters' not in phone


def test_one_odd_read_changes_nothing(unit):
  unit.see(MAPLE)
  unit.see(MAPLE)
  for odd in (Turn('', 322., 'Maple Hollow Dr'), Turn('right', 322., ''), Turn('right', 900., 'Maple Hollow Dr'), Turn('left', 80., 'Zephyr Rd')):
    assert unit.see(odd)['distanceMeters'] == 322.
    assert unit.see(MAPLE)['maneuverModifier'] == 'right'


def test_an_unchanged_distance_keeps_its_first_time_and_survives_a_long_stop(unit):
  unit.see(MAPLE)
  first = unit.see(MAPLE)
  # navigation counts down from here, so the same reading with a new arrival time must not start it again
  assert unit.see(MAPLE, Arrival(1448., 300.))['observed'] == first['observed']
  unit.clock.now += 120_000_000_000
  unit.guidance._keep_alive()
  assert unit.read() is None
  assert unit.see(MAPLE)['distanceMeters'] == 322.


def test_totals_follow_the_card_while_the_distance_stands_still(unit):
  unit.see(MAPLE)
  first = unit.see(MAPLE, Arrival(16093., 960.))
  later = unit.see(MAPLE, Arrival(14484., 900.), seconds=20)
  assert (later['remainingMeters'], later['remainingSeconds']) == (14484, 900)
  assert abs(later['observed'] - first['observed']) < 1000   # the countdown to the turn does not start again
  unit.clock.now += 5_000_000_000
  unit.guidance._keep_alive()
  assert abs(unit.read()['observed'] - first['observed']) < 1000 and unit.read()['remainingSeconds'] == 900
  assert unit.see(MAPLE)['sequence'] == later['sequence']    # nothing new, nothing sent
  assert 'remainingSeconds' not in unit.see(MAPLE, seconds=61)


def test_new_totals_do_not_interrupt_real_phone_guidance(unit):
  unit.see(MAPLE)
  unit.see(MAPLE, Arrival(1448., 240.))
  carplay = g.CarPlayGuidance(publisher=unit.publisher, log=lambda m: None, timer=Timer, mono_clock=lambda: unit.clock.now)
  carplay.step, carplay.position = {'maneuverType': 'turn', 'maneuverModifier': 'left', 'roadName': 'Zephyr Rd'}, {'distanceMeters': 90}
  carplay._publish()
  for seconds in (180., 120.):
    assert unit.see(MAPLE, Arrival(1300., seconds))['source'] == 'carPlay'


def test_the_box_may_hide_briefly_and_ends_the_step_when_gone(unit):
  unit.see(MAPLE)
  unit.see(MAPLE)
  for _ in range(4):
    assert unit.see(None) is not None
  assert unit.see(None) is None


def test_the_box_can_come_and_go_all_drive(unit):
  for _ in range(30):
    unit.see(MAPLE)
    assert unit.see(MAPLE) is not None
    unit.see(None)
    assert unit.see(None, seconds=5) is None
  assert unit.guidance.sessions == 1


def test_an_unknown_arrow_shows_no_direction(unit):
  unit.see(Turn('', 322., ''))
  phone = unit.see(Turn('', 322., ''))
  assert (phone['maneuverType'], phone['maneuverModifier'], phone['instruction']) == ('', '', 'Next turn')


def test_the_arrival_time_outlasts_a_card_that_could_not_be_read(unit):
  unit.see(MAPLE)
  unit.see(MAPLE, Arrival(1448., 240.))
  assert unit.see(Turn('right', 161., 'Maple Hollow Dr'))['remainingSeconds'] == 240
  assert 'remainingSeconds' not in unit.see(Turn('right', 61., 'Maple Hollow Dr'), seconds=90)


def test_an_unread_street_is_saved_once_but_never_a_destination(unit):
  saved = []
  unit.guidance.trace = NS(event=lambda *a, **k: None, distance_due=lambda: False, picture=saved.append, steps=0, published=0)
  row = np.full((40, 90), 200, np.uint8)
  for _ in range(3):
    unit.see(Turn('right', 322., 'Hollow Dr', unread=(row,)))
  assert len(saved) == 1
  for _ in range(3):
    unit.see(Turn('arrive', 161., 'Grandma', unread=(row,)))
  assert len(saved) == 1


def test_the_destination_stays_on_the_phone(unit):
  unit.see(Turn('arrive', 161., 'Grandma'))
  phone = unit.see(Turn('arrive', 161., 'Grandma'))
  assert phone['maneuverType'] == 'arrive' and 'Grandma' not in json.dumps(phone)


def test_real_phone_guidance_takes_over_at_once_and_is_not_interrupted(unit):
  unit.see(MAPLE)
  unit.see(MAPLE)
  carplay = g.CarPlayGuidance(publisher=unit.publisher, log=lambda m: None, timer=Timer, mono_clock=lambda: unit.clock.now)
  carplay.step, carplay.position = {'maneuverType': 'turn', 'maneuverModifier': 'left', 'roadName': 'Zephyr Rd'}, {'distanceMeters': 90}
  carplay._publish()
  assert unit.read()['source'] == 'carPlay'
  assert unit.see(Turn('right', 100., 'Maple Hollow Dr'))['source'] == 'carPlay'
  carplay._end()   # and Waze is back as soon as that route ends
  assert unit.see(Turn('right', 90., 'Maple Hollow Dr'))['source'] == 'wazeScreen'


def test_a_companion_app_pausing_between_prompts_keeps_its_place(unit):
  for sequence, active in ((1, True), (2, False)):
    unit.publisher.publish({'session': 'companion', 'sequence': sequence, 'active': active, 'ageMs': 0, 'source': 'googleMaps', 'instruction': 'Zephyr Rd'})
  unit.see(MAPLE)
  assert unit.see(MAPLE) is None


# ---- acting ---------------------------------------------------------------------------------------------------
class Messages(NS):
  def __getitem__(self, service):
    return self.data[service]


@pytest.mark.parametrize('verdict, acts', [('mapAligned', True), ('mapInferred', True), ('mapUnavailable', False),
                                           ('mapNoNearbyJunction', False), ('mapDifferentDirection', False), ('mapAmbiguous', False)])
def test_a_step_read_off_the_screen_is_acted_on_only_where_the_map_confirms_it(tmp_path, verdict, acts):
  now = time.monotonic_ns()
  drive = now - 60_000_000_000
  publisher = PhoneNavigationPublisher(path=tmp_path / 'phone.json', mono_clock=lambda: now)
  publisher.publish({'session': 's', 'sequence': 1, 'active': True, 'ageMs': 0, 'source': 'wazeScreen', 'instruction': 'Maple Hollow Dr',
                     'maneuverType': 'turn', 'maneuverModifier': 'right', 'distanceMeters': 30.})
  local_map = NS(resolve=lambda phone, **k: Resolution(verdict, 'turn', 'right', 30., now - 100), driven_since=lambda *a, **k: 0.)
  nav = select_navigation({'status': 'noDestination'}, read_phone_navigation(now, publisher.path), now_ns=now, drive_id=drive, local_map=local_map)
  assert nav['status'] == 'guiding' and nav['instruction']['distanceMeters'] == 30.
  assert nav['controlValid'] is acts

  from openpilot.cereal import custom, log
  from openpilot.starpilot.navigation.intent import cruise_ceiling, current_instruction, turn_desire
  services = ('starpilotNavigation', 'deviceState', 'carState', 'carControl')
  state = custom.StarPilotCarControl.new_message(navigation={**nav, 'version': 2})
  car = NS(canValid=True, canTimeout=False, gearShifter='drive', vEgo=8., leftBlinker=False, rightBlinker=True, leftBlindspot=False,
           rightBlindspot=False, steeringPressed=False, brakePressed=False, gasPressed=False, standstill=False)
  sm = Messages(valid=dict.fromkeys(services, True), alive=dict.fromkeys(services, True), logMonoTime=dict.fromkeys(services, now),
                data={'starpilotNavigation': state, 'deviceState': NS(started=True, startedMonoTime=drive), 'carState': car,
                      'carControl': NS(latActive=True, longActive=True)})
  CP = NS(openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, minSteerSpeed=0., brand='toyota', carFingerprint='X')
  assert (current_instruction(sm, now) is not None) is acts
  assert (turn_desire(sm, now, log.Desire.none, supported=True) != log.Desire.none) is acts
  assert (cruise_ceiling(sm, CP, now, 20.) is not None) is acts


# ---- in projectiond -------------------------------------------------------------------------------------------
class Client:
  def __init__(self, frames):
    self.frames, self.connected = list(frames), False

  def is_connected(self):
    return self.connected

  def connect(self, blocking):
    assert not blocking
    self.connected = True
    return True

  def recv(self, timeout_ms):
    assert timeout_ms == 0
    if not self.frames:
      return None
    luma = self.frames.pop(0)
    data = np.zeros((H * 3 // 2, W + 64), np.uint8)
    data[:H, :W] = luma
    return NS(data=memoryview(data).cast('B'), width=W, height=H, stride=W + 64)


def test_reader_publishes_from_one_unchanged_picture_and_ends_on_close(tmp_path, monkeypatch):
  monkeypatch.setattr(ws, 'READ_EVERY_S', .01)
  publisher = PhoneNavigationPublisher(path=tmp_path / 'phone.json')
  trace = GuidanceLog('iPhone', directory=tmp_path / 'logs')
  guidance = WazeGuidance(publisher=publisher, log=lambda m: None, trace=trace, timer=Timer)
  reader = WazeReader(guidance, log=lambda m: None, client_factory=lambda: Client([picture(arrow=UTURN)])).start()
  deadline = time.monotonic() + 20
  while (phone := read_phone_navigation(time.monotonic_ns(), publisher.path)) is None and time.monotonic() < deadline:
    time.sleep(.01)
  assert phone['roadName'] == 'Maple Hollow Dr'
  reader.close()
  reader.thread.join(5)
  assert not reader.thread.is_alive() and read_phone_navigation(time.monotonic_ns(), publisher.path) is None
  names = [json.loads(line)['event'] for line in next((tmp_path / 'logs').glob('*.jsonl')).read_text().splitlines()]
  assert 'waze_step' in names and 'image' in names   # the arrow it did not know, kept to learn from


def test_one_odd_picture_is_skipped(monkeypatch):
  monkeypatch.setattr(ws, 'READ_EVERY_S', .001)
  seen, lines, done = [], [], threading.Event()
  guidance = NS(update=lambda screen: (seen.append(screen), done.set()), close=lambda: None)
  results = iter([ValueError('odd'), Screen(MAPLE)])

  def read(luma):
    result = next(results)
    if isinstance(result, Exception):
      raise result
    return result
  monkeypatch.setattr(ws, 'read_screen', read)
  blank = np.full((H, W), 16, np.uint8)
  reader = WazeReader(guidance, log=lines.append, client_factory=lambda: Client([blank, blank])).start()
  assert done.wait(5)
  reader.close()
  reader.thread.join(5)
  assert seen[0].turn == MAPLE and 'odd' in lines[0]


def test_a_failing_read_never_reaches_carplay():
  lines, ended = [], []
  guidance = NS(update=lambda screen: None, close=lambda: ended.append(True))

  def broken():
    raise RuntimeError('no stream')
  reader = WazeReader(guidance, log=lines.append, client_factory=broken).start()
  reader.thread.join(5)
  assert ended and 'no stream' in lines[0]


def test_runner_reads_the_screen_only_while_waze_navigates(monkeypatch):
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner
  events = []

  class Reader:
    def __init__(self, guidance, log):
      pass

    def start(self):
      events.append('start')
      return self

    def close(self):
      events.append('close')
  monkeypatch.setattr(ws, 'WazeReader', Reader)
  monkeypatch.setattr(ws, 'WazeGuidance', lambda **k: None)
  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.ctx, runner.trace, runner.lock = NS(log=lambda m: None), None, threading.Lock()
  runner.tunnel = runner.guidance = None
  runner.track = NS(clear=lambda: None)
  for app in ('', 'appleMaps', 'waze', 'waze', ''):
    runner._follow_app(app)
  assert events == ['start']
  runner._follow_app('googleMaps')
  assert events == ['start', 'close'] and runner.waze is None
  runner._follow_app('waze')
  runner._end_tunnel()
  assert events == ['start', 'close', 'start', 'close'] and runner.waze is None


def test_hiding_the_picture_stops_decoding_and_pauses_the_waze_reader():
  from unittest.mock import Mock
  from openpilot.starpilot.system.phone_projection.carplay_runner import CarPlayRunner
  runner = CarPlayRunner.__new__(CarPlayRunner)
  runner.pipe, runner.waze = Mock(), Mock()
  for shown in (False, True):
    runner.show_picture(shown)
    runner.pipe.show.assert_called_with(shown)
    assert runner.waze.paused is not shown


def test_a_hidden_picture_never_leaves_an_old_turn_showing(monkeypatch):
  from unittest.mock import Mock
  import openpilot.starpilot.system.phone_projection.waze_screen as waze
  monkeypatch.setattr(waze, 'READ_EVERY_S', .01)
  shown = waze.Screen(waze.Turn('left', 100., 'Maple Hollow Dr'))
  monkeypatch.setattr(waze, 'read_screen', lambda luma: shown)
  seen = []
  frame = Mock(data=bytes(8), stride=4, width=4, height=2)
  client = Mock(recv=Mock(return_value=frame))
  reader = waze.WazeReader(Mock(update=seen.append), log=lambda m: None, client_factory=lambda: client).start()

  def wait(expected):
    deadline = time.monotonic() + 2
    while (not seen or seen[-1] != expected) and time.monotonic() < deadline:
      time.sleep(.01)
    return seen[-1] == expected
  try:
    assert wait(shown)
    reader.paused = True
    assert wait(waze.Screen())
    reader.paused = False
    assert wait(shown)
  finally:
    reader.close()
    reader.thread.join(2)


def test_the_reader_opens_projectiond_s_real_picture_stream():
  from openpilot.starpilot.system.phone_projection.waze_screen import carplay_frames
  assert not carplay_frames().is_connected()
