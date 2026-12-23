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


def button(key: str, label: str, text: str, *, question: str = "", available: bool = True, reason: str = "") -> dict:
  """A one-tap action; with a question it asks first."""
  row = {"key": key, "label": label, "button": text, "available": available, "reason": reason}
  return {**row, "confirm": True, "question": question} if question else {**row, "repairValue": "run"}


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
  prefs = status.get("preferences") or {}
  guidance = []
  if prefs.get("source") == "projection" and "guidanceLevel" in prefs:
    guidance.append(slider("guidanceLevel", "Music during navigation and messages", prefs["guidanceLevel"], 0, 100, 5, "%"))
  if not status.get("enabled"):
    return guidance + [switch("enabled", "Spotify and phone music", False, reason="Finish setup in Galaxy first." if not status.get("keyPresent") else "")]
  phone = str(prefs.get("phoneName") or "")
  rows = [switch("enabled", "Spotify and phone music", True),
          select("source", "Music source", MUSIC_SOURCES.get(prefs.get("source"), "Spotify Connect"), list(MUSIC_SOURCES.values()),
                 available=bool(prefs.get("phoneAddress")) or prefs.get("source") == "phone",
                 reason=f"Phone relay plays {phone}." if phone else "Choose a phone for phone relay in Galaxy first."),
          switch("pullOnroad", "Start in the car", prefs.get("pullOnroad"), reason="Moves playback to the car when a drive starts."),
          slider("initialVolume", "Start volume", prefs.get("initialVolume", 60), 0, 100, 5, "%")]
  rows.extend(guidance)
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
  if key in ("initialVolume", "alertVolume", "duckLevel", "guidanceLevel"):
    return "/api/spotify/preferences", {key: int(float(value))}
  raise ValueError("Unknown music setting")


# Phone Screen

def _phones(status):
  return {"None": None, **{str(p.get("name") or p["address"]): p for p in status.get("phones", [])}}


