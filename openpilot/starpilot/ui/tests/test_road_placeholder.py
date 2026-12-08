"""The road's placeholder fill is skipped only while the camera layer paints the whole road."""

from openpilot.starpilot.ui import onroad


def view(covered):
  view = object.__new__(onroad.OnroadView)
  view.road_covered = covered
  return view


def test_placeholder_stays_unless_the_camera_layer_covers_the_road():
  assert not view(None)._road_hidden(True)
  assert not view(lambda: False)._road_hidden(True)
  assert view(lambda: True)._road_hidden(True)
  assert not view(lambda: True)._road_hidden(False), "a hidden camera layer draws nothing over the placeholder"
  assert not object.__new__(onroad.OnroadView)._road_hidden(True)
