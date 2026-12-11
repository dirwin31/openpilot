from dataclasses import replace

from openpilot.starpilot.navigation.driving_intent import driving_intent, lane_phrase, move_over_window
from openpilot.starpilot.ui.navigation_state import NavigationDisplay

MILE = 1609.344
EXIT = NavigationDisplay(('phone:carPlay:a', 1), 'Exit 76B · I-15 S', 'off ramp', 'right', 2 * MILE, 20_000., 900., exit='76B')
LANES = ((False, ('straight',), ''), (False, ('straight',), ''), (True, ('slightRight',), 'slightRight'),
         (True, ('slightRight',), 'slightRight'))


def intent(nav, speed=29.):
  return driving_intent(nav, metric=False, speed_mps=speed)


def test_far_exit_says_when_openpilot_wants_to_move_over():
  result = intent(EXIT)
  assert result.headline.startswith('Move right in ') and result.detail == 'Exit 76B in 2.0 mi'
  assert (result.actor, result.lead, result.tone) == ('wants', 'openpilot wants to', 'info')


def test_exit_inside_the_window_needs_the_driver_to_signal():
  result = intent(replace(EXIT, distance_m=1500., lanes=LANES))
  assert (result.headline, result.detail, result.side, result.tone, result.lead) == \
         ('Signal right to move over', 'Get in the right 2 lanes', 'right', 'advice', 'openpilot needs you to')


def test_driver_takes_the_exit_itself():
  result = intent(replace(EXIT, distance_m=200.))
  assert (result.headline, result.detail, result.actor) == ('Take Exit 76B', 'openpilot stays on this road', 'you')


def test_window_scales_with_speed():
  assert move_over_window(0.) == 400.
  assert move_over_window(29.) == 29. * 75
  assert move_over_window(100.) == 4000.


def test_changing_lanes_only_while_openpilot_changes_lanes():
  assert not intent(replace(EXIT, distance_m=1500.)).headline.startswith('Changing')
  moving = intent(replace(EXIT, distance_m=1500., lane_change='starting', lane_change_side='right'))
  assert (moving.headline, moving.detail, moving.tone, moving.lead) == \
         ('Changing lanes right', 'For Exit 76B in 0.9 mi', 'active', 'openpilot is')
  other_way = intent(replace(EXIT, lane_change='starting', lane_change_side='left'))
  assert (other_way.headline, other_way.detail) == ('Changing lanes left', '')


def test_waiting_lane_change_reports_the_blind_spot():
  waiting = replace(EXIT, distance_m=1500., lane_change='pre', lane_change_side='right')
  assert (intent(waiting).headline, intent(waiting).detail) == ('Waiting to move right', 'Nudge the wheel to go now')
  blocked = intent(replace(waiting, blindspots=(False, True)))
  assert (blocked.headline, blocked.tone) == ('Waiting: car on the right', 'warn')


def test_unsided_fork_takes_its_side_from_the_lanes():
  fork = NavigationDisplay(('phone:androidAuto:a', 1), 'I-15 S', 'fork', '', 900., 0., 0., lanes=LANES)
  assert intent(fork).headline == 'Signal right to move over'


def test_phone_step_without_distance_still_advises():
  result = intent(replace(EXIT, distance_known=False))
  assert result.headline == 'Signal right to move over' and result.detail == 'Exit 76B'


def test_turns_say_whose_move_it_is():
  turn = NavigationDisplay(('phone:carPlay:a', 1), 'Main St', 'turn', 'left', 500., 0., 0.)
  assert intent(replace(turn, cue='slowing')).headline == 'Slowing for the turn'
  signal = intent(replace(turn, cue='signalLeft'))
  assert (signal.headline, signal.actor) == ('Signal left', 'you')
  assert intent(replace(turn, cue='assist')).headline == 'Turning left'
  assert (intent(turn).headline, intent(turn).actor) == ('Turn left in 0.3 mi', 'wants')
  close = intent(replace(turn, distance_m=120.))
  assert (close.headline, close.actor) == ('Turn left', 'you') and 'will not turn' in close.detail


def test_lane_phrases():
  assert lane_phrase(LANES) == ('right 2 lanes', 'right')
  assert lane_phrase(LANES[::-1]) == ('left 2 lanes', 'left')
  assert lane_phrase(((True, (), ''),) * 3) == ('', '')
  assert lane_phrase(((False, (), ''), (True, (), ''), (False, (), ''))) == ('middle lane', '')


def test_arrived_and_waiting():
  assert intent(replace(EXIT, arrived=True)).headline == 'You have arrived'
  assert intent(replace(EXIT, waiting=True)) is None
  assert intent(None) is None
