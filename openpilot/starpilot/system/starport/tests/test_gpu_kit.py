import hashlib
import json
import os
import sys
import uuid

from openpilot.common.basedir import BASEDIR
from openpilot.starpilot.system.starport import gpu_kit, view
from openpilot.starpilot.system.starport.frame_source import FrameRequest


def sha256(path):
  return hashlib.sha256(path.read_bytes()).hexdigest()


def test_kit_files_match_their_manifest():
  manifest = json.loads((gpu_kit.KIT / 'manifest.json').read_text())
  files = {str(path.relative_to(gpu_kit.KIT)) for path in gpu_kit.KIT.rglob('*') if path.is_file() and '__pycache__' not in path.parts}
  files.discard('manifest.json')
  assert files <= set(manifest['files'])
  # The Mac test runtime copies no native files; a checkout has them all.
  assert all(name.endswith('.so') for name in set(manifest['files']) - files)
  for name in files:
    assert sha256(gpu_kit.KIT / name) == manifest['files'][name], name


def test_kit_extension_is_built_from_the_current_source():
  # Rebuild gpu_raylib/_raylib_extra.so against Raylib post106 when this source changes.
  extension = json.loads((gpu_kit.KIT / 'manifest.json').read_text())['extension']
  assert sha256(gpu_kit.Path(BASEDIR) / extension['source']) == extension['source_sha256']


def test_kit_is_used_only_on_the_device(monkeypatch, tmp_path):
  (tmp_path / 'raylib_nb').mkdir()
  (tmp_path / 'raylib_nb' / '__init__.py').touch()
  (tmp_path / '_raylib_extra.so').touch()
  monkeypatch.setattr(gpu_kit, 'KIT', tmp_path)
  monkeypatch.setattr(gpu_kit, 'EXTENSION', tmp_path / '_raylib_extra.so')
  monkeypatch.setattr(gpu_kit.os.path, 'exists', lambda path: path == '/AGNOS')
  assert gpu_kit.available()
  monkeypatch.setattr(gpu_kit.os.path, 'exists', lambda path: False)
  assert not gpu_kit.available()


def test_kit_raylib_comes_first_without_changing_the_rest():
  base = {'PYTHONPATH': '/data/openpilot', 'HOME': '/root'}
  env = gpu_kit.environment(base)
  assert env == {'PYTHONPATH': f'{gpu_kit.KIT}{os.pathsep}/data/openpilot', 'HOME': '/root'}
  assert base == {'PYTHONPATH': '/data/openpilot', 'HOME': '/root'}
  assert gpu_kit.environment({})['PYTHONPATH'] == str(gpu_kit.KIT)


def test_extension_follows_the_raylib_that_was_imported():
  assert gpu_kit.extension_for(str(gpu_kit.KIT / 'raylib_nb' / '__init__.py')) == gpu_kit.EXTENSION
  assert gpu_kit.extension_for('/usr/local/venv/lib/python3.12/site-packages/raylib_nb/__init__.py') is None


def test_car_view_renders_in_software_unless_the_gpu_kit_is_asked_for(monkeypatch):
  monkeypatch.setattr(gpu_kit, 'available', lambda: True)
  monkeypatch.delenv('STARPORT_GPU_RAYLIB', raising=False)
  source = view.ViewSource('car', FrameRequest(1280, 720, 0, 0, 33_333), lambda event, **fields: None, synthetic=True)
  try:
    assert not source.gpu_raylib
  finally:
    source.close()


def test_car_view_falls_back_to_software_raylib_without_spending_a_restart(tmp_path, monkeypatch):
  monkeypatch.setattr(gpu_kit, 'available', lambda: True)
  monkeypatch.setenv('STARPORT_GPU_RAYLIB', '1')
  monkeypatch.setattr(gpu_kit, 'environment', lambda base: {**base, 'STARPORT_TEST_GPU': '1'})
  events = []
  script = "import os, sys, time; sys.exit(3) if os.environ.get('STARPORT_TEST_GPU') else time.sleep(60)"
  source = view.ViewSource('car', FrameRequest(1280, 720, 0, 0, 33_333), lambda event, **fields: events.append((event, fields)),
                           car_path=str(tmp_path / 'frame'), touch_path=str(tmp_path / 'touch'),
                           control_path=f"/tmp/aa-control-{uuid.uuid4().hex}.sock",
                           renderer_command=[sys.executable, '-c', script], renderer_log=tmp_path / 'car_ui.log')
  try:
    assert source.gpu_raylib and source.process is not None
    source.process.wait(timeout=10)
    source.check(100.0)
    assert ('car_view_software', {'reason': 'renderer exited with 3'}) in events
    assert not source.gpu_raylib and not source.restarts and source.view == 'car'
    assert source.process.poll() is None
  finally:
    source.close()
