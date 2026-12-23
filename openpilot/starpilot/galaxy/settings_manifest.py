"""Galaxy settings sections served to StarPort, kept in sync with the web settings page."""

from __future__ import annotations

from collections.abc import Iterable


SETTINGS_SECTIONS: tuple[dict, ...] = (
  {
    "id": "lateral",
    "label": "Lateral (Steering)",
    "shortLabel": "Lateral",
    "icon": "steering",
    "pages": ("aol", "lane_change", "lane", "torque", "torque/developer"),
  },
  {
    "id": "longitudinal",
    "label": "Longitudinal (Speed & Following)",
    "shortLabel": "Longitudinal",
    "icon": "speed",
    "pages": (
      "profiles",
      "curve",
      "slc",
      "personalities",
      "aggressive",
      "standard",
      "relaxed",
      "traffic",
      "profiles/developer",
    ),
  },
  {
    "id": "wheel",
    "label": "Wheel Controls",
    "shortLabel": "Wheel",
    "icon": "wheel",
    "pages": ("wheel",),
  },
  {
    "id": "visual",
    "label": "Visual (Display & UI)",
    "shortLabel": "Visual",
    "icon": "eye",
    "pages": ("display", "appearance", "ui_layout", "favorites"),
  },
  {
    "id": "cameras",
    "label": "Camera Settings",
    "shortLabel": "Cameras",
    "icon": "eye",
    "pages": ("pip", "sentry", "vasm"),
  },
  {
    "id": "sounds",
    "label": "Sounds & Alerts",
    "shortLabel": "Sounds",
    "icon": "sound",
    "pages": ("sounds",),
  },
  {
    "id": "vehicle",
    "label": "Vehicle",
    "shortLabel": "Vehicle",
    "icon": "car",
    "pages": ("vehicle",),
  },
  {
    "id": "phone",
    "label": "Phone",
    "shortLabel": "Phone",
    "icon": "phone",
    "pages": (),
  },
  {
    "id": "device",
    "label": "Device & System",
    "shortLabel": "Device",
    "icon": "gear",
    "pages": ("power", "browser_preferences", "localization", "developer"),
  },
  {
    "id": "connections",
    "label": "Connections",
    "shortLabel": "Connections",
    "icon": "gear",
    "pages": ("data", "starport_options"),
  },
)

WEB_ONLY_PAGES: frozenset[str] = frozenset(("ui_layout", "favorites", "browser_preferences"))
NESTED_SUBPAGES: frozenset[str] = frozenset(("aggressive", "standard", "relaxed", "traffic"))
HIDDEN_PIP_ROW_LABELS: tuple[str, ...] = (
  "Visual camera crop editor",
  "Camera crop size",
  "Restore default camera crop",
)
HIDDEN_PIP_ROW_PREFIXES: tuple[str, ...] = ("Vehicle left crop", "Vehicle right crop")


def manifest_page_ids(valid_pages: Iterable[str]) -> tuple[str, ...]:
  """Ordered valid, non-web-only page IDs referenced by SETTINGS_SECTIONS."""
  allowed = set(valid_pages) - WEB_ONLY_PAGES
  return tuple(dict.fromkeys(page_id for section in SETTINGS_SECTIONS for page_id in section["pages"] if page_id in allowed))


def hub_manifest(
  page_titles: dict[str, str],
  page_levels: dict[str, list],
  valid_pages: Iterable[str],
  hub_row_pages: Iterable[str] = (),
) -> dict:
  """Build the hub manifest; hub pages missing from SETTINGS_SECTIONS land in Device."""
  allowed = set(valid_pages) - WEB_ONLY_PAGES - NESTED_SUBPAGES
  placed: set[str] = set()

  def entry(page_id: str) -> dict:
    placed.add(page_id)
    return {
      "id": page_id,
      "title": page_titles.get(page_id) or page_id.replace("_", " ").title(),
      "levels": list(page_levels.get(page_id) or ["simple"]),
    }

  sections_out: list[dict] = []
  for section in SETTINGS_SECTIONS:
    pages = [entry(page_id) for page_id in section["pages"] if page_id in allowed]
    sections_out.append({**section, "pages": pages})

  device_pages = next(s["pages"] for s in sections_out if s["id"] == "device")
  for page_id in hub_row_pages:
    if page_id in allowed and page_id not in placed:
      device_pages.append(entry(page_id))

  return {
    "version": 1,
    "sections": [section for section in sections_out if section["pages"]],
    "hiddenRowLabels": list(HIDDEN_PIP_ROW_LABELS),
    "hiddenRowPrefixes": list(HIDDEN_PIP_ROW_PREFIXES),
  }
