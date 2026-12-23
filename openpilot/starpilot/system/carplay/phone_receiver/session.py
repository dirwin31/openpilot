"""One phone connection, from the first byte to the final close."""

import logging
import socket
import threading
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from . import hid
from .capabilities import SOURCE_VERSION, ReceiverConfig, describe
from .errors import ProtocolError, Refused
from .interfaces import AudioContext, AudioFactory, AudioStreams, Host, Pairing, SessionKeys
from .media import CodecConfig, DataReader, ScreenReader
from .net import Link, Loop, PhonePort, SocketAddress, bound_socket, enable_keepalive, host_identity
from .records import RecordReader, RecordWriter, derive_key, media_key
from .timing import INTERVAL, TimingPeer
from .wire import (
  MAX_BODY, OCTET_TYPE, PAIRING_TYPE, PLIST_TYPE, MessageParser, Request, dump_plist, encode_reply, encode_request,
  integer, load_plist,
)

SERVER = f"AirTunes/{SOURCE_VERSION}"
SCREEN, DATA = 110, 130
AUDIO_TYPES = (100, 101, 102)
TUNNEL_CLIENT = uuid.UUID("E9459FD0-BCAD-4C45-820F-1E72447EF2F2")
PHONE_CALL_STATE = 2
CALL_ENTITIES = {0: False, 1: True, 2: True}
MAX_STREAMS = 16
MAX_QUEUED_COMMANDS = 256
MAX_QUEUED_BYTES = 4 * MAX_BODY
MAX_TUNNEL_SEND = MAX_BODY // 2
CLOSE_WAIT = 2.0

# Only these words from a request may reach the log.
LOGGED_METHODS = frozenset(("GET", "POST", "PUT", "OPTIONS", "SETUP", "RECORD", "TEARDOWN", "FLUSH", "GET_PARAMETER", "SET_PARAMETER"))
LOGGED_ACTIONS = frozenset(("info", "pair-setup", "pair-verify", "auth-setup"))
UNLOGGED_ACTIONS = frozenset(("feedback", "command"))  # too frequent to be useful
SESSION_METHODS = frozenset(("SETUP", "RECORD", "TEARDOWN"))  # these mean the same whatever the path says

log = logging.getLogger("phone_receiver")


@dataclass(frozen=True)
class _Reply:
  body: bytes = b""
  content_type: str | None = None
  status: int = 200
  keys: SessionKeys | None = None


