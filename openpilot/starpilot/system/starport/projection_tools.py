"""Galaxy tool pages for the StarPort settings drawer: each tool's main controls as drawer rows, saved through its own web API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

PREFIX = "tool:"
SECTION = {"id": "tools", "label": "Tools", "shortLabel": "Tools", "icon": "tools"}
OFF_ON = ["Off", "On"]
JETLINK_MODES = {"off": "Off", "usb": "USB", "ios": "iPhone"}
SIDES = {"left": "Left", "right": "Right"}
AUDIO_ROUTES = {"phone": "Phone", "music": "Music"}
MUSIC_SOURCES = {"spotify": "Spotify Connect", "phone": "Phone relay"}


def switch(key: str, label: str, on, *, available: bool = True, reason: str = "") -> dict:
  return {"key": key, "label": label, "value": "On" if on else "Off", "choices": OFF_ON, "available": available, "reason": reason}


def select(key: str, label: str, value: str, choices: list[str], *, available: bool = True, reason: str = "",
           picker: bool = False) -> dict:
  return {"key": key, "label": label, "value": value, "choices": choices, "available": available and len(choices) > 1, "reason": reason,
          "picker": picker}


def slider(key: str, label: str, value, minimum: float, maximum: float, step: float, unit: str = "", *,
           available: bool = True, reason: str = "") -> dict:
  return {"key": key, "label": label, "value": value, "minimum": minimum, "maximum": maximum, "step": step, "unit": unit,
          "available": available, "reason": reason}


def readout(label: str, value, reason: str = "") -> dict:
  return {"label": label, "value": str(value), "status": True, "available": False, "reason": reason}


def _on(value) -> bool:
  return value == "On"


def _named(items: list[dict], label_key: str = "label") -> dict[str, str]:
  """Display name -> id, with a duplicate name told apart by its id."""
  names: dict[str, str] = {}
  for item in items:
    name = str(item.get(label_key) or item["value"])
    names[f"{name} ({item['value']})" if name in names else name] = item["value"]
  return names


def _key_of(names: dict[str, str], ident: str, fallback: str = "") -> str:
  return next((name for name, value in names.items() if value == ident), fallback)


# Models and JetLink

def _small_models(status):
  return _named([m for m in status.get("models", []) if m.get("small") and m.get("selectable")])


def _big_models(status):
  names = _named([m for m in status.get("models", []) if not m.get("small") and m.get("selectable")])
  return {str(status.get("bigNoneLabel") or "None"): "", **names}


def models_rows(status: dict) -> list[dict]:
  busy = bool(status.get("downloading")) and not status.get("refreshing")
  randomizer = bool(status.get("randomizer"))
  reason = ("Wait for the model download to finish." if busy else "Turn Model Randomizer off to choose a model." if randomizer else
            "Applies next drive. Download more models in Galaxy.")
  small = _small_models(status)
  rows = [select("small", "Driving model", _key_of(small, status.get("activeSmallModel", ""), "Unknown"), list(small),
                 available=not busy and not randomizer, reason=reason, picker=True)]
  if status.get("jetlinkBig") or status.get("gpuAvailable"):
    big = _big_models(status)
    rows.append(select("big", "Big model", _key_of(big, status.get("activeBigModel", ""), "Unknown"), list(big),
                       available=not busy and not randomizer, reason=reason, picker=True))
  rows.append(switch("randomizer", "Model Randomizer", randomizer, reason="Picks a different installed model each drive."))
  jetlink = status.get("jetlink") or {}
  parked = bool((status.get("capabilities") or {}).get("jetlink"))
  if jetlink.get("supported"):
    held = "" if parked else "Park the vehicle to change JetLink."
    rows.append(select("jetlink", "JetLink", JETLINK_MODES.get(jetlink.get("mode"), "Off"), list(JETLINK_MODES.values()),
                       available=parked, reason=held or "Runs the big model on a phone. USB uses the USB-C port."))
    if jetlink.get("mode") in ("usb", "ios"):
      rows.append(switch("chargePhone", "Charge the phone", jetlink.get("chargePhone"), available=parked, reason=held))
      state = " · ".join(str(part) for part in (jetlink.get("state"), jetlink.get("progress")) if part)
      rows.append(readout("JetLink status", state or "Unknown"))
  return rows


def models_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key in ("small", "big"):
    names = _small_models(status) if key == "small" else _big_models(status)
    if value not in names:
      raise ValueError("Choose a listed model")
    return "/api/models/active", {"profile": key, "model": names[value]}
  if key == "randomizer":
    return "/api/models/preferences", {"randomizer": _on(value)}
  if key == "jetlink":
    mode = next((mode for mode, label in JETLINK_MODES.items() if label == value), None)
    if mode is None:
      raise ValueError("Choose Off, USB, or iPhone")
    return "/api/models/jetlink", {"mode": mode}
  if key == "chargePhone":
    return "/api/models/jetlink", {"chargePhone": _on(value)}
  raise ValueError("Unknown model setting")


# Spotify and phone music

def music_rows(status: dict) -> list[dict]:
  if not status.get("enabled"):
    return [switch("enabled", "Spotify and phone music", False, reason="Finish setup in Galaxy first." if not status.get("keyPresent") else "")]
  prefs = status.get("preferences") or {}
  phone = str(prefs.get("phoneName") or "")
  rows = [switch("enabled", "Spotify and phone music", True),
          select("source", "Music source", MUSIC_SOURCES.get(prefs.get("source"), "Spotify Connect"), list(MUSIC_SOURCES.values()),
                 available=bool(prefs.get("phoneAddress")) or prefs.get("source") == "phone",
                 reason=f"Phone relay plays {phone}." if phone else "Choose a phone for phone relay in Galaxy first."),
          switch("pullOnroad", "Start in the car", prefs.get("pullOnroad"), reason="Moves playback to the car when a drive starts."),
          slider("initialVolume", "Start volume", prefs.get("initialVolume", 60), 0, 100, 5, "%")]
  if prefs.get("output") == "starport":
    rows += [switch("carAlerts", "Alerts on car speakers", prefs.get("carAlerts")),
             slider("alertVolume", "Alert volume", prefs.get("alertVolume", 60), 0, 100, 5, "%", available=bool(prefs.get("carAlerts"))),
             switch("duckAlerts", "Lower music for alerts", prefs.get("duckAlerts")),
             slider("duckLevel", "Music level during alerts", prefs.get("duckLevel", 50), 0, 100, 5, "%",
                    available=bool(prefs.get("duckAlerts"))),
             switch("muteCommaAlerts", "Mute alerts on the comma", prefs.get("muteCommaAlerts"))]
  service = status.get("service") or {}
  if service.get("message"):
    rows.append(readout("Status", service["message"]))
  return rows


def music_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key == "enabled":
    return "/api/spotify/enable", {"enabled": _on(value)}
  if key == "source":
    source = next((name for name, label in MUSIC_SOURCES.items() if label == value), None)
    if source is None:
      raise ValueError("Choose Spotify Connect or Phone relay")
    return "/api/spotify/preferences", {"source": source}
  if key in ("pullOnroad", "carAlerts", "duckAlerts", "muteCommaAlerts"):
    return "/api/spotify/preferences", {key: _on(value)}
  if key in ("initialVolume", "alertVolume", "duckLevel"):
    return "/api/spotify/preferences", {key: int(float(value))}
  raise ValueError("Unknown music setting")


# Phone Screen

def _phones(status):
  return {"None": None, **{str(p.get("name") or p["address"]): p for p in status.get("phones", [])}}


def phone_rows(status: dict) -> list[dict]:
  enabled = bool(status.get("enabled"))
  phones = _phones(status)
  preferred = next((name for name, p in phones.items() if p and p["address"] == status.get("preferredPhone")), "None")
  rows = [switch("enabled", "Phone Screen", enabled, reason="Shows CarPlay or Android Auto from your phone."),
          select("preferredPhone", "Phone", preferred, list(phones), available=enabled, picker=True),
          select("side", "Side", SIDES.get(status.get("side"), "Left"), [SIDES[s] for s in status.get("sides", SIDES) if s in SIDES],
                 available=enabled),
          select("audio", "Phone audio", AUDIO_ROUTES.get(status.get("audio"), "Music"),
                 [AUDIO_ROUTES[a] for a in status.get("audioRoutes", AUDIO_ROUTES) if a in AUDIO_ROUTES], available=enabled),
          switch("onroadDisconnect", "Disconnect when the drive ends", status.get("onroadDisconnect"), available=enabled)]
  if status.get("message"):
    rows.append(readout("Status", status["message"]))
  return rows


def phone_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key in ("enabled", "onroadDisconnect"):
    return "/api/phone-projection", {key: _on(value)}
  if key == "preferredPhone":
    phones = _phones(status)
    if value not in phones:
      raise ValueError("Choose a paired phone")
    phone = phones[value]
    return "/api/phone-projection", {key: None if phone is None else {"kind": phone["kind"], "address": phone["address"]}}
  for field, labels in (("side", SIDES), ("audio", AUDIO_ROUTES)):
    if key == field:
      choice = next((name for name, label in labels.items() if label == value), None)
      if choice is None:
        raise ValueError("Choose a listed option")
      return "/api/phone-projection", {key: choice}
  raise ValueError("Unknown Phone Screen setting")


# Navigation

NAV_SWITCHES = (("avoidTolls", "Avoid tolls"), ("avoidHighways", "Avoid highways"), ("avoidFerries", "Avoid ferries"),
                ("phoneNavigation", "Use phone navigation"))


NO_DESTINATION = "None"
PLACE_LABELS = {"home": "Home", "work": "Work"}


def _places(status: dict) -> dict[str, dict]:
  """Saved and recent places by display name: Home and Work first, then favorites, then recents."""
  places: dict[str, dict] = {}
  favorites = sorted(status.get("favorites") or [], key=lambda p: p.get("label") not in PLACE_LABELS)
  for place in [*favorites, *(status.get("recents") or [])]:
    name = PLACE_LABELS.get(place.get("label"), str(place.get("name") or ""))
    if name and place.get("id") not in {p.get("id") for p in places.values()}:
      places[f"{name} ({str(place.get('address') or place['id'])[:24]})" if name in places else name] = place
  current = status.get("destination")
  if current and current.get("id") not in {p.get("id") for p in places.values()}:
    places[str(current.get("name") or "Current destination")] = current
  return places


def navigation_rows(status: dict) -> list[dict]:
  places = _places(status)
  current = (status.get("destination") or {}).get("id")
  going = next((name for name, place in places.items() if place.get("id") == current), NO_DESTINATION) if current else NO_DESTINATION
  rows = [select("destination", "Destination", going, [NO_DESTINATION, *places], picker=True,
                 reason="Pick a saved or recent place. Search for new places in Galaxy.")]
  rows += [switch(key, label, status.get(key)) for key, label in NAV_SWITCHES if key in status]
  rows.append(slider("turnSlowdownPercent", "Turn slowdown", status.get("turnSlowdownPercent", 50), 0, 100, 5, "%",
                     reason="How much to slow for turns on the route. Park to change."))
  return rows


def navigation_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key == "destination":
    if value == NO_DESTINATION:
      return "/api/navigation/action", {"action": "clear", "revision": status.get("revision")}
    place = _places(status).get(value)
    if place is None:
      raise ValueError("Choose a listed place")
    chosen = {field: place[field] for field in ("name", "latitude", "longitude", "address") if field in place}
    return "/api/navigation/action", {"action": "select", "revision": status.get("revision"), "destination": chosen}
  if key in dict(NAV_SWITCHES):
    patch = {key: _on(value)}
  elif key == "turnSlowdownPercent":
    patch = {key: int(float(value))}
  else:
    raise ValueError("Unknown navigation setting")
  return "/api/navigation/action", {"action": "configure", "revision": status.get("revision"), "patch": patch}


# StarPort: read-only here, since turning it off from the car would drop this screen

def starport_rows(status: dict) -> list[dict]:
  identity = status.get("identity") or {}
  rows = [readout("StarPort", "On" if status.get("enabled") else "Off", "Connection options are in Device → StarPort."),
          readout("Android Auto app", identity.get("app_version") or ("Installed" if identity.get("installed") else "Missing"))]
  if identity.get("days_left") is not None:
    rows.append(readout("App identity", f"{identity['days_left']} days left"))
  return rows


def starport_write(status: dict, key: str, value) -> tuple[str, dict]:
  raise ValueError("Change StarPort in Galaxy")


@dataclass(frozen=True)
class Tool:
  id: str
  title: str
  subtitle: str
  path: str
  rows: Callable[[dict], list[dict]]
  write: Callable[[dict, str, object], tuple[str, dict]]


TOOLS = (
  Tool("models", "Models", "Driving model and JetLink.", "/api/models/manager", models_rows, models_write),
  Tool("music", "Music", "Spotify and phone music.", "/api/spotify/setup", music_rows, music_write),
  Tool("phone", "Phone Screen", "CarPlay and Android Auto from your phone.", "/api/phone-projection", phone_rows, phone_write),
  Tool("navigation", "Navigation", "Route options.", "/api/navigation/status", navigation_rows, navigation_write),
  Tool("starport", "StarPort", "Connection status.", "/api/starport/setup", starport_rows, starport_write),
)
BY_PAGE = {PREFIX + tool.id: tool for tool in TOOLS}


def is_tool_page(page_id: str) -> bool:
  return page_id in BY_PAGE


def with_tools(manifest: dict | None) -> dict | None:
  """The Galaxy manifest with a Tools section listing every tool page."""
  if manifest is None:
    return None
  pages = [{"id": PREFIX + tool.id, "title": tool.title, "levels": ["simple"]} for tool in TOOLS]
  sections = [s for s in manifest.get("sections", []) if s.get("id") != SECTION["id"]]
  return {**manifest, "sections": [*sections, {**SECTION, "pages": pages}]}


def page(page_id: str, status: dict, parked: bool) -> dict:
  tool = BY_PAGE[page_id]
  rows = tool.rows(status)
  return {"page": page_id, "view": page_id, "title": tool.title, "subtitle": tool.subtitle, "parked": parked, "rows": rows,
          "toolStatus": status}


def write(page_data: dict, row_index: int, value) -> tuple[str, dict]:
  tool = BY_PAGE[page_data["page"]]
  rows = page_data.get("rows") or []
  if not 0 <= row_index < len(rows) or not rows[row_index].get("key") or not rows[row_index].get("available"):
    raise ValueError("This setting is unavailable")
  return tool.write(page_data.get("toolStatus") or {}, rows[row_index]["key"], value)
