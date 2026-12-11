"""The navigation card's intents mode, told from openpilot's side: what it is doing, what it wants to do next, and what
it needs the driver to do, since openpilot cannot take an exit, a fork or a lane change on its own.

Display only: it reads the card's own NavigationDisplay (so phone exits the map could not confirm still count) and never
feeds steering or speed. Nothing here changes lanes on its own: a lane change only starts from the driver's signal, so
"Changing lanes" is said only while openpilot's lane change is under way; otherwise the card instructs ("Move right").
"""
from dataclasses import dataclass
import math

from openpilot.starpilot.ui.navigation_state import distance_text, maneuver_text

HIGHWAY = ('off ramp', 'fork', 'merge', 'on ramp')
MOVE_OVER_S = 75.              # start moving over this long before a highway maneuver at the current speed
MOVE_OVER_M = (400., 4000.)    # ... but never nearer or farther than this
TURN_LANES_M = 800.            # surface-street lane advice shows this close to the turn
TURN_WORDS = {'roundabout': 'the roundabout', 'rotary': 'the roundabout'}
TAKE_OVER_M = 300.             # this close, the driver takes the maneuver (openpilot keeps to the road)
ACTORS = {'doing': 'openpilot is', 'wants': 'openpilot wants to', 'you': 'openpilot needs you to'}


@dataclass(frozen=True)
class DrivingIntent:
  headline: str
  detail: str = ''
  side: str = ''
  tone: str = 'info'   # info | advice | active | slowing | warn
  actor: str = ''      # doing | wants | you: whose move the headline is (ACTORS gives the card's lead-in)

  @property
  def lead(self) -> str:
    return ACTORS.get(self.actor, '')


def side_of(modifier: str) -> str:
  lower = (modifier or '').lower()
  return 'left' if lower.endswith('left') else 'right' if lower.endswith('right') else ''


def lane_phrase(lanes) -> tuple[str, str]:
  """('right 2 lanes', 'right') when the usable lanes sit together at one edge; ('', '') when any lane will do."""
  active = [i for i, lane in enumerate(lanes) if lane[0]]
  count = len(lanes)
  if not active or len(active) == count or active != list(range(active[0], active[-1] + 1)):
    return '', ''
  plural = 'lane' if len(active) == 1 else f'{len(active)} lanes'
  if active[-1] == count - 1:
    return ('right lane' if len(active) == 1 else f'right {plural}'), 'right'
  if active[0] == 0:
    return ('left lane' if len(active) == 1 else f'left {plural}'), 'left'
  return ('middle lane' if len(active) == 1 else f'middle {plural}'), ''


def move_over_window(speed_mps) -> float:
  speed = speed_mps if speed_mps is not None and math.isfinite(speed_mps) and speed_mps > 0 else 0.
  return min(MOVE_OVER_M[1], max(MOVE_OVER_M[0], speed * MOVE_OVER_S))


def _target(nav) -> str:
  if nav.maneuver_type == 'off ramp':
    return f'Exit {nav.exit}' if nav.exit else 'the exit'
  return {'fork': 'the fork', 'merge': 'the merge', 'on ramp': 'the ramp'}.get(nav.maneuver_type, 'the turn')


def _turn_word(nav) -> str:
  if nav.modifier == 'uturn':
    return 'the U-turn'
  return TURN_WORDS.get(nav.maneuver_type, 'the turn')


def _cap(text: str) -> str:
  return text[:1].upper() + text[1:]


def driving_intent(nav, *, metric: bool, speed_mps: float | None) -> DrivingIntent | None:
  if nav is None or nav.waiting:
    return None
  if nav.arrived:
    return DrivingIntent('You have arrived')
  distance = distance_text(nav.distance_m, metric) if nav.distance_known else ''
  at = f' in {distance}' if distance else ''
  lanes, lane_side = lane_phrase(nav.lanes)
  side = side_of(nav.modifier) or (lane_side if nav.maneuver_type in HIGHWAY else '')
  highway = nav.maneuver_type in HIGHWAY and bool(side)
  target = _target(nav)
  purpose = f'For {target}{at}' if highway or nav.maneuver_type == 'turn' else ''
  close = nav.distance_known and nav.distance_m <= TAKE_OVER_M

  # openpilot's own lane change.
  moving = nav.lane_change_side
  if nav.lane_change in ('starting', 'finishing') and moving:
    return DrivingIntent(f'Changing lanes {moving}', purpose if moving == side else '', moving, 'active', 'doing')
  if nav.lane_change == 'pre' and moving:
    if nav.blindspots[0 if moving == 'left' else 1]:
      return DrivingIntent(f'Waiting: car on the {moving}', 'Holding the lane', moving, 'warn', 'doing')
    return DrivingIntent(f'Waiting to move {moving}', 'Nudge the wheel to go now', moving, 'advice', 'doing')

  # Route assist at a turn (intent.turn_cue): openpilot steers or slows once the driver signals.
  turn = side_of(nav.modifier)
  street = nav.text + at
  cues = {'assist': (f'Turning {turn}'.strip(), nav.text, 'active', 'doing'),
          'ready': (f'Ready to turn {turn}'.strip(), nav.text, 'slowing', 'doing'),
          'blindspot': (f'Waiting: car on the {turn}' if turn else 'Waiting: blind spot', 'Holding the turn', 'warn', 'doing'),
          'signalLeft': ('Signal left', street, 'advice', 'you'),
          'signalRight': ('Signal right', street, 'advice', 'you'),
          'signal': ('Signal the turn', street, 'advice', 'you'),
          'slowing': (f'Slowing for {_turn_word(nav)}', street, 'slowing', 'doing')}
  if nav.cue in cues:
    headline, detail, tone, actor = cues[nav.cue]
    return DrivingIntent(headline, detail, turn, tone, actor)

  # Highway maneuvers: openpilot only changes lanes after a signal and never takes the ramp, so near it the driver acts.
  if highway:
    if close:
      headline = {'off ramp': f'Take {target}', 'fork': f'Keep {side} at the fork',
                  'merge': f'Merge {side}', 'on ramp': 'Take the ramp'}[nav.maneuver_type]
      return DrivingIntent(headline, 'openpilot stays on this road', side, 'warn', 'you')
    window = move_over_window(speed_mps)
    if not nav.distance_known or nav.distance_m <= window:
      detail = f'Get in the {lanes}' if lanes else (_cap(target) + at)
      return DrivingIntent(f'Signal {side} to move over', detail, side, 'advice', 'you')
    return DrivingIntent(f'Move {side} in {distance_text(nav.distance_m - window, metric)}', _cap(target) + at, side, 'info', 'wants')

  maneuver = maneuver_text(nav.maneuver_type, nav.modifier)
  if close and nav.maneuver_type not in ('depart', 'arrive', 'continue', 'new name'):
    return DrivingIntent(_cap(maneuver), f'{nav.text} · openpilot will not turn' if nav.text else 'openpilot will not turn',
                         turn, 'warn', 'you')
  if lanes and nav.distance_known and nav.distance_m <= TURN_LANES_M:
    return DrivingIntent(f'Get in the {lanes}', f'{_cap(maneuver)}{at}', turn or lane_side, 'advice', 'you')
  return DrivingIntent(_cap(maneuver) + at, nav.text, turn, 'info', 'wants')