class Session:
  """Runs on its own thread, which owns every socket, except close and the methods that send to the phone."""

  def __init__(self, sock: socket.socket, config: ReceiverConfig, pairing: Pairing, host: Host, audio_factory: AudioFactory | None,
               on_verified: Callable[["Session"], None], on_finished: Callable[["Session"], None]) -> None:
    self._config = config
    self._pairing = pairing
    self._host = host
    self._audio_factory = audio_factory
    self._on_verified = on_verified
    self._on_finished = on_finished

    self._keys: SessionKeys | None = None
    self._active = False
    self._audio: AudioStreams | None = None
    self._audio_types: set[int] = set()
    self._call_active = False
    self._streams: dict[int, PhonePort] = {}
    self._timing = TimingPeer()
    self._timing_port: int | None = None
    self._phone_timing_port = 0

    self._events: PhonePort | None = None  # connected
    self._next_events: PhonePort | None = None  # waiting for the phone
    self._event_sequence = 0
    self._send_lock = threading.Lock()
    self._outbox: deque[bytes] = deque()
    self._outbox_bytes = 0
    self._can_send = False
    self._touch = hid.TouchPanel(config.display.width, config.display.height)

    self._local = sock.getsockname()
    self._phone: SocketAddress = sock.getpeername()
    enable_keepalive(sock)
    self._parser = MessageParser()
    self._thread = threading.Thread(target=self._run, name="phone-session", daemon=True)
    self._loop = Loop(on_wake=self._send_queued)
    try:
      self._control = Link(self._loop, sock, self._control_data, self._control_lost)
    except OSError:
      self._loop.close()
      raise
    self._loop.call_later(config.handshake_timeout, self._check_verified)

  # Any thread

  @property
  def verified(self) -> bool:
    return self._keys is not None

  @property
  def phone_address(self) -> SocketAddress:
    """The phone's end of the control connection, as returned by the socket module. Keep it out of logs."""
    return self._phone

  @property
  def closing(self) -> bool:
    return self._loop.stopping

  def start(self) -> None:
    self._thread.start()

  def abandon(self) -> None:
    """Release a session that was never started."""
    self._loop.close()

  def close(self, wait: float = CLOSE_WAIT) -> bool:
    """End the session and report whether it has fully ended; the wait is bounded, and from a callback there is none."""
    self._loop.stop()
    if threading.current_thread() is not self._thread:
      self._thread.join(wait)
    return not self._thread.is_alive()

  # The senders return False when the event channel is not open or has too much waiting.

  def send_touch(self, first: hid.Point | None = None, second: hid.Point | None = None) -> bool:
    """Send where both fingers are now, in display pixels; None is a finger that is not touching."""
    with self._send_lock:  # reports must queue in the order the panel state changed
      return self._queue_locked(_hid_command(hid.TOUCH_ID, self._touch.report(first, second)))

  def press_media_key(self, key: hid.MediaKey) -> bool:
    return self._queue(*(_hid_command(hid.MEDIA_KEYS_ID, report) for report in hid.media_reports(key)))

  def request_key_frame(self) -> bool:
    return self._queue(dump_plist({"type": "forceKeyFrame"}))

  def send_tunnel(self, data: bytes) -> bool:
    if len(data) > MAX_TUNNEL_SEND:
      raise ValueError("tunnel message too large")
    return self._queue(_command("iAPSendMessage", data=bytes(data)))

  def _queue(self, *commands: bytes) -> bool:
    with self._send_lock:
      return self._queue_locked(*commands)

  def _queue_locked(self, *commands: bytes) -> bool:
    size = self._outbox_bytes + sum(map(len, commands))
    if not self._can_send or self.closing or len(self._outbox) + len(commands) > MAX_QUEUED_COMMANDS or size > MAX_QUEUED_BYTES:
      return False
    self._outbox.extend(commands)
    self._outbox_bytes = size
    self._loop.wake()
    return True

  # Session thread: life cycle

  def _run(self) -> None:
    try:
      self._loop.run()
    except Exception as error:
      log.error("session failed: %s", type(error).__name__)  # noqa: TRY400 - a traceback could hold secrets
    finally:
      self._reset_sending(False)
      self._loop.close()
      if self._audio:
        self._guard(self._audio.close)
      if self.verified:
        self._guard(self._host.session_closed, self)
      self._on_finished(self)

  def _guard(self, callback: Callable[..., None], *args: Any) -> None:
    try:
      callback(*args)
    except Exception as error:
      log.error("callback failed: %s", type(error).__name__)  # noqa: TRY400 - a traceback could hold secrets

  def _notify(self, callback: Callable[..., None], *args: Any) -> None:
    if not self.closing:
      self._guard(callback, self, *args)

  def _check_verified(self) -> None:
    if not self.verified:
      log.info("closing: not verified in time")
      self._loop.stop()

  # Session thread: control channel

  def _control_lost(self) -> None:
    log.info("control connection ended")
    self._loop.stop()

  def _control_data(self, data: bytes) -> None:
    try:
      self._parser.feed(data)
      while not self.closing and not self._control.congested and (message := self._parser.next()):
        if isinstance(message, Request):
          self._serve(message)
    except ProtocolError:
      log.warning("closing: malformed control data")
      self._control.send(encode_reply("RTSP/1.0", 400, {"Server": SERVER}))
      self._loop.stop()

  def _serve(self, request: Request) -> None:
    if request.method in SESSION_METHODS or request.action not in UNLOGGED_ACTIONS:
      log.info("request %s %s, %d bytes", request.method if request.method in LOGGED_METHODS else "other",
               request.action if request.action in LOGGED_ACTIONS else "other", len(request.body))
    try:
      reply = self._answer(request)
    except Refused as refusal:
      log.info("request refused: %d", refusal.status)
      reply = _Reply(status=refusal.status)
    except Exception as error:
      log.error("request failed: %s", type(error).__name__)  # noqa: TRY400 - a traceback could hold secrets
      reply = _Reply(status=500)
    headers = _reply_headers(request)
    if reply.content_type:
      headers["Content-Type"] = reply.content_type
    self._control.send(encode_reply(request.version, reply.status, headers, reply.body))
    if reply.keys:
      self._begin_encryption(reply.keys)

  def _begin_encryption(self, keys: SessionKeys) -> None:
    reader = RecordReader(keys.from_phone)
    self._control.encrypt(reader, RecordWriter(keys.to_phone))
    early = self._parser.take_rest()
    self._keys = keys
    log.info("control channel encrypted")
    self._on_verified(self)
    self._parser.feed(reader.feed(early))

  def _answer(self, request: Request) -> _Reply:
    match request.method, request.action:
      case "SETUP", _:
        keys = self._verified_keys()
        return _plist_reply(self._setup(keys, load_plist(request.body)))
      case "RECORD", _:
        self._verified_keys()
        self._record()
      case "TEARDOWN", _:
        self._verified_keys()
        self._teardown(request.body)
      case _, "info":
        return _plist_reply(describe(self._config, with_audio=self._audio_factory is not None))
      case _, "pair-setup":
        return _Reply(self._pairing.pair_setup(request.body), PAIRING_TYPE)
      case _, "pair-verify":
        return self._verify(request.body)
      case _, "auth-setup":
        return _Reply(self._pairing.auth_setup(request.body), OCTET_TYPE)
      case _, "command":
        self._verified_keys()
        self._command(request.body)
    return _Reply()

  def _verified_keys(self) -> SessionKeys:
    if self._keys is None:
      raise Refused(403)
    return self._keys

  def _verify(self, body: bytes) -> _Reply:
    if self.verified:
      raise Refused(455)
    result = self._pairing.pair_verify(body)
    return _Reply(result.body, PAIRING_TYPE, keys=result.keys)

  def _record(self) -> None:
    if self._timing_port is None:
      raise Refused(455)
    if not self._active:
      self._active = True
      self._notify(self._host.session_active)

  def _command(self, body: bytes) -> None:
    try:
      message = load_plist(body)
    except Refused:
      return
    kind, params = message.get("type"), message.get("params", {})
    if not isinstance(kind, str) or not isinstance(params, dict):
      return
    if kind == "modesChanged":
      self._modes_changed(params)
    self._notify(self._host.command, kind, params)

  def _modes_changed(self, params: dict[str, Any]) -> None:
    states = params.get("appStates")
    for state in states if isinstance(states, list) else ():
      if not isinstance(state, dict) or state.get("appStateID") != PHONE_CALL_STATE:
        continue
      entity = state.get("entity")
      if type(entity) is int and entity in CALL_ENTITIES:
        self._call_active = CALL_ENTITIES[entity]  # for an audio service that is created later
        if self._audio and not self.closing:
          self._guard(self._audio.set_call_active, self._call_active)
        return

  # Session thread: setup and teardown

  def _setup(self, keys: SessionKeys, message: dict[str, Any]) -> dict[str, Any]:
    if "streams" in message:
      return self._setup_streams(keys, message["streams"])
    try:
      self._phone_timing_port = integer(message, "timingPort", 1, 0xFFFF)
    except Refused:
      self._phone_timing_port = 0
    self._open_session(keys)
    return {
      "eventPort": self._waiting_event_port(keys).number,
      "timingPort": self._timing_port,
      "enabledFeatures": ["iAPChannel", "viewAreas"],
    }

  def _open_session(self, keys: SessionKeys) -> None:
    if self._timing_port is None:
      sock = bound_socket(self._local, socket.SOCK_DGRAM)
      self._loop.watch(sock, lambda _readable, _writable: self._timing_data(sock))
      self._timing_port = sock.getsockname()[1]
      self._loop.call_later(0, lambda: self._ask_time(sock))
      self._loop.call_later(INTERVAL, lambda: self._ask_time(sock), repeat=True)
    if self._audio is None and self._audio_factory:
      context = AudioContext(self._local, self._phone, keys.shared_secret, lambda: self._timing.offset)
      self._audio = self._audio_factory(self, context)
      if self._call_active:
        self._guard(self._audio.set_call_active, True)

  def _waiting_event_port(self, keys: SessionKeys) -> PhonePort:
    """The port that will take the phone's next event connection."""
    if self._next_events:
      self._next_events.settle()  # the phone may have used it just before asking again
    if self._next_events is None:
      parser = MessageParser()
      port = PhonePort(
        self._loop, self._local, self._phone,
        lambda data: self._event_data(port, parser, data), lambda: self._events_lost(port), lambda: self._events_open(port),
        RecordReader(derive_key(keys.shared_secret, "Events-Salt", "Events-Read-Encryption-Key")),
        RecordWriter(derive_key(keys.shared_secret, "Events-Salt", "Events-Write-Encryption-Key")),
      )
      self._next_events = port
    return self._next_events

  def _setup_streams(self, keys: SessionKeys, entries: object) -> dict[str, Any]:
    if self._timing_port is None:
      raise Refused(455)
    if not isinstance(entries, list) or len(entries) > MAX_STREAMS or not all(isinstance(entry, dict) for entry in entries):
      raise Refused(400)
    log.info("streams asked for: %s", _type_names([entry.get("type") for entry in entries]))
    replies: list[dict[str, Any]] = []
    answered: list[int] = []
    opened: dict[int, PhonePort] = {}
    started: list[int] = []
    try:
      for entry in entries:
        kind = integer(entry, "type", 0, 0xFFFF)
        if kind in AUDIO_TYPES:
          reply = self._audio.setup(entry) if self._audio else None
          if reply is not None:
            started.append(kind)
            answered.append(kind)
            replies.append(reply)
        elif kind == SCREEN or (kind == DATA and _is_tunnel(entry)):
          if kind in opened:
            raise Refused(400)
          opened[kind], reply = self._open_stream(kind, entry, keys)
          answered.append(kind)
          replies.append(reply)
      dump_plist({"streams": replies})  # fail now, while the audio service's part can still be undone
    except Exception:
      for port in opened.values():
        port.close()
      for kind in started:
        self._audio_types.discard(kind)
        self._stop_audio(kind)
      log.info("streams answered: none, setup failed")
      raise
    for kind, port in opened.items():
      self._stop_stream(kind)
      self._streams[kind] = port
    self._audio_types.update(started)
    log.info("streams answered: %s", _type_names(answered))
    return {"streams": replies}

  def _open_stream(self, kind: int, entry: dict[str, Any], keys: SessionKeys) -> tuple[PhonePort, dict[str, Any]]:
    stream_id = integer(entry, "streamConnectionID" if kind == SCREEN else "seed", -2**63, 2**64 - 1, missing=0)
    key = media_key(keys.shared_secret, stream_id)

    def lost() -> None:
      log.info("stream %d ended", kind)
      if self._streams.get(kind) is port:
        del self._streams[kind]

    if kind == SCREEN:
      screen = ScreenReader(key)
      unseen = {"codec config", "frame"}
      port = PhonePort(self._loop, self._local, self._phone, lambda data: self._screen_data(screen, unseen, data), lost)
      return port, {"type": SCREEN, "dataPort": port.number}

    reply = {"type": DATA, "streamID": 1}
    if "streamConnectionID" in entry:  # checked before the port exists, so a refusal has nothing to undo
      reply["streamConnectionID"] = integer(entry, "streamConnectionID", -2**63, 2**64 - 1)
    messages = DataReader()
    port = PhonePort(self._loop, self._local, self._phone, lambda data: self._tunnel_data(messages, data), lost,
                     on_open=lambda: self._notify(self._host.tunnel_opened), reader=RecordReader(key))
    return port, {**reply, "dataPort": port.number}

  def _teardown(self, body: bytes) -> None:
    try:
      entries = load_plist(body).get("streams")
    except Refused:
      entries = None
    kinds = [entry["type"] for entry in entries if isinstance(entry, dict) and isinstance(entry.get("type"), int)] \
      if isinstance(entries, list) else []
    log.info("teardown of streams: %s", _type_names(kinds) if kinds else "all")
    if not kinds:  # nothing usable listed: the screen and audio end, but the data tunnel outlives them
      kinds = [SCREEN, *self._audio_types]
      self._active = False
    for kind in kinds:
      self._stop_stream(kind)
      if kind in self._audio_types:
        self._audio_types.discard(kind)
        self._stop_audio(kind)

  def _stop_stream(self, kind: int) -> None:
    if port := self._streams.pop(kind, None):
      port.close()

  def _stop_audio(self, kind: int) -> None:
    if self._audio:
      self._guard(self._audio.stop, kind)

  # Session thread: data from the phone

  def _screen_data(self, screen: ScreenReader, unseen: set[str], data: bytes) -> None:
    for item in screen.feed(data):
      name, callback = ("codec config", self._host.codec_config) if isinstance(item, CodecConfig) else ("frame", self._host.video_frame)
      if name in unseen:
        unseen.remove(name)
        log.info("screen stream: first %s", name)
      self._notify(callback, item)

  def _tunnel_data(self, messages: DataReader, data: bytes) -> None:
    for payload in messages.feed(data):
      self._notify(self._host.tunnel_data, payload)

  def _timing_data(self, sock: socket.socket) -> None:
    try:
      packet, address = sock.recvfrom(64)
      if host_identity(address) == host_identity(self._phone) and (reply := self._timing.receive(packet)):
        sock.sendto(reply, address)
    except OSError:
      pass  # a lost datagram; the exchange repeats

  def _ask_time(self, sock: socket.socket) -> None:
    if not self._phone_timing_port:
      return
    try:
      sock.sendto(self._timing.request(), (self._phone[0], self._phone_timing_port, *self._phone[2:]))
    except OSError:
      pass

  # Session thread: event channel

  def _reset_sending(self, possible: bool) -> None:
    """Commands meant for an earlier channel are dropped, since old touches must not replay on a new one."""
    with self._send_lock:
      self._can_send = possible
      self._outbox.clear()
      self._outbox_bytes = 0

  def _events_open(self, port: PhonePort) -> None:
    if self._events:
      self._events.close()
    self._events, self._next_events = port, None
    self._event_sequence = 0
    self._reset_sending(True)
    log.info("event channel open")
    self._notify(self._host.events_ready)

  def _events_lost(self, port: PhonePort) -> None:
    log.info("event channel ended")
    if self._events is port:
      self._events = None
      self._reset_sending(False)

  def _event_data(self, port: PhonePort, parser: MessageParser, data: bytes) -> None:
    link = port.link
    parser.feed(data)
    while link and not self.closing and not link.congested and (message := parser.next()):
      if isinstance(message, Request):
        link.send(encode_reply(message.version, 200, _reply_headers(message)))
    self._send_queued()

  def _send_queued(self) -> None:
    link = self._events.link if self._events else None
    while link and not self.closing and not link.congested:
      with self._send_lock:
        if not self._outbox:
          return
        body = self._outbox.popleft()
        self._outbox_bytes -= len(body)
      self._event_sequence += 1
      link.send(encode_request("POST", "/command", {"CSeq": str(self._event_sequence), "Content-Type": PLIST_TYPE}, body))


def _type_names(kinds: Sequence[object]) -> str:
  """Stream types for the log, kept short and purely numeric whatever the phone sent."""
  names = [str(kind) if type(kind) is int and 0 <= kind <= 0xFFFF else "other" for kind in kinds[:MAX_STREAMS]]
  return " ".join(names) or "none"


def _reply_headers(request: Request) -> dict[str, str]:
  headers = {"Server": SERVER}
  if "cseq" in request.headers:
    headers["CSeq"] = request.headers["cseq"]
  return headers


def _plist_reply(value: dict[str, Any]) -> _Reply:
  return _Reply(dump_plist(value), PLIST_TYPE)


def _command(kind: str, **params: Any) -> bytes:
  return dump_plist({"type": kind, "params": params})


def _hid_command(device: str, report: bytes) -> bytes:
  return dump_plist({"type": "hidSendReport", "uuid": device, "hidReport": report})


def _is_tunnel(entry: dict[str, Any]) -> bool:
  try:
    return uuid.UUID(entry.get("clientTypeUUID")) == TUNNEL_CLIENT
  except (AttributeError, TypeError, ValueError):
    return False
