"""Galaxy's StarPort page saves "Comma screen while StarPort streams" in the onroad customization document."""
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

from openpilot.common.params import Params
from openpilot.starpilot.galaxy import settings
from openpilot.starpilot.galaxy.settings import AuthorityContext, ContextSource, SettingsGateway
from openpilot.starpilot.ui import drive_render, streaming_blackout
from openpilot.starpilot.ui.appearance_owner import AppearanceOwner
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest
from openpilot.starpilot.ui.onroad_customization import PARAM_KEY, decode_document, default_document


class FakeStarPort:
  def __init__(self, running=True):
    self.running = running

  def call(self, command, **payload):
    if not self.running:
      raise RuntimeError("Android Auto service is not running")
    return {"ok": True, "status": {}}


def gateway(params, device_type, running=True):
  context = SimpleNamespace(sample=lambda: AuthorityContext(True, None, None))
  service = FakeStarPort(running)
  return (patch.object(settings.HARDWARE, 'get_device_type', return_value=device_type),
          SettingsGateway(params, cast(ContextSource, context), starport=lambda: service))


def starport_row(page):
  index = next(index for index, row in enumerate(page['rows']) if row['label'] == streaming_blackout.LABEL)
  return index, page['rows'][index]


def owner_row(owner):
  return owner.streaming_screen_row()


def saved(params):
  return decode_document(Path(params.get_param_path(PARAM_KEY)).read_bytes())


@pytest.mark.parametrize('device_type', ['tici', 'tizi', 'mici'])
def test_every_comma_offers_it_normal_by_default(tmp_path, device_type):
  params = Params(str(tmp_path))
  device, gate = gateway(params, device_type)
  with device:
    _, row = starport_row(gate.page('starport_options', 'session', b'generation'))
    developer = gate.page('developer', 'session', b'generation')
  assert row['value'] == 'Normal' and row['defaultValue'] == 'Normal' and row['choices'] == list(streaming_blackout.CHOICES)
  assert row['available'] and 'alerts' in row['reason']
  assert all(row['label'] != streaming_blackout.LABEL for row in developer['rows'])
  assert params.get(PARAM_KEY) is None


def test_hidden_while_starport_is_off(tmp_path):
  device, gate = gateway(Params(str(tmp_path)), 'tizi', running=False)
  with device:
    assert gate.page('starport_options', 'session', b'generation')['rows'] == []


@pytest.mark.parametrize('choice, black, off', [(streaming_blackout.BLACK, True, None), (streaming_blackout.SCREEN_OFF, None, True)])
def test_gateway_round_trip_keeps_the_layout_and_the_render_choice(tmp_path, choice, black, off):
  params = Params(str(tmp_path))
  document = default_document()
  document['layouts']['large']['steering_wheel']['enabled'] = False
  document[drive_render.FIELD] = True
  params.put(PARAM_KEY, document, block=True)
  device, gate = gateway(params, 'mici')
  with device:
    page = gate.page('starport_options', 'session', b'generation')
    index, _ = starport_row(page)
    preview = gate.preview(page['view'], index, 0, 'session', b'generation', value=choice)
    assert "comma's own screen" in preview['question']
    assert gate.confirm(preview['intent'], 'session', b'generation')
    assert starport_row(gate.page('starport_options', 'session', b'generation'))[1]['value'] == choice
  after = saved(params)
  assert after.get(streaming_blackout.FIELD) is black and after.get(streaming_blackout.SCREEN_OFF_FIELD) is off
  # Normal removes both fields, so the document matches one that never had them.
  owner = AppearanceOwner(params, lambda: True)
  row = owner_row(owner)
  assert owner.apply(FeatureSettingsRequest(row.key, row.source, streaming_blackout.NORMAL))
  assert saved(params) == document


def test_switching_modes_keeps_only_one_field(tmp_path):
  params = Params(str(tmp_path))
  owner = AppearanceOwner(params, lambda: True)
  assert owner.apply(FeatureSettingsRequest(streaming_blackout.KEY, None, streaming_blackout.BLACK))
  assert owner.apply(FeatureSettingsRequest(streaming_blackout.KEY, owner_row(owner).source, streaming_blackout.SCREEN_OFF))
  after = saved(params)
  assert streaming_blackout.FIELD not in after and after[streaming_blackout.SCREEN_OFF_FIELD] is True
  assert owner_row(owner).value == streaming_blackout.SCREEN_OFF


def test_both_fields_are_rejected():
  document = default_document()
  document[streaming_blackout.FIELD] = document[streaming_blackout.SCREEN_OFF_FIELD] = True
  with pytest.raises(ValueError):
    decode_document(json.dumps(document).encode())


@pytest.mark.parametrize('bad', ['on', 'On', 'Off', '', None, True, 1, 'Comma display'])
def test_unknown_value_never_writes(tmp_path, bad):
  params = Params(str(tmp_path))
  assert not AppearanceOwner(params, lambda: True).apply(FeatureSettingsRequest(streaming_blackout.KEY, None, bad))
  assert params.get(PARAM_KEY) is None


def test_stale_source_driving_and_broken_document_never_write(tmp_path):
  params = Params(str(tmp_path))
  owner = AppearanceOwner(params, lambda: True)
  row = owner_row(owner)
  assert owner.apply(FeatureSettingsRequest(row.key, row.source, streaming_blackout.BLACK))
  first = Path(params.get_param_path(PARAM_KEY)).read_bytes()
  assert not owner.apply(FeatureSettingsRequest(row.key, row.source, streaming_blackout.NORMAL)), 'the source it was read from is stale'
  driving = AppearanceOwner(params, lambda: False)
  assert not owner_row(driving).available
  assert not driving.apply(FeatureSettingsRequest(row.key, first, streaming_blackout.NORMAL))
  assert Path(params.get_param_path(PARAM_KEY)).read_bytes() == first
  Path(params.get_param_path(PARAM_KEY)).write_bytes(b'{broken')
  broken = owner_row(owner)
  assert not broken.available and broken.value == 'Unavailable' and broken.choices == ()
  assert not owner.apply(FeatureSettingsRequest(row.key, b'{broken', streaming_blackout.SCREEN_OFF))
  assert Path(params.get_param_path(PARAM_KEY)).read_bytes() == b'{broken'


class FakeParams:
  def __init__(self, document):
    self.document, self.reads = document, 0

  def get(self, key):
    assert key == PARAM_KEY
    self.reads += 1
    return self.document


def test_screen_off_reader_needs_the_choice_and_a_live_stream():
  now, streaming = [0.0], [True]
  params = FakeParams({streaming_blackout.SCREEN_OFF_FIELD: True})
  reader = streaming_blackout.ScreenOffReader(params, lease=lambda: streaming[0], clock=lambda: now[0])
  assert reader()
  streaming[0] = False
  assert not reader()
  streaming[0] = True
  params.document = {streaming_blackout.FIELD: True}
  assert reader(), 'the saved choice is read at most once a second'
  now[0] += streaming_blackout.CHECK_EVERY_S
  assert not reader() and params.reads == 2
  params.document = None
  now[0] += streaming_blackout.CHECK_EVERY_S
  assert not reader()


def test_screen_off_reader_recovers_after_a_bad_read():
  now = [0.0]
  params = FakeParams({streaming_blackout.SCREEN_OFF_FIELD: True})
  good = params.get
  params.get = lambda key: (_ for _ in ()).throw(ValueError("bad json"))
  reader = streaming_blackout.ScreenOffReader(params, lease=lambda: True, clock=lambda: now[0])
  assert not reader()
  params.get = good
  now[0] += streaming_blackout.CHECK_EVERY_S
  assert reader()
