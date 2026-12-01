import socket
from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.audio import starport_alerts as alerts


def test_alert_tap_and_preview_use_car_volume_and_restore_music(tmp_path, monkeypatch):
  # macOS has a shorter path limit and no Linux abstract sockets.
  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(alerts, 'ADDRESS', 'alerts.sock')
  mixer = alerts.AlertMixer.open()
  tap = alerts.AlertTap()
  music = np.full((4, 2), 8000, dtype='<i2').tobytes()
  owner = SimpleNamespace(current_sound=1, current_sound_frame=2, loaded_sounds={1: np.array([0.5, -0.5])})
  try:
    tap.capture(owner)
    expected = [[10192, 10192], [-6192, -6192], [8000, 8000], [8000, 8000]]
    assert np.frombuffer(mixer.mix(music, 50, True), dtype='<i2').reshape(-1, 2).tolist() == expected
    tap.capture(owner)
    assert mixer.mix(music, 50, True) == music

    for duck, duck_level, expected_ducked in (
      (True, 50, [[12192, 12192], [-4192, -4192], [8000, 8000], [8000, 8000]]),
      (True, 0, [[8192, 8192], [-8192, -8192], [8000, 8000], [8000, 8000]]),
      (True, 100, [[16192, 16192], [-192, -192], [8000, 8000], [8000, 8000]]),
      (False, 0, [[16192, 16192], [-192, -192], [8000, 8000], [8000, 8000]]),
    ):
      tap.cursor = 0
      tap.capture(owner)
      assert np.frombuffer(mixer.mix(music, 50, duck, duck_level), dtype='<i2').reshape(-1, 2).tolist() == expected_ducked

    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
      client.sendto(alerts.PREVIEW, alerts.ADDRESS)
    silent = bytes(len(mixer.preview) * 2)
    played = np.frombuffer(mixer.mix(silent, 100, False), dtype='<i2').reshape(-1, 2)
    assert played.any()
    np.testing.assert_array_equal(played[:, 0], np.frombuffer(mixer.preview, dtype='<i2'))
    np.testing.assert_array_equal(played[:, 0], played[:, 1])
    assert mixer.mix(music, 100, True) == music
  finally:
    mixer.sock.close()
    if tap.sock is not None:
      tap.sock.close()
