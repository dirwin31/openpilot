from types import SimpleNamespace as NS

from openpilot.cereal import log, messaging
from openpilot.starpilot.ui.runtime_snapshot import navigation_lane_change


def model(state, direction):
  message = messaging.new_message('modelV2').modelV2
  message.meta.laneChangeState = state
  message.meta.laneChangeDirection = direction
  return message


def test_lane_change_phase_and_side_come_from_the_model():
  car = NS(canValid=True, canTimeout=False, leftBlindspot=False, rightBlindspot=True)
  assert navigation_lane_change(model(log.LaneChangeState.preLaneChange, log.LaneChangeDirection.right), car) == \
         {'lane_change': 'pre', 'lane_change_side': 'right', 'blindspots': (False, True)}
  assert navigation_lane_change(model(log.LaneChangeState.laneChangeStarting, log.LaneChangeDirection.left), None) == \
         {'lane_change': 'starting', 'lane_change_side': 'left'}


def test_no_lane_change_and_stale_car_add_nothing():
  stale = NS(canValid=False, canTimeout=False, leftBlindspot=True, rightBlindspot=True)
  assert navigation_lane_change(model(log.LaneChangeState.off, log.LaneChangeDirection.none), stale) == {}
  assert navigation_lane_change(None, None) == {}
