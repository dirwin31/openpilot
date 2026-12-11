"""Galaxy settings for the phone screen: CarPlay or Android Auto beside the comma's own view."""
from __future__ import annotations

from dataclasses import replace

from openpilot.starpilot.system.phone_projection import settings as projection_settings
from openpilot.starpilot.system.phone_projection.ipc import StatusReader

STATES = {"active", "connecting", "waiting"}
# Where each phone type is in its setup, so Galaxy can tick off the steps already done
RUNNER_STATES = {"starting", "unavailable", "waiting_hotspot", "waiting_phone", "waiting_projection", "waiting_car", "connecting",
                 "active", "retrying"}
PHONE_KINDS = {"iphone", "android"}


def _runner(value) -> dict:
  value = value if isinstance(value, dict) else {}
  state = value.get("state") if value.get("state") in RUNNER_STATES else ""
  return {"state": state, "message": str(value.get("message") or "")[:200] if state else ""}


def _phones(value, car_only) -> list[dict]:
  phones = []
  for phone in value if isinstance(value, list) else []:
    address = projection_settings.parse_address(phone.get("address")) if isinstance(phone, dict) else ""
    if address and phone.get("kind") in PHONE_KINDS and len(phones) < projection_settings.MAX_CAR_ONLY:
      phones.append({"address": address, "name": str(phone.get("name") or address)[:64], "kind": phone["kind"],
                     "carOnly": address in car_only})
  return phones


def _paired_phones(paired) -> list[dict]:
  """Paired Bluetooth phones, for when the phone screen service is not running to list them."""
  try:
    devices = paired() if paired is not None else []
  except (OSError, RuntimeError):
    return []
  return [{"address": d.get("address"), "name": d.get("name"), "kind": "iphone" if d.get("iphone") is True else "android"}
          for d in devices if isinstance(d, dict) and d.get("paired") is True and d.get("phone") is True]


def snapshot(reader: StatusReader | None = None, root=projection_settings.ROOT, *, offroad=False, paired=None) -> dict:
  """paired() returns the comma's Bluetooth devices; it fills the phone list until the service reports its own."""
  settings = projection_settings.load(root)
  paused = projection_settings.session_paused(root)
  status = (reader or StatusReader()).read() if settings.enabled and not paused else {}
  if settings.enabled and not status.get("phones"):
    status = {**status, "phones": _paired_phones(paired)}
  state = status.get("state") if status.get("state") in STATES else ("starting" if settings.enabled else "off")
  if settings.enabled and not settings.projection_allowed(started=not offroad) and state != "active":
    state = "idle"
  if settings.enabled and paused:
    state = "paused"
  return {"sessionPaused": paused, "preferredPhone": getattr(settings, settings.preferred_kind, ""),
          "enabled": settings.enabled, "side": settings.side, "audio": settings.audio,
          "onroadDisconnect": settings.onroad_disconnect, "sides": list(projection_settings.SIDES), "audioRoutes": list(projection_settings.AUDIO_ROUTES),
          "state": state, "kind": str(status.get("kind") or ""), "phone": str(status.get("phone") or "")[:64],
          "message": "" if state == "idle" else str(status.get("message") or "")[:200], "carplay": _runner(status.get("carplay")),
          "android": _runner(status.get("android")), "phones": _phones(status.get("phones"), settings.car_only),
          "carOn": status.get("carOn") if isinstance(status.get("carOn"), bool) else None}


def _sync_music_source(audio: str, music_layout=None) -> None:
  """Phone audio on the music output makes the phone screen the music source, and keeping it on the phone ends that,
  so the Music Source page stays true. Left on another source, the Bluetooth relay holds the phone's A2DP link and the
  iPhone sends its music there instead of over CarPlay."""
  from openpilot.starpilot.soloist import preferences
  try:
    current = preferences.load(music_layout)
    if audio == 'music' and current.source != 'projection':
      preferences.save(replace(current, source='projection'), music_layout)
    elif audio == 'phone' and current.source == 'projection':
      preferences.save(replace(current, source='spotify'), music_layout)
  except (OSError, ValueError):
    pass


def save(payload, root=projection_settings.ROOT, *, offroad=False, on_side=None, paired=None, music_layout=None) -> dict:
  """Apply one settings change; on_side(side) moves the saved split layouts when the phone changes sides."""
  if not isinstance(payload, dict):
    raise ValueError("Expected phone screen settings.")
  if "sessionPaused" in payload:
    if set(payload) != {"sessionPaused"} or type(payload["sessionPaused"]) is not bool or not projection_settings.enabled(root):
      raise ValueError("Enable Phone Screen before changing its session.")
    projection_settings.set_session_paused(payload["sessionPaused"], root)
    return snapshot(root=root, offroad=offroad, paired=paired)
  changes: dict[str, object] = {}
  if "preferredPhone" in payload:
    choice = payload["preferredPhone"]
    if choice is None:
      changes.update(preferred_kind="", iphone="", android="")
    elif isinstance(choice, dict) and choice.get("kind") in ("iphone", "android") and (address := projection_settings.parse_address(choice.get("address"))):
      changes.update(preferred_kind=choice["kind"], iphone="", android="")
      changes[choice["kind"]] = address
    else:
      raise ValueError("Choose a paired phone.")
  if "enabled" in payload:
    if not isinstance(payload["enabled"], bool):
      raise ValueError("Phone screen on/off must be true or false.")
    changes["enabled"] = payload["enabled"]
  if "onroadDisconnect" in payload:
    if type(payload["onroadDisconnect"]) is not bool:
      raise ValueError("Onroad disconnect must be true or false.")
    changes["onroad_disconnect"] = payload["onroadDisconnect"]
  if "side" in payload:
    if payload["side"] not in projection_settings.SIDES:
      raise ValueError("Choose the left or right side.")
    changes["side"] = payload["side"]
  if "audio" in payload:
    if payload["audio"] not in projection_settings.AUDIO_ROUTES:
      raise ValueError("Choose where phone audio plays.")
    changes["audio"] = payload["audio"]
  if "carOnly" in payload:
    value = payload["carOnly"]
    address = projection_settings.parse_address(value.get("address")) if isinstance(value, dict) else ""
    if not address or not isinstance(value.get("on"), bool):
      raise ValueError("Choose a paired phone and on or off.")
    car_only = set(projection_settings.load(root).car_only)
    car_only = car_only | {address} if value["on"] else car_only - {address}
    if len(car_only) > projection_settings.MAX_CAR_ONLY:
      raise ValueError("Too many car-only phones.")
    changes["car_only"] = tuple(sorted(car_only))
  if not changes:
    raise ValueError("Nothing to change.")
  moved_side = "side" in changes and changes["side"] != projection_settings.load(root).side
  projection_settings.update(root, **changes)
  if "audio" in changes:
    _sync_music_source(changes["audio"], music_layout)
  if moved_side and on_side is not None:
    on_side(changes["side"])
  if "enabled" in changes:
    projection_settings.set_session_paused(False, root)
  return snapshot(root=root, offroad=offroad, paired=paired)
