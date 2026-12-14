"""Birds-eye view in the road camera's place: the large layout's road camera choice, else the legacy ``driveRender`` field."""

FIELD = "driveRender"


def enabled(document) -> bool:
  """The legacy saved choice: on only for a document that says so."""
  return isinstance(document, dict) and document.get(FIELD) is True


def chosen(document) -> bool:
  """The large layout's road camera shows the birds-eye view; documents without that widget use the legacy field."""
  layouts = document.get("layouts") if isinstance(document, dict) else None
  camera = layouts.get("large", {}).get("road_camera") if isinstance(layouts, dict) else None
  return camera.get("display") == "birds_eye" if isinstance(camera, dict) else enabled(document)


def read(params) -> bool:
  """The legacy saved choice; needs only the read interface (ProjectionParams works)."""
  from openpilot.starpilot.ui.onroad_customization import read_customization
  return enabled(read_customization(params))
