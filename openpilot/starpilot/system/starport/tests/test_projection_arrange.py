from openpilot.starpilot.system.starport import projection_tools as tools
from openpilot.starpilot.system.starport.projection_arrange import LayoutArranger
from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport, layout_metadata_for_viewport

VIEWPORT = (1920, 1080)


def status(editable=True):
  return {"editable": editable, "revision": "r1", "document": default_layout_for_viewport(VIEWPORT),
          "metadata": layout_metadata_for_viewport(VIEWPORT)}


def test_dragging_moves_a_widget_inside_the_screen_and_cancel_restores_it():
  arranger = LayoutArranger(*VIEWPORT)
  assert not arranger.start(status(editable=False))
  saved = status()
  assert arranger.start(saved)
  _, x, y, _, _ = arranger.rects()[0]
  arranger.touch("down", x + 5, y + 5)
  key = arranger._drag[0]  # the topmost widget there
  _, x, y, width, height = next(r for r in arranger.rects() if r[0] == key)
  arranger.touch("up", x + 5, y + 5)
  arranger.touch("down", x + 5, y + 5)
  arranger.touch("move", x + 105, y + 55)
  arranger.touch("up", x + 105, y + 55)
  bounds = layout_metadata_for_viewport(VIEWPORT)["bounds"]
  expected = (min(int(x) + 100, bounds["x"] + bounds["width"] - int(width)), min(int(y) + 50, bounds["y"] + bounds["height"] - int(height)))
  assert (arranger.document["widgets"][key]["x"], arranger.document["widgets"][key]["y"]) == expected
  arranger.touch("down", x + 105, y + 55)
  arranger.touch("move", 99999, 99999)
  assert arranger.document["widgets"][key]["x"] + width <= bounds["x"] + bounds["width"]
  assert arranger.document["widgets"][key]["y"] + height <= bounds["y"] + bounds["height"]
  bx, by, bw, bh = arranger.buttons()["cancel"]
  arranger.touch("down", bx + 5, by + 5)
  assert arranger.touch("up", bx + 5, by + 5) == "cancel"
  assert saved["document"]["widgets"][key]["x"] == int(x)  # the saved layout was never changed


def test_save_button_and_layout_tool_page():
  arranger = LayoutArranger(*VIEWPORT)
  arranger.start(status())
  bx, by, bw, bh = arranger.buttons()["save"]
  arranger.touch("down", bx + 5, by + 5)
  assert arranger.touch("up", bx + bw + 50, by + 5) is None  # slid off the button
  arranger.touch("down", bx + 5, by + 5)
  assert arranger.touch("up", bx + 5, by + 5) == "save"
  rows = tools.layout_rows(status())
  assert rows[0]["localAction"] == "arrange" and rows[0]["button"] == "Arrange"
  key = next(r["key"] for r in rows if r.get("key", "").startswith("widget:"))
  path, body = tools.layout_write(status(), key, "Off")
  assert path == "/api/starport/layout" and body["revision"] == "r1"
  assert body["document"]["widgets"][key.removeprefix("widget:")]["enabled"] is False
