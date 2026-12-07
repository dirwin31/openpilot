"""StarPort's GPU Raylib, so the car view keeps rendering on the GPU when the UI renders in software.

AGNOS 20.8 moved the UI to Raylib post115, which renders on the CPU. The car view
runs in its own process, so it loads Raylib post106, the last GPU build, from
``gpu_raylib`` instead, together with the ``_raylib_extra`` built against it.
``gpu_raylib/manifest.json`` records where each file came from.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

KIT = Path(__file__).resolve().with_name("gpu_raylib")
EXTENSION = KIT / "_raylib_extra.so"


def available() -> bool:
  """The kit holds only the comma backend, so it is used on the device only."""
  return os.path.exists("/AGNOS") and (KIT / "raylib_nb" / "__init__.py").is_file() and EXTENSION.is_file()


def environment(base: Mapping[str, str]) -> dict[str, str]:
  """``base`` with the kit's Raylib ahead of the installed one."""
  return {**base, "PYTHONPATH": os.pathsep.join(path for path in (str(KIT), base.get("PYTHONPATH", "")) if path)}


def extension_for(raylib_init: str) -> Path | None:
  """The kit's extension when ``raylib_nb`` was imported from the kit.

  nanobind types do not cross Raylib builds, so each Raylib needs the extension built against it.
  """
  return EXTENSION if Path(raylib_init).resolve().parent == KIT / "raylib_nb" else None
