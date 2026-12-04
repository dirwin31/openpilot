"""Layouts used beside a phone screen: the comma 3/3X half and the StarPort car half."""
import copy
import json
import math
import tempfile
import unittest
from pathlib import Path

import pytest

from openpilot.starpilot.system.phone_projection import comma_layout
from openpilot.starpilot.system.phone_projection import settings as projection_settings
from openpilot.starpilot.system.phone_projection.car_split import car_layout
from openpilot.starpilot.system.starport.display_profile import SUPPORTED_SIZES
from openpilot.starpilot.system.starport.projection_geometry import projection_geometry
from openpilot.starpilot.system.starport.projection_layout import (
  default_layout_for_viewport, layout_metadata_for_viewport, placement_size, validate_layout_for_viewport,
)
from openpilot.starpilot.ui.layout_preview_transport import validate_preview_document
from openpilot.starpilot.ui.onroad_customization import confirmation_footprint, default_document, fit_to_road, widget_size

CORE = ('current_speed', 'cruise_limits', 'steering_wheel')


def overlaps(a, b):
  return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def split_viewports():
  seen = set()
  for width, height in SUPPORTED_SIZES:
    for margins in ((0, 0), (0, height // 8)):
      geometry = projection_geometry(width, height, *margins)
      for side in projection_settings.SIDES:
        seen.add(car_layout(geometry, side).viewport)
  return sorted(seen)


@pytest.mark.parametrize('viewport', split_viewports())
def test_starport_split_defaults_fit_every_car_half(viewport):
  metadata = layout_metadata_for_viewport(viewport)
  layout = default_layout_for_viewport(viewport)
  assert validate_layout_for_viewport(json.loads(json.dumps(layout)), viewport)['canvas'] == {'width': viewport[0], 'height': viewport[1]}
  bounds = metadata['bounds']
  boxes = {}
  for key, placed in layout['widgets'].items():
    w, h = placement_size(key, metadata['widgets'][key], placed)
    assert bounds['x'] <= placed['x'] and placed['x'] + w <= bounds['x'] + bounds['width'], key
    assert bounds['y'] <= placed['y'] and placed['y'] + h <= bounds['y'] + bounds['height'], key
    boxes[key] = (placed['x'], placed['y'], w, h)
  for index, key in enumerate(CORE):
    for other in CORE[index + 1:]:
      assert not overlaps(boxes[key], boxes[other]), (key, other)


@pytest.mark.parametrize('side', projection_settings.SIDES)
def test_starport_split_layout_covers_the_whole_car_screen(side):
  from types import SimpleNamespace as NS
  from openpilot.starpilot.system.starport.projection_layout import (decode_split_layout, default_split_layout, local_layout,
                                                                     split_viewport, touch_widget_at)
  geometry = projection_geometry(1920, 1080, 0, 0)
  split, canvas = car_layout(geometry, side), (1920, 1080)
  layout = default_split_layout(canvas, split)
  assert layout['canvas'] == {'width': 1920, 'height': 1080}
  comma_x = round(split.comma.x)
  for key, placed in layout['widgets'].items():
    assert comma_x <= placed['x'], key  # first defaults sit in the comma part

  # A layout saved for the comma part alone moves into place on the whole screen.
  old = default_layout_for_viewport(split.viewport)
  moved = decode_split_layout(json.dumps(old).encode(), canvas, split)
  assert moved['widgets']['current_speed']['x'] == old['widgets']['current_speed']['x'] + comma_x

  # Any widget may sit over the phone; the renderer gets it in comma view units.
  signal = moved['widgets']['network_signal']
  width = placement_size('network_signal', layout_metadata_for_viewport(split_viewport(canvas, split))['widgets']['network_signal'], signal)[0]
  phone_x = 1890 - width if side == 'right' else 30
  signal.update(x=phone_x, enabled=True)
  saved = validate_layout_for_viewport(moved, split_viewport(canvas, split))
  local = local_layout(saved, split)
  assert local['canvas'] == {'width': split.viewport[0], 'height': split.viewport[1]}
  assert local['widgets']['network_signal']['x'] == phone_x - comma_x
  moved['widgets']['steering_wheel']['x'] = 1900
  with pytest.raises(ValueError):
    validate_layout_for_viewport(moved, split_viewport(canvas, split))
  # The torque bar keeps the comma part's size, so its saved spot draws where it was placed.
  assert local['widgets']['torque_bar'] == default_layout_for_viewport(split.viewport)['widgets']['torque_bar']

  # The view gets positions outside its own part as they are, never pulled back into it.
  from openpilot.starpilot.system.starport.projection_layout import projection_customization
  view = projection_customization(local, default_document())['layouts']['large']['network_signal']
  assert view['x'] == local['widgets']['network_signal']['x']
  assert view['x'] < 0 if side == 'left' else view['x'] >= split.viewport[0] - 30

  # A gesture widget over the phone takes the touch; elsewhere over the phone the phone gets it.
  exit_at = local['widgets']['car_exit']
  assert touch_widget_at(local, exit_at['x'] + 2, exit_at['y'] + 2)
  from openpilot.starpilot.system.starport.touch import TouchEvent
  phone_touches = []
  phone = NS(touch=lambda kind, _slot, x, y: phone_touches.append(kind) or True)
  over_phone = TouchEvent('down', 0.99 if side == 'right' else 0.01, .5)
  assert len(split.route([over_phone], phone, lambda x, y: True)) == 1 and phone_touches == []
  assert split.route([over_phone], phone, lambda x, y: False) == [] and phone_touches == ['down']


def test_full_car_screen_defaults_unchanged():
  layout = default_layout_for_viewport((1920, 1080))
  assert (layout['widgets']['current_speed']['x'], layout['widgets']['steering_wheel']['x']) == (670, 1648)


def test_comma_split_defaults_fit_the_half_and_draw_unchanged():
  layout, order = comma_layout.validate(comma_layout.defaults())
  assert order is None
  document = default_document()
  document['layouts']['large'] = layout
  boxes = {key: (placed['x'], placed['y'], *widget_size(document, 'large', key)) for key, placed in layout.items()}
  for key, (x, y, w, h) in boxes.items():
    assert 0 <= x and x + w <= comma_layout.WIDTH and 0 <= y and y + h <= comma_layout.HEIGHT, key
  assert not overlaps(boxes['current_speed'], boxes['steering_wheel'])
  assert not overlaps(boxes['current_speed'], boxes['cruise_limits'])
  full = comma_layout.customization(default_document(), layout, None)
  fitted = fit_to_road(full, comma_layout.WIDTH)['layouts']['large']
  for key in layout:
    # The torque arc is a pixel wider than the half's margins, so it may be nudged by that much.
    assert abs(fitted[key]['x'] - full['layouts']['large'][key]['x']) <= (2 if key == 'torque_bar' else 0), key


def test_comma_split_rejects_widgets_past_the_screen():
  layout = comma_layout.defaults()
  layout['steering_wheel']['x'] = 1500  # over the phone is fine
  comma_layout.validate(layout)
  layout['steering_wheel']['x'] = comma_layout.WIDTH - 10
  with pytest.raises(ValueError):
    comma_layout.validate(layout)


@pytest.mark.parametrize('side', ['left', 'right'])
def test_comma_split_side_move_keeps_each_widget_over_its_part(side):
  old = 'left' if side == 'right' else 'right'
  layout = comma_layout.defaults(old)
  over_phone, over_comma = comma_layout.phone_rect(old)['x'] + 200, comma_layout.comma_x(old) + 200
  layout['network_signal']['x'], layout['current_speed']['x'] = over_phone, over_comma
  result = comma_layout.moved(layout, side)
  assert result['network_signal']['x'] == comma_layout.phone_rect(side)['x'] + 200
  assert result['current_speed']['x'] == comma_layout.comma_x(side) + 200
  comma_layout.validate(result)


def test_comma_split_round_trip_and_cache():
  layout = comma_layout.defaults()
  layout['steering_wheel'].update(x=700, y=400)
  with tempfile.TemporaryDirectory() as root:
    cache = comma_layout.LayoutCache(Path(root))
    assert cache.get()[0] == comma_layout.defaults()
    checked, order = comma_layout.validate(layout)
    (Path(root) / comma_layout.FILE_NAME).write_bytes(comma_layout.encode(checked, order))
    cache._checked = 0
    assert cache.get()[0]['steering_wheel']['x'] == 700
    (Path(root) / comma_layout.FILE_NAME).write_text('{"version": 1, "layout": "broken"}')
    cache._checked = 0
    assert cache.get()[0] == comma_layout.defaults()


def test_comma_split_metadata_is_only_the_half():
  metadata = comma_layout.metadata()
  profile = metadata['profiles']['large']
  assert metadata['split'] is True and list(metadata['profiles']) == ['large']
  assert (profile['width'], profile['height']) == (comma_layout.WIDTH, comma_layout.HEIGHT)
  assert all('anchorShift' not in widget and 'expandable' not in widget for widget in profile['widgets'].values())
  assert profile['widgets']['current_speed']['default']['x'] == comma_layout.defaults()['current_speed']['x']


def test_split_preview_document_checks_the_same_every_time():
  from openpilot.starpilot.galaxy.phone_screen_layout import _document
  document = {**_document(default_document(), comma_layout.defaults(), None), 'phoneSplit': True}
  once = validate_preview_document(json.loads(json.dumps(document)))
  twice = validate_preview_document(json.loads(json.dumps(once)))
  assert once == twice and once['phoneSplit'] is True
  assert once['layouts']['large'] == comma_layout.defaults()


class Params:
  def __init__(self, root):
    self.root = root

  def get_param_path(self, key):
    return str(self.root / key)

  def get_bool(self, key):
    return True


class TestPhoneScreenLayoutOwner(unittest.TestCase):
  def setUp(self):
    from openpilot.starpilot.galaxy.phone_screen_layout import PhoneScreenLayoutOwner
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name)
    self.parked = True
    self.owner = PhoneScreenLayoutOwner(Params(self.root), lambda: self.parked, lambda: True,
                                        source=comma_layout.LayoutSource(self.root / 'phone'), settings_root=self.root / 'phone')

  def test_defaults_then_save_only_the_arrangement(self):
    value = self.owner.snapshot()
    self.assertTrue(value['editable'])
    self.assertEqual(list(value['document']['layouts']), ['large'])
    self.assertEqual(value['phoneScreen']['width'], 1080)
    document = copy.deepcopy(value['document'])
    document['layouts']['large']['steering_wheel'].update(x=700)
    document['palette']['text'] = '#FF0000FF'  # shared theme colors are not part of this layout
    saved = self.owner.save({'revision': value['revision'], 'document': document}, session_valid=lambda: True)
    self.assertEqual(saved['document']['layouts']['large']['steering_wheel']['x'], 700)
    self.assertEqual(saved['document']['palette']['text'], default_document()['palette']['text'])
    self.assertNotEqual(saved['revision'], value['revision'])

  def test_rejects_stale_revision_and_outside_half(self):
    from openpilot.starpilot.galaxy.onroad_layout import LayoutChanged
    value = self.owner.snapshot()
    document = copy.deepcopy(value['document'])
    document['layouts']['large']['steering_wheel'].update(x=comma_layout.WIDTH - 10)
    with self.assertRaises(ValueError):
      self.owner.save({'revision': value['revision'], 'document': document}, session_valid=lambda: True)
    with self.assertRaises(LayoutChanged):
      self.owner.save({'revision': 'old', 'document': value['document']}, session_valid=lambda: True)

  def test_not_editable_without_a_large_screen(self):
    from openpilot.starpilot.galaxy.phone_screen_layout import PhoneScreenLayoutOwner
    owner = PhoneScreenLayoutOwner(Params(self.root), lambda: True, lambda: False, source=comma_layout.LayoutSource(self.root))
    value = owner.snapshot()
    self.assertFalse(value['editable'])
    self.assertIn('comma 3', value['reason'])


class TestStarPortSplitOwner(unittest.TestCase):
  def test_split_owner_edits_the_car_half_separately(self):
    from openpilot.starpilot.galaxy.projection_layout import ProjectionLayoutOwner
    from openpilot.starpilot.system.starport.display_profile import record_screen
    from openpilot.starpilot.system.starport.projection_layout import ProjectionLayoutSource
    with tempfile.TemporaryDirectory() as temp:
      root = Path(temp)
      screen = {'version': 1, 'width': 1920, 'height': 1080, 'margin_width': 0, 'margin_height': 0, 'fps': 60, 'config_index': 0}
      record_screen(screen, root / 'screen.json')
      owner = ProjectionLayoutOwner(Params(root), lambda: True, ProjectionLayoutSource(root / 'layouts/split.json'), root / 'screen.json',
                                    require_enabled=False, split=True, settings_root=root / 'phone')
      value = owner.snapshot()
      self.assertEqual(value['document']['canvas'], {'width': 1920, 'height': 1080})
      self.assertEqual(value['phoneScreen'], {'enabled': False, 'side': 'right', 'sessionPaused': False,
                                              'x': 960, 'y': 0, 'width': 960, 'height': 1080})
      document = copy.deepcopy(value['document'])
      document['widgets']['steering_wheel']['x'] = 1500  # over the phone
      saved = owner.save({'revision': value['revision'], 'document': document}, session_valid=lambda: True)
      self.assertEqual(saved['document']['widgets']['steering_wheel']['x'], 1500)
      self.assertTrue((root / 'layouts/split.json').exists())
      self.assertFalse((root / 'layouts/document.json').exists())
      # Moving the phone carries the layout with the comma part it now sits beside.
      # A widget over the phone stays over it.
      document = copy.deepcopy(saved['document'])
      document['widgets']['current_speed']['x'] = 300
      saved = owner.save({'revision': saved['revision'], 'document': document}, session_valid=lambda: True)
      self.assertTrue(owner.move_to('left'))
      from openpilot.starpilot.system.phone_projection import settings as projection_settings
      projection_settings.save(projection_settings.Settings(side='left'), root / 'phone')
      moved = owner.snapshot()
      self.assertTrue(moved['valid'])
      self.assertEqual(moved['document']['widgets']['steering_wheel']['x'], 1500 - 960)
      self.assertEqual(moved['document']['widgets']['current_speed']['x'], 300 + 960)
      self.assertEqual(moved['phoneScreen']['x'], 0)


def _low_cruise(y):
  layout = comma_layout.defaults()
  layout['torque_bar']['enabled'] = False  # Isolate the bottom screen boundary.
  layout['cruise_limits']['y'] = y
  return layout


def test_comma_split_checks_the_cruise_card_with_the_sources_setting():
  lowest = comma_layout.HEIGHT - 30 - math.ceil(sum(confirmation_footprint('large')[k] for k in ('y', 'height')))  # the Big bounds
  comma_layout.validate(_low_cruise(lowest))
  comma_layout.validate(_low_cruise(lowest), None, {'speedSources': False, 'speedSourcesCard': True})
  for card in (False, True):
    sources = {'speedSources': True, 'speedSourcesCard': card}
    # The sources row (or its own card) hangs below the cruise card: it must end inside the half, counted once.
    lowest = comma_layout.HEIGHT - 30 - widget_size({**default_document(), **sources}, 'large', 'cruise_limits')[1]
    comma_layout.validate(_low_cruise(lowest), None, sources)
    with pytest.raises(ValueError):
      comma_layout.validate(_low_cruise(lowest + 1), None, sources)


def test_comma_split_cache_rechecks_when_the_sources_setting_changes():
  y = comma_layout.HEIGHT - 30 - math.ceil(sum(confirmation_footprint('large')[k] for k in ('y', 'height')))
  with tempfile.TemporaryDirectory() as root:
    checked, order = comma_layout.validate(_low_cruise(y))
    (Path(root) / comma_layout.FILE_NAME).write_bytes(comma_layout.encode(checked, order))
    cache = comma_layout.LayoutCache(Path(root))
    off = {**default_document(), 'speedSources': False}
    assert cache.get(off)[0]['cruise_limits']['y'] == y
    # No file change and inside the one-second check window: the sources switch alone must recheck the saved layout.
    on = {**default_document(), 'speedSources': True}
    assert cache.get(on)[0] == comma_layout.checked_defaults(on)[0]
    assert cache.get(off)[0]['cruise_limits']['y'] == y


def test_map_tiles_run_for_either_car_layout(monkeypatch):
  from openpilot.starpilot.navigation import navtilesd
  from openpilot.starpilot.system.starport import projection_layout
  with tempfile.TemporaryDirectory() as temp:
    full, split = Path(temp) / 'document.json', Path(temp) / 'split.json'
    monkeypatch.setattr(projection_layout, 'DOCUMENT_PATH', full)
    monkeypatch.setattr(projection_layout, 'SPLIT_DOCUMENT_PATH', split)

    def write(path, enabled):
      path.write_text(json.dumps({'widgets': {'nav_map': {'enabled': enabled}}}))

    assert not navtilesd._map_enabled()
    write(full, False)
    split.write_text('not json')
    assert not navtilesd._map_enabled()
    write(split, True)
    assert navtilesd._map_enabled()
    write(split, False)
    write(full, True)
    assert navtilesd._map_enabled()
    full.write_text('{"widgets": []}')
    assert not navtilesd._map_enabled()


class _PreviewHandler:
  def __init__(self):
    self.responses = []

  def settings_session(self):
    return 'me'

  def json(self, status, body):
    self.responses.append((status, body))

  def respond(self, status, *args, **kwargs):
    self.responses.append((status, args[0]))


def test_projection_preview_checks_the_whole_car_canvas(monkeypatch):
  from types import SimpleNamespace as NS
  from openpilot.starpilot.galaxy import batch_routes
  from openpilot.starpilot.system.starport.projection_layout import default_split_layout, split_viewport
  screen = {'version': 1, 'width': 1920, 'height': 1080, 'margin_width': 0, 'margin_height': 0, 'fps': 60, 'config_index': 0}
  car = car_layout(projection_geometry(1920, 1080, 0, 0), 'right')
  sent = []
  from openpilot.starpilot.ui.layout_preview_transport import _payload
  # Galaxy checks the request, then the comma UI checks what Galaxy sent again before drawing it.
  monkeypatch.setattr(batch_routes, 'request_preview',
                      lambda payload, _socket: sent.append(_payload(json.loads(json.dumps(_payload(payload))))) or b'png')
  with tempfile.TemporaryDirectory() as temp:
    projection = NS(snapshot=lambda: {'available': True, 'reason': None, 'screen': screen, 'metadata': {'width': 1920, 'height': 1080}})
    layouts = NS(params=Params(Path(temp)), parked=lambda: True)
    split = NS(viewport=lambda _screen: split_viewport((1920, 1080), car))

    def preview(document, split_owner=lambda: split):
      handler = _PreviewHandler()
      batch_routes.preview_layout(handler, {'document': document, 'profile': 'projection', 'scene': 'engaged'},
                                  lambda: projection, lambda: layouts, None, split_owner)
      return handler.responses[-1][0]

    assert preview(default_layout_for_viewport((1920, 1080))) == 200
    assert sent[-1]['document']['layout']['canvas'] == {'width': 1920, 'height': 1080}
    beside_phone = default_split_layout((1920, 1080), car)
    assert preview(beside_phone) == 200
    assert sent[-1]['document']['layout']['widgets'] == beside_phone['widgets']
    assert preview(beside_phone, None) == 400  # only the split editor's road fits its torque bar
    # A split layout covers the whole car screen too; a half canvas is refused.
    assert preview(default_layout_for_viewport((960, 1080))) == 400
    assert len(sent) == 2


def test_comma_half_hides_the_developer_sidebar_beside_the_phone():
  from dataclasses import dataclass, replace
  from types import SimpleNamespace as NS
  from openpilot.starpilot.ui.layout_preview_renderer import sample_state
  from openpilot.starpilot.ui.runtime_app import StarShellSession

  @dataclass(frozen=True)
  class Snapshot:
    onroad: object

  state = sample_state('engaged', default_document())
  state = replace(state, appearance=replace(state.appearance, show_developer_sidebar=True))
  with tempfile.TemporaryDirectory() as root:
    session = NS(_phone_layout=comma_layout.LayoutCache(Path(root)), phone_split='right')
    split = StarShellSession._phone_split_snapshot(session, Snapshot(state)).onroad
  assert split.appearance.show_developer_sidebar is False
  expected = comma_layout.customization(state.customization, *comma_layout.checked_defaults(state.customization, 'right'), 'right')
  assert split.customization['layouts']['large'] == expected['layouts']['large']
  assert state.appearance.show_developer_sidebar is True
