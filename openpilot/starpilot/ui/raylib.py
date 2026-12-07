"""Native Raylib API shared by StarPilot and upstream widgets."""
import importlib.util
import sys

import raylib_nb as rl
from raylib_nb._backend import native

from openpilot.starpilot.system.starport.gpu_kit import extension_for

native_library_path = native.__file__
if native_library_path is None:
  raise RuntimeError("The active Raylib backend has no native library path")


def _load_extension():
  path = extension_for(rl.__file__)
  if path is None:
    from openpilot.starpilot.ui.native import _raylib_extra
    return _raylib_extra
  # StarPort's GPU Raylib brings the extension built against it.
  name = "openpilot.starpilot.ui.native._raylib_extra"
  spec = importlib.util.spec_from_file_location(name, path)
  if spec is None or spec.loader is None:
    raise ImportError(f"Cannot load {path}")
  module = importlib.util.module_from_spec(spec)
  sys.modules[name] = module
  spec.loader.exec_module(module)
  return module


_raylib_extra = _load_extension()
_raylib_extra.install(rl, native_library_path)
