"""The road camera owns its display mode on each large-screen layout."""
import pytest

from openpilot.common.params import Params
from openpilot.starpilot.ui.appearance_owner import AppearanceOwner
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document
from openpilot.starpilot.system.phone_projection import comma_layout


def test_legacy_choice_moves_into_the_camera_widget(tmp_path):
  document = default_document()
  document['layouts']['large'].pop('road_camera')
  document['driveRender'] = True
  migrated = validate_document(document)
  assert migrated['layouts']['large']['road_camera']['display'] == 'birds_eye'
  migrated['layouts']['large']['road_camera'].update(display='camera', enabled=False)
  assert validate_document(migrated) == migrated
  owner = AppearanceOwner(Params(str(tmp_path)), lambda: True)
  assert all(row.key != 'DriveRender' for row in owner.developer_snapshot().rows)


@pytest.mark.parametrize('side', ['left', 'right'])
def test_split_layout_places_any_widget_over_the_phone(side):
  base = default_document()
  layout, order = comma_layout.checked_defaults(base, side)
  phone = comma_layout.phone_rect(side)
  layout['network_signal']['x'] = phone['x'] + 40  # a display widget over the phone
  layout['current_speed']['x'] = phone['x'] + 200  # and one with no touch at all
  saved, _ = comma_layout.validate(layout, order, base)
  assert saved['network_signal']['x'] == phone['x'] + 40 and 'phone' not in saved['network_signal']

  layout['network_signal']['x'] = comma_layout.WIDTH
  with pytest.raises(ValueError):
    comma_layout.validate(layout, order, base)
  layout['network_signal']['x'] = phone['x'] + 40
  layout['current_speed']['phone'] = True
  with pytest.raises(ValueError):
    comma_layout.validate(layout, order, base)
