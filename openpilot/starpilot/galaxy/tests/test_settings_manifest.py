"""Verify Galaxy settings manifest parity with Web UI and hub auto-discovery."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
import secrets
from types import SimpleNamespace
from typing import Any
import threading
import unittest

from openpilot.starpilot.galaxy.settings_manifest import (
  NESTED_SUBPAGES,
  SETTINGS_SECTIONS,
  WEB_ONLY_PAGES,
  hub_manifest,
  manifest_page_ids,
)
from openpilot.starpilot.ui.feature_settings_state import SettingLevel, is_heading, setting_levels

REPO_ROOT = Path(__file__).parents[4]
SETTINGS_JS = REPO_ROOT / "openpilot/starpilot/galaxy/web/js/settings.js"
SETTINGS_PY = REPO_ROOT / "openpilot/starpilot/galaxy/settings.py"


def _parse_js_sections() -> list[dict]:
  text = SETTINGS_JS.read_text()
  match = re.search(r"export const SETTINGS_SECTIONS = Object\.freeze\(\[(.*?)\]\)", text, re.DOTALL)
  assert match is not None, "Could not locate SETTINGS_SECTIONS in settings.js"
  items = []
  for entry in re.finditer(r"\{([^}]+)\}", match.group(1)):
    block = entry.group(1)
    sec_id = re.search(r'id:\s*"([^"]+)"', block)
    label = re.search(r'label:\s*"([^"]+)"', block)
    pages_m = re.search(r"pages:\s*\[([^\]]*)\]", block)
    assert sec_id and label and pages_m
    pages = json.loads("[" + pages_m.group(1) + "]")
    items.append({"id": sec_id.group(1), "label": label.group(1), "pages": tuple(pages)})
  return items


class TestSettingsManifest(unittest.TestCase):
  def test_manifest_matches_galaxy_web_sections(self):
    js_sections = _parse_js_sections()
    py_sections = [{"id": s["id"], "label": s["label"], "pages": s["pages"]} for s in SETTINGS_SECTIONS]
    self.assertEqual(py_sections, js_sections)

  def test_hub_manifest_filters_web_only_and_auto_discovers_new_hub_pages(self):
    valid_pages = set(manifest_page_ids(
      p for sec in SETTINGS_SECTIONS for p in sec["pages"]
    )) | WEB_ONLY_PAGES | NESTED_SUBPAGES | {"brand_new_feature"}
    titles = {p: p.replace("_", " ").title() for p in valid_pages}
    levels = {p: ["simple"] for p in valid_pages}
    manifest = hub_manifest(titles, levels, valid_pages, hub_row_pages=("aol", "brand_new_feature"))
    all_page_ids = [p["id"] for sec in manifest["sections"] for p in sec["pages"]]
    for web_only in WEB_ONLY_PAGES:
      self.assertNotIn(web_only, all_page_ids)
    for nested in NESTED_SUBPAGES:
      self.assertNotIn(nested, all_page_ids)
    self.assertIn("brand_new_feature", all_page_ids)
    device = next(sec for sec in manifest["sections"] if sec["id"] == "device")
    self.assertTrue(any(p["id"] == "brand_new_feature" for p in device["pages"]))

  def test_gateway_hub_page_includes_manifest(self):
    source = ast.parse(SETTINGS_PY.read_text())
    constants = [
      node
      for node in source.body
      if isinstance(node, ast.Assign)
      and any(isinstance(t, ast.Name) and t.id in ("PAGES", "MAX_VIEWS", "TTL", "CAR_CONTROL_SECTIONS") for t in node.targets)
    ]
    gateway = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "SettingsGateway")
    page_fn = next(node for node in gateway.body if isinstance(node, ast.FunctionDef) and node.name == "_render_page")
    namespace: dict[str, Any] = {
      "hashlib": hashlib,
      "secrets": secrets,
      "SettingsUnavailable": RuntimeError,
      "_session_key": lambda token: token.encode(),
      "_projection": lambda row, level: {},
      "_View": lambda *args: args,
      "is_heading": is_heading,
      "setting_levels": setting_levels,
      "read_mode": lambda _: {"mode": "simple"},
    }
    exec(compile(ast.Module(body=constants + [page_fn], type_ignores=[]), "settings.py", "exec"), namespace)
    states = {
      name: SimpleNamespace(
        page=name,
        title=name.replace("_", " ").title(),
        subtitle="",
        parked=True,
        rows=(SimpleNamespace(key="k", page="", choices=("Off", "On"), level=None),),
        level=SettingLevel.SIMPLE,
        row_level=lambda row: SettingLevel.SIMPLE,
      )
      for name in namespace["PAGES"]
    }
    states["hub"] = SimpleNamespace(
      page="hub",
      title="Driving Controls",
      subtitle="",
      parked=True,
      rows=tuple(SimpleNamespace(key="", page=p, choices=(), level=None) for p in ("aol", "lane", "slc")),
      level=SettingLevel.SIMPLE,
      row_level=lambda row: SettingLevel.SIMPLE,
    )
    owner = SimpleNamespace(
      params=None,
      views={},
      lock=threading.Lock(),
      clock=lambda: 100.0,
      _clean=lambda: None,
      _read_context=lambda: SimpleNamespace(cp=SimpleNamespace(carFingerprint="TESLA_MODEL_Y"), cp_raw=b"cp"),
      _state=lambda page, _ctx: states[page],
      _child_pages=lambda _ctx: {},
      _state_marks=lambda page, _ctx: (states[page], frozenset(), {}, False, frozenset()),
    )
    result = namespace["_render_page"](owner, "hub", "session", b"generation")
    self.assertIn("manifest", result)
    self.assertEqual(result["manifest"]["version"], 1)
    sec_ids = [sec["id"] for sec in result["manifest"]["sections"]]
    self.assertEqual(sec_ids, ["lateral", "longitudinal", "wheel", "visual", "cameras", "sounds", "vehicle", "device", "connections"])
    self.assertIn("power", result["pageLevels"])
    self.assertIn("sounds", result["pageLevels"])


if __name__ == "__main__":
  unittest.main()

