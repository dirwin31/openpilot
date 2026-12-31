"""The warp Jetlink sends a navigation-aware model from: the small model's camera images with the route map behind them."""
from __future__ import annotations

import numpy as np

from openpilot.starpilot.models import jetlink_nav_frame as layout


def takes(model_w: int, model_h: int) -> bool:
  """Whether the model Jetlink sized the warp for is one with room for the navigation inputs."""
  return (2, 6, model_h // 2, model_w // 2) == layout.FRAME_SHAPE


class NavWarp:
  def __init__(self, camera):
    """`camera`: the warp that makes the images (jetlink_warp.CatalogWarp)."""
    self._camera = camera
    self._images = np.frombuffer(camera.output, dtype=np.uint8)
    if self._images.nbytes != layout.CAMERA_BYTES:
      raise RuntimeError(f"the camera warp makes {self._images.nbytes} bytes, not {layout.CAMERA_BYTES}")
    self._frame = np.zeros(layout.FRAME_BYTES, dtype=np.uint8)
    self.output = memoryview(self._frame)
    self.sending = f"{camera.sending}, with the route map"
    self._next: tuple[np.ndarray | None, np.ndarray | None] = (None, None)
    self.map_given = False  # the last frame started carried a map

  def give(self, image: np.ndarray | None, vector: np.ndarray | None) -> None:
    """The route map and maneuver for the next frame, and only that one: a frame nobody gave any is sent without."""
    self._next = image, vector

  def start(self, frame: int, big_frame: int, tfm, big_tfm) -> None:
    self._camera.start(frame, big_frame, tfm, big_tfm)
    (image, vector), self._next = self._next, (None, None)
    layout.write_nav(self._frame, image, vector)
    self.map_given = image is not None

  def wait(self) -> None:
    self._camera.wait()
    np.copyto(self._frame[:layout.CAMERA_BYTES], self._images)
