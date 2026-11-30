"""Shared server-driven Galaxy settings section manifest for Web and StarPort."""

from __future__ import annotations

from collections.abc import Iterable


SETTINGS_SECTIONS: tuple[dict, ...] = (
  {
    "id": "lateral",
    "label": "Lateral (Steering)",
    "shortLabel": "Lateral",
    "icon": "steering",
    "biIcon": "bi-arrows-move",
    "pages": ("aol", "lane_change", "lane", "torque", "torque/developer"),
  },
  {
    "id": "longitudinal",
    "label": "Longitudinal (Speed & Following)",
    "shortLabel": "Longitudinal",
    "icon": "speed",
    "biIcon": "bi-speedometer2",
    "pages": (
      "profiles",
      "conditional",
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
    "biIcon": "bi-controller",
    "pages": ("wheel",),
  },
  {
    "id": "visual",
    "label": "Visual (Display & UI)",
    "shortLabel": "Visual",
    "icon": "eye",
    "biIcon": "bi-eye",
    "pages": ("display", "appearance", "ui_layout", "favorites", "pip"),
  },
  {
    "id": "sounds",
    "label": "Sounds & Alerts",
    "shortLabel": "Sounds",
    "icon": "sound",
    "biIcon": "bi-volume-up",
    "pages": ("sounds",),
  },
  {
    "id": "vehicle",
    "label": "Vehicle",
    "shortLabel": "Vehicle",
    "icon": "car",
    "biIcon": "bi-car-front",
    "pages": ("vehicle",),
  },
  {
    "id": "device",
    "label": "Device & System",
    "shortLabel": "Device",
    "icon": "gear",
    "biIcon": "bi-hdd",
    "pages": ("power", "data", "starport_options", "browser_preferences", "localization", "developer"),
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
  """Return ordered valid non-web-only page IDs referenced by SETTINGS_SECTIONS."""
  allowed = set(valid_pages)
  ordered: list[str] = []
  seen: set[str] = set()
  for section in SETTINGS_SECTIONS:
    for page_id in section["pages"]:
      if page_id in allowed and page_id not in WEB_ONLY_PAGES and page_id not in seen:
        seen.add(page_id)
        ordered.append(page_id)
  return tuple(ordered)


def hub_manifest(
  page_titles: dict[str, str],
  page_levels: dict[str, list[str]],
  valid_pages: Iterable[str],
  hub_row_pages: Iterable[str] = (),
) -> dict:
  """Build the server-driven hub manifest consumed by StarPort and Galaxy clients."""
  allowed = set(valid_pages)
  placed: set[str] = set()
  sections_out: list[dict] = []

  for section in SETTINGS_SECTIONS:
    pages_out: list[dict] = []
    for page_id in section["pages"]:
      if page_id not in allowed or page_id in WEB_ONLY_PAGES or page_id in NESTED_SUBPAGES:
        continue
      placed.add(page_id)
      pages_out.append({
        "id": page_id,
        "title": page_titles.get(page_id) or page_id.replace("_", " ").title(),
        "levels": list(page_levels.get(page_id) or ["simple"]),
      })
    sections_out.append({
      "id": section["id"],
      "label": section["label"],
      "shortLabel": section["shortLabel"],
      "icon": section["icon"],
      "biIcon": section["biIcon"],
      "pages": pages_out,
    })

  # Auto-discover any hub row page not yet placed in SETTINGS_SECTIONS.
  device_section = next((s for s in sections_out if s["id"] == "device"), None)
  if device_section is None:
    device_section = {
      "id": "device",
      "label": "Device & System",
      "shortLabel": "Device",
      "icon": "gear",
      "biIcon": "bi-hdd",
      "pages": [],
    }
    sections_out.append(device_section)

  for page_id in hub_row_pages:
    if (
      page_id
      and page_id in allowed
      and page_id not in WEB_ONLY_PAGES
      and page_id not in NESTED_SUBPAGES
      and page_id not in placed
    ):
      placed.add(page_id)
      device_section["pages"].append({
        "id": page_id,
        "title": page_titles.get(page_id) or page_id.replace("_", " ").title(),
        "levels": list(page_levels.get(page_id) or ["simple"]),
      })

  return {
    "version": 1,
    "sections": [section for section in sections_out if section["pages"]],
    "hiddenRowLabels": list(HIDDEN_PIP_ROW_LABELS),
    "hiddenRowPrefixes": list(HIDDEN_PIP_ROW_PREFIXES),
  }

