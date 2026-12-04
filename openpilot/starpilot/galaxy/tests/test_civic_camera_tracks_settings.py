from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path

import pytest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.common.params import Params
from openpilot.starpilot.car.honda.camera_tracks import KEY
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsChanged, SettingsGateway
from openpilot.starpilot.ui.civic_camera_tracks_feature import REASON
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change, row_default

LABEL = 'Camera Vehicles as Radar'


def vehicle(candidate=CAR.HONDA_CIVIC_2022):
  cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], True, False, False)
  cp.openpilotLongitudinalControl = True
  cp.carVin = '2HGFE1E5XNH000000'
  return cp


@pytest.fixture
def setup(tmp_path):
  params = Params(str(tmp_path))
  current = SimpleNamespace(cp=vehicle(), raw=b'confirmed-civic', parked=True, saved=False)
  context = Mock(sample=lambda: AuthorityContext(current.parked, current.cp, current.raw, editing_saved_vehicle=current.saved))
  gateway = SettingsGateway(params, context, clock=lambda: 10)
  return params, current, gateway


def tracks_row(page):
  return next(row for row in page['rows'] if row['label'] == LABEL)


def test_civic_vehicle_page_shows_the_choice_and_writes_it(setup):
  params, _, gateway = setup
  page = gateway.page('vehicle', 'session', b'generation')
  row = tracks_row(page)
  assert row['value'] == row['defaultValue'] == 'Off' and row['choices'] == ['Off', 'On']
  assert row['reason'] == REASON
  assert params.get(KEY) is None
  intent = gateway.preview(page['view'], page['rows'].index(row), 0, 'session', b'generation', value='On')
  assert gateway.confirm(intent['intent'], 'session', b'generation')
  assert params.get_bool(KEY)
  page = gateway.page('vehicle', 'session', b'generation')
  intent = gateway.preview(page['view'], page['rows'].index(tracks_row(page)), 0, 'session', b'generation', reset_default=True)
  assert gateway.confirm(intent['intent'], 'session', b'generation')
  assert not params.get_bool(KEY)


@pytest.mark.parametrize('kind', ['unknown', 'other_honda', 'radar', 'stock_long', 'passive', 'saved_selection'])
def test_hidden_for_every_other_vehicle(setup, kind):
  _, current, gateway = setup
  if kind == 'unknown':
    current.cp = None
  elif kind == 'other_honda':
    current.cp = vehicle(CAR.HONDA_ACCORD_11G)
  elif kind == 'radar':
    current.cp.radarUnavailable = False
  elif kind == 'stock_long':
    current.cp.openpilotLongitudinalControl = False
  elif kind == 'passive':
    current.cp.passive = True
  else:
    current.saved = True
  assert all(row['label'] != LABEL for row in gateway.page('vehicle', 'session', b'generation')['rows'])


def test_not_on_the_comma_settings_screen(setup):
  params, current, _ = setup
  owner = FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: current.cp.carFingerprint,
                               vehicle_params=lambda: current.cp)
  state = owner.snapshot(FeaturePage.VEHICLE, parked=True, system_long=True, lateral_context=True, metric=False)
  assert all(row.key != KEY for row in state.rows)


@pytest.mark.parametrize('change', ['vehicle', 'vin', 'saved', 'session', 'preference'])
def test_pending_write_cannot_cross_changed_context(setup, change):
  params, current, gateway = setup
  page = gateway.page('vehicle', 'session', b'generation')
  intent = gateway.preview(page['view'], page['rows'].index(tracks_row(page)), 0, 'session', b'generation', value='On')
  if change == 'vehicle':
    current.cp = vehicle(CAR.HONDA_ACCORD_11G)
    current.raw = b'accord'
  elif change == 'vin':
    current.cp.carVin = 'different'
  elif change == 'saved':
    current.saved = True
  elif change == 'preference':
    Path(params.get_param_path(KEY)).write_bytes(b'0')
  try:
    assert not gateway.confirm(intent['intent'], 'session', b'generation', session_valid=lambda: change != 'session')
  except SettingsChanged:
    pass
  assert not params.get_bool(KEY)


def test_invalid_saved_preference_is_not_repaired(setup):
  params, _, gateway = setup
  Path(params.get_param_path(KEY)).write_bytes(b'bad')
  row = next(row for row in gateway._state('vehicle', gateway.context.sample()).rows if row.key == KEY)
  assert not row.available
  assert row_change(row) is None and row_default(row) is None
  assert Path(params.get_param_path(KEY)).read_bytes() == b'bad'
