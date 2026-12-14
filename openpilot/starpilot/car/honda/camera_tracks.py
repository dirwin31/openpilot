"""Whether the 2022+ Civic camera's vehicle list takes part in radard's lead selection.

The car's radar interface publishes the camera's vehicles as radarTracks points for display either way
(opendbc/car/honda/camera_objects.py); radard reads this choice when it starts, so a change applies next drive.
"""

KEY = "CivicCameraRadarTracks"


def capability(cp) -> tuple | None:
  from opendbc.car.honda.values import CAR

  try:
    if (cp.brand != "honda" or cp.carFingerprint != CAR.HONDA_CIVIC_2022 or not cp.radarUnavailable or
        not cp.openpilotLongitudinalControl or cp.notCar or cp.passive or cp.dashcamOnly):
      return None
    return (str(cp.carFingerprint), cp.carVin, int(cp.flags), bool(cp.openpilotLongitudinalControl), bool(cp.pcmCruise))
  except (AttributeError, TypeError, ValueError):
    return None
