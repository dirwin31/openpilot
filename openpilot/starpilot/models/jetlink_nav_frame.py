"""The frame a navigation-aware model takes over Jetlink: the camera images, then the route map and next maneuver.

Jetlink sends a model as many bytes as its new_img input holds and never looks inside, so the navigation inputs ride
behind the camera's. tools/jetlink_nav/wrap.py gives a model the matching input.
"""
from __future__ import annotations

import math

import numpy as np

CAMERA_SHAPE = (2, 6, 128, 256)
FRAME_SHAPE = (2, 6, 150, 256)  # the fewest whole rows with room for the rest
MAP_SIZE = 256
COMMANDS = 46
DESIRES = 8
TURN_DESIRES = (1, 2, 5, 6)  # turn left/right and keep left/right: the map gives these instead

CAMERA_BYTES = math.prod(CAMERA_SHAPE)
FRAME_BYTES = math.prod(FRAME_SHAPE)
MAP_AT = CAMERA_BYTES
COMMAND_AT = MAP_AT + MAP_SIZE * MAP_SIZE
DISTANCE_AT = COMMAND_AT + COMMANDS
VALID_AT = DISTANCE_AT + 2
END = VALID_AT + 1
assert END <= FRAME_BYTES

DISTANCE_STEPS = 2560  # per hundred meters, the vector's unit: 4 cm, up to 25.6
DISTANCE_WEIGHTS = (256 / DISTANCE_STEPS, 1 / DISTANCE_STEPS)


def write_nav(frame: np.ndarray, image: np.ndarray | None, vector: np.ndarray | None) -> None:
  """Fill everything behind the camera images of `frame`, flat uint8; None for a map or maneuver there is none of."""
  tail = frame[MAP_AT:END]
  if image is None:
    tail[:COMMAND_AT - MAP_AT] = 0
  else:
    tail[:COMMAND_AT - MAP_AT] = image.reshape(-1)
  rest = frame[COMMAND_AT:END]
  rest[:] = 0
  if vector is not None:
    rest[:COMMANDS] = vector[:COMMANDS] != 0
    steps = int(min(max(round(float(vector[COMMANDS]) * DISTANCE_STEPS), 0), 0xFFFF))
    rest[COMMANDS], rest[COMMANDS + 1] = steps >> 8, steps & 0xFF
  rest[-1] = image is not None
