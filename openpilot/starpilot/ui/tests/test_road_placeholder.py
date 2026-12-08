"""The car view's full birds-eye view replaces the camera: no placeholder fill and no sky shade under it."""

from openpilot.starpilot.ui import onroad


def view(replaced):
  view = object.__new__(onroad.OnroadView)
  view.camera_replaced = replaced
  return view


def test_only_the_full_birds_eye_view_replaces_the_camera():
  assert not view(None)._camera_replaced(True)
  assert not view(lambda: False)._camera_replaced(True)
  assert view(lambda: True)._camera_replaced(True)
  assert not view(lambda: True)._camera_replaced(False), "a hidden camera layer draws nothing over the placeholder"
  assert not object.__new__(onroad.OnroadView)._camera_replaced(True)