def phone_rows(status: dict) -> list[dict]:
  enabled = bool(status.get("enabled"))
  phones = _phones(status)
  preferred = next((name for name, p in phones.items() if p and p["address"] == status.get("preferredPhone")), "None")
  rows = [switch("enabled", "Phone Screen", enabled, reason="Connects CarPlay or Android Auto from your phone."),
          switch("showScreen", "Show phone picture", status.get("showScreen", True), available=enabled,
                 reason="Off keeps the phone connected. For its directions, turn on Use phone navigation."),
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
  if key in ("enabled", "showScreen", "onroadDisconnect"):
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


# Software updates

def updates_rows(status: dict) -> list[dict]:
  installed, ops = status.get("installed") or {}, status.get("operations") or {}
  parked = bool(ops.get("parked"))
  held = "Park the vehicle to update." if not parked else str(ops.get("reason") or "")
  request = ops.get("request") or {}
  progress = ops.get("progress") or {}
  state = (f"{request.get('action', '')} {request.get('state', '')}".strip().capitalize() or "Idle").replace("Check complete", "Checked")
  detail = progress.get("detail") or (request.get("error") if request.get("state") == "failed" else "") or str(ops.get("reason") or "")
  branches = [b for b in ops.get("availableBranches") or [] if isinstance(b, str)]
  target = str(ops.get("selectedTarget") or installed.get("branch") or "")
  rows = [readout("Installed", installed.get("displayVersion") or "Unknown",
                  " · ".join(str(part) for part in (installed.get("branch"), str(installed.get("commit") or "")[:8]) if part)),
          readout("Updater", state, detail),
          select("branch", "Update branch", target, branches if target in branches else [target, *branches], picker=True,
                 available=bool(ops.get("canSelect")), reason=held or "The branch updates come from."),
          button("check", "Check for updates", "Check", available=bool(ops.get("canCheck")), reason=held)]
  if ops.get("canInstall"):
    rows.append(button("install", "Install the downloaded update", "Install", available=parked,
                       question=f"Restart the comma to install the update for {target}?", reason=held))
  else:
    rows.append(button("update", "Update now", "Update", available=bool(ops.get("canFastUpdate")),
                       question=f"Install the latest {target} and restart the comma?", reason=held))
  rows.append(switch("automaticDownloads", "Automatic downloads", ops.get("automaticDownloads"),
                     available=bool(ops.get("canConfigure")), reason=held))
  rows.append(button("restart", "Restart the comma", "Restart", available=parked, question="Restart the comma now?",
                     reason="" if parked else held))
  return rows


def updates_write(status: dict, key: str, value) -> tuple[str, dict]:
  installed, ops = status.get("installed") or {}, status.get("operations") or {}
  target = ops.get("selectedTarget") or installed.get("branch")
  if key == "branch":
    return "/api/software/action", {"action": "select", "branch": value}
  if key == "check":
    return "/api/software/action", {"action": "check"}
  if key in ("install", "update"):
    return "/api/software/action", {"action": key, "branch": target}
  if key == "automaticDownloads":
    return "/api/software/action", {"action": "preferences", "automaticDownloads": _on(value),
                                    "expectedAutomaticDownloads": ops.get("automaticDownloads")}
  if key == "restart":
    return "/api/software/action", {"action": "restart", "confirmed": True}
  raise ValueError("Unknown update setting")


# Networks and hotspot

PREFER = {"wifi": "Wi-Fi", "cellular": "Cellular"}


def networks_rows(status: dict) -> list[dict]:
  editable = bool(status.get("editable"))
  saved = {str(n.get("name") or n["uuid"]): n for n in status.get("networks") or []}
  joined = next((name for name, n in saved.items() if n.get("connected")), "")
  rows = [select("prefer", "Prefer", PREFER.get(status.get("prefer"), "Wi-Fi"), list(PREFER.values()), available=editable),
          switch("cellular", "Cellular data", (status.get("cellular") or {}).get("enabled"), available=editable),
          switch("pauseHotspot", "Pause the hotspot on Wi-Fi", status.get("pauseHotspot"), available=editable)]
  if saved:
    names = list(saved) if joined else ["Not connected", *saved]
    rows.append(select("network", "Wi-Fi network", joined or "Not connected", names, picker=True, available=editable,
                       reason="Join a saved network. Add new ones in Galaxy."))
  cellular = status.get("cellular") or {}
  if cellular.get("operator"):
    rows.append(readout("Cellular", f"{cellular['operator']} · {'connected' if cellular.get('connected') else 'not connected'}"))
  return rows


def networks_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key == "prefer":
    return "/api/galaxy/networks", {"action": "prefer", "value": "cellular" if value == "Cellular" else "wifi"}
  if key in ("cellular", "pauseHotspot"):
    return "/api/galaxy/networks", {"action": key, "value": _on(value)}
  if key == "network":
    network = next((n for n in status.get("networks") or [] if str(n.get("name") or n["uuid"]) == value), None)
    if network is None:
      raise ValueError("Choose a saved network")
    return "/api/galaxy/networks", {"action": "connect", "uuid": network["uuid"]}
  raise ValueError("Unknown network setting")


def hotspot_rows(status: dict) -> list[dict]:
  config = status.get("config") or {}
  return [switch("enabled", "Galaxy hotspot", config.get("enabled"), available=bool(status.get("editable")),
                 reason="Park the vehicle to change the hotspot." if not status.get("editable") else ""),
          readout("Network", config.get("ssid") or "Unknown"),
          readout("State", str(status.get("reason") or status.get("state") or "Unknown").replace("_", " "))]


def hotspot_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key != "enabled":
    raise ValueError("Unknown hotspot setting")
  config = {**(status.get("config") or {}), "enabled": _on(value), "password": ""}  # an empty password keeps the saved one
  return "/api/galaxy/hotspot", {"revision": status.get("revision"), "config": config}


# Bluetooth and Uniden

def bluetooth_rows(status: dict) -> list[dict]:
  parked, powered = bool(status.get("parked")), bool(status.get("powered"))
  held = "" if parked else "Park the vehicle to change Bluetooth."
  rows = [switch("power", "Bluetooth", powered, available=parked, reason=held)]
  for device in status.get("devices") or []:
    if device.get("paired"):
      rows.append(switch("device:" + device["address"], str(device.get("name") or device["address"]), device.get("connected"),
                         available=parked and powered, reason=held))
  return rows


def bluetooth_write(status: dict, key: str, value) -> tuple[str, dict]:
  if key == "power":
    return "/api/bluetooth/action", {"operation": "power", "enabled": _on(value)}
  if key.startswith("device:"):
    return "/api/bluetooth/action", {"operation": "connect" if _on(value) else "disconnect", "address": key.removeprefix("device:")}
  raise ValueError("Unknown Bluetooth setting")


UNIDEN_SWITCHES = (("enabled", "Uniden detector"), ("auto_mute", "Auto mute"), ("quiet_ride", "Quiet ride"),
                   ("auto_learn", "Auto learn lockouts"), ("timed_mute", "Timed mute"))


def uniden_rows(status: dict) -> list[dict]:
  config = status.get("config") or {}
  rows = [switch(key, label, config.get(key)) for key, label in UNIDEN_SWITCHES if key in config]
  if "quiet_margin" in config:
    rows.append(slider("quiet_margin", "Quiet ride margin", config["quiet_margin"], 0, 20, 1, available=bool(config.get("quiet_ride"))))
  rows.append(readout("Detector", "Connected" if status.get("connected") else str(status.get("error") or "Not connected")))
  return rows


def uniden_write(status: dict, key: str, value) -> tuple[str, dict]:
  config = dict(status.get("config") or {})
  if key in dict(UNIDEN_SWITCHES):
    config[key] = _on(value)
  elif key == "quiet_margin":
    config[key] = int(float(value))
  else:
    raise ValueError("Unknown Uniden setting")
  config["frequency_rules"] = [{k: v for k, v in rule.items() if k != "uid"} for rule in config.get("frequency_rules") or []]
  return "/api/bluetooth/uniden", {"operation": "configure", "config": config}


# The car screen's layout

def layout_rows(status: dict) -> list[dict]:
  editable = bool(status.get("editable"))
  held = "" if editable else str(status.get("reason") or "Park the vehicle to change the layout.")
  labels = (status.get("metadata") or {}).get("widgets") or {}
  widgets = (status.get("document") or {}).get("widgets") or {}
  rows = [button("arrange", "Arrange widgets", "Arrange", available=editable,
                 reason=held or "With the car on and parked, drag widgets around the car screen, then save.") | {"localAction": "arrange"}]
  rows += [switch("widget:" + key, str(meta.get("label") or key), (widgets.get(key) or {}).get("enabled"), available=editable, reason=held)
           for key, meta in labels.items() if key in widgets]
  return rows


def layout_write(status: dict, key: str, value) -> tuple[str, dict]:
  document = status.get("document") or {}
  widget = key.removeprefix("widget:")
  if not key.startswith("widget:") or widget not in (document.get("widgets") or {}):
    raise ValueError("Unknown layout setting")
  widgets = {**document["widgets"], widget: {**document["widgets"][widget], "enabled": _on(value)}}
  return "/api/starport/layout", {"revision": status.get("revision"), "document": {**document, "widgets": widgets}}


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
  read: dict | None = None  # a POST body for a status that is read by POST


TOOLS = (
  Tool("models", "Models", "Driving model and JetLink.", "/api/models/manager", models_rows, models_write),
  Tool("music", "Music", "Spotify and phone music.", "/api/spotify/setup", music_rows, music_write),
  Tool("phone", "Phone Screen", "CarPlay and Android Auto from your phone.", "/api/phone-projection", phone_rows, phone_write),
  Tool("navigation", "Navigation", "Route options.", "/api/navigation/status", navigation_rows, navigation_write),
  Tool("layout", "Layout", "Car screen widgets.", "/api/starport/layout", layout_rows, layout_write),
  Tool("starport", "StarPort", "Connection status.", "/api/starport/setup", starport_rows, starport_write),
  Tool("updates", "Updates", "Software branch and updates.", "/api/software/status?history=0", updates_rows, updates_write),
  Tool("networks", "Networks", "Wi-Fi and cellular data.", "/api/galaxy/networks", networks_rows, networks_write),
  Tool("hotspot", "Hotspot", "The Galaxy Wi-Fi hotspot.", "/api/galaxy/hotspot", hotspot_rows, hotspot_write),
  Tool("bluetooth", "Bluetooth", "Bluetooth power and saved devices.", "/api/bluetooth/status", bluetooth_rows, bluetooth_write),
  Tool("uniden", "Uniden", "Radar detector preferences.", "/api/bluetooth/uniden", uniden_rows, uniden_write, read={"operation": "status"}),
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
