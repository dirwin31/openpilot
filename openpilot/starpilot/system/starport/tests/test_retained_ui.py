from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.starpilot.system.starport import retained_ui


@pytest.fixture
def scene(monkeypatch):
  monkeypatch.setattr(retained_ui, "modelview_transform", lambda: (1., 1., 0., 0.))
  monkeypatch.setattr(retained_ui, "load_identity", lambda: None)
  screen = np.zeros((36, 40, 4), dtype=np.uint8)
  rl = Mock()
  rl.Rectangle.side_effect = lambda *args: args

  def blit(pixels, _w, _h, _stride, _flip, _src, dst, *_):
    x, y, w, h = dst
    under = screen[::-1][y:y + h, x:x + w]
    under[pixels[..., 3] == 255] = pixels[pixels[..., 3] == 255]

  rl.cpu.blit.side_effect = blit
  placed = {"x": 10, "y": 11, "width": 12, "height": 13, "enabled": True}
  doc = {"widgets": {"nav_map": placed, "birds_eye": placed}}
  layout = SimpleNamespace(customization=doc, map=Mock(), onroad=Mock(), birds_eye_display=lambda: 'overlay')
  readback = SimpleNamespace(rl=rl, _screen=screen, broken=False)
  state = SimpleNamespace(alert=SimpleNamespace(size='none'), reverse_driver_camera=False, appearance=SimpleNamespace(camera_view=1))
  layers = retained_ui.RetainedUI(readback, layout, clock=lambda: layers.last_draw)
  layers.begin(True, 100.)
  return layers, state, screen


def test_new_camera_pixels_survive_a_retained_overlay(scene):
  layers, state, screen = scene
  def draw():
    screen[::-1][11, 10] = (1, 2, 3, 255)
  panel = Mock(side_effect=draw)
  layers.draw('nav_map', state, panel)
  screen[:] = 17
  layers.begin(True, 100.05)
  layers.draw('nav_map', state, panel)
  assert panel.call_count == 1
  assert tuple(screen[::-1][11, 10]) == (1, 2, 3, 255)
  assert np.all(screen[::-1][12, 10] == 17)
  assert layers.stats() == {'nav_map': 1}
  layers.begin(True, 100.1)
  layers.draw('nav_map', state, panel)
  assert panel.call_count == 2


@pytest.mark.parametrize('change', ['alert', 'camera', 'layout', 'offroad', 'engine', 'pending', 'move'])
def test_invalidations_never_hide_live_content(scene, change):
  layers, state, _ = scene
  panel = Mock()
  layers.draw('nav_map', state, panel)
  if change == 'alert':
    state.alert.size = 'full'
  elif change == 'camera':
    state.appearance.camera_view = 2
  elif change == 'layout':
    layers.layout.customization = layers.document.copy()
  elif change == 'engine':
    layers.readback.broken = True
  elif change == 'move':
    layers.document['widgets']['nav_map']['x'] += 1
  layers.begin(change != 'offroad', 100.01)
  layers.draw('nav_map', state, panel, pending=change == 'pending')
  assert panel.call_count == 2
  assert not layers.stats()


def test_camera_and_alerts_run_every_frame_even_under_pressure(scene):
  layers, state, _ = scene
  layers.finish(.061)
  direct, inset = Mock(), Mock()
  for i in range(2):
    layers.begin(True, 100 + i * .05)
    layers.draw('road_camera', state, direct)
    layers.draw('current_speed', state, direct)
    layers.draw('driver_monitor', state, direct)
    layers.draw('birds_eye', state, inset)
  assert layers.layout.map.canvas_budget_s == .003
  assert direct.call_count == 6 and inset.call_count == 1
  layers.finish(.025)
  layers.begin(True, 100.1)
  assert layers.layout.map.canvas_budget_s == .008
