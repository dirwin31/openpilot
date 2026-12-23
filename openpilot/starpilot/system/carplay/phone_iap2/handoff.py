"""The control conversation: reacts to each phone message with zero or more replies."""
import logging
from collections import Counter
from collections.abc import Callable

from . import message as m
from .config import HandoffConfig
from .identity import ROUTE_COMPONENT, Capabilities, identification
from .message import MalformedMessage, Message
from .message import MessageId as Id
from .outcome import End, Progress

log = logging.getLogger("phone_iap2")

CHALLENGE_SIZE = 32
MAX_REPLIES = 16
MAX_SIGNATURES = 4  # a phone needs one; do not act as a signing service

_READY = Progress.IDENTIFIED | Progress.AUTHENTICATED


def tell_host(name: str, callback: Callable[..., None] | None, *args: object) -> None:
  """The handoff outranks the host's own bookkeeping, so its failures are only noted."""
  if callback is None:
    return
  try:
    callback(*args)
  except Exception as error:
    log.warning("%s raised %s", name, type(error).__name__)  # the text could quote a message


class Handoff:
  """Accepts requests in any order; those that reveal the passphrase wait for identification and authentication."""

  def __init__(self, config: HandoffConfig, on_message: Callable[[Message], None] | None) -> None:
    self.progress = Progress.NONE
    self.end: End | None = None
    self._config = config
    self._on_message = on_message
    self._capabilities = Capabilities()
    self._replies: Counter[int] = Counter()
    self._identification_sent = False
    self._retried = False
    self._signed = False
    self._begun = False
    self._waiting: set[int] = set()
    self._handlers: dict[int, Callable[[Message], list[Message]]] = {
      Id.REQUEST_IDENTIFICATION: self._identify,
      Id.IDENTIFICATION_ACCEPTED: self._accepted,
      Id.IDENTIFICATION_REJECTED: self._rejected,
      Id.REQUEST_CERTIFICATE: self._certificate,
      Id.CHALLENGE: self._sign,
      Id.AUTH_SUCCEEDED: self._authenticated,
      Id.AUTH_FAILED: self._auth_failed,
      Id.REQUEST_WIFI: lambda _: self._when_ready(Id.WIFI),
      Id.TRANSPORT_IDENTIFIER: lambda _: self._when_ready(Id.WIFI),
      Id.START_SESSION_AVAILABLE: lambda _: self._when_ready(Id.START_SESSION),
    }

  def handle(self, message: Message) -> list[Message]:
    handler = self._handlers.get(message.id)
    if handler is None:
      tell_host("on_message", self._on_message, message)
      return []
    try:
      return handler(message)
    except MalformedMessage:
      return self._stop(End.PROTOCOL_ERROR)

  def _stop(self, end: End) -> list[Message]:
    self.end = end
    return []

  def _permitted(self, *messages: Message) -> list[Message]:
    return [message for message in messages if message.id in self._capabilities.sends]

  def _within_cap(self, reply: int, limit: int = MAX_REPLIES) -> bool:
    self._replies[reply] += 1
    return self._replies[reply] <= limit

  # Identification

  def _identify(self, _: Message) -> list[Message]:
    if not self._within_cap(Id.IDENTIFICATION):
      return []
    self._identification_sent = True
    return [identification(self._config, self._capabilities)]

  def _accepted(self, _: Message) -> list[Message]:
    if not self._identification_sent:
      return []
    self.progress |= Progress.IDENTIFIED
    return self._begin()

  def _rejected(self, message: Message) -> list[Message]:
    if not self._identification_sent:
      return []
    reasons = message.parameters()
    if self._retried or Progress.IDENTIFIED in self.progress or set(reasons) - {6, 7}:
      return self._stop(End.REJECTED)
    sends, receives = (frozenset(reasons.u16_list(i)) if i in reasons else frozenset() for i in (6, 7))
    reduced = self._capabilities.without(sends, receives)
    if reduced is None:
      return self._stop(End.REJECTED)
    self._retried = True
    self._capabilities = reduced
    return [identification(self._config, reduced)]

  # Authentication

  def _certificate(self, _: Message) -> list[Message]:
    if not self._within_cap(Id.CERTIFICATE):
      return []
    return self._from_signer(Id.CERTIFICATE, self._config.signer.certificate)

  def _sign(self, message: Message) -> list[Message]:
    challenge = message.parameters().raw(0, CHALLENGE_SIZE)
    if not self._within_cap(Id.SIGNATURE, MAX_SIGNATURES):
      return []
    replies = self._from_signer(Id.SIGNATURE, lambda: self._config.signer.sign(challenge))
    self._signed = bool(replies)
    return replies

  def _from_signer(self, reply: int, produce: Callable[[], bytes]) -> list[Message]:
    try:
      value = bytes(produce())
      if not value:
        raise ValueError("empty")
      answer = Message.of(reply, m.raw(0, value))
      answer.encode()  # an oversized value is the signer's fault, so find out here
      return [answer]
    except Exception as error:
      log.warning("signer raised %s", type(error).__name__)
      return self._stop(End.SIGNER_FAILED)

  def _authenticated(self, _: Message) -> list[Message]:
    if not self._signed:
      return []
    self.progress |= Progress.AUTHENTICATED
    return self._begin()

  def _auth_failed(self, _: Message) -> list[Message]:
    return self._stop(End.AUTH_FAILED)

  # After both

  def _begin(self) -> list[Message]:
    if self._begun or _READY not in self.progress:
      return []
    self._begun = True
    replies = self._permitted(*self._subscriptions())
    for reply in sorted(self._waiting, reverse=True):  # Wi-Fi details before the session start
      replies += self._answer(reply)
    self._waiting.clear()
    return replies

  def _when_ready(self, reply: int) -> list[Message]:
    if _READY in self.progress:
      return self._answer(reply)
    self._waiting.add(reply)
    return []

  def _answer(self, reply: int) -> list[Message]:
    if reply not in self._capabilities.sends or not self._within_cap(reply):
      return []
    if reply == Id.WIFI:
      self.progress |= Progress.WIFI_ANSWERED
      return [self._wifi()]
    self.progress |= Progress.START_ANSWERED
    return [self._start_session()]

  def _subscriptions(self) -> list[Message]:
    track = _flags(1, 4, 6, 12, 26)  # title, duration, album, artist, opaque
    playback = _flags(0, 1, 7)  # status, elapsed, opaque
    # Source name, source support, lanes.
    route = _flags(1, 2, 3) if Id.LANES in self._capabilities.receives else _flags(1, 2)
    return [
      Message.of(Id.START_NOW_PLAYING, m.group(0, *track), m.group(1, *playback)),
      Message.of(Id.START_ROUTE_GUIDANCE, m.u16(0, ROUTE_COMPONENT), *route),
      # These three sets of fields are opaque.
      Message.of(Id.START_POWER, *_flags(4, 5, 6)),
      Message.of(Id.START_COMMUNICATIONS, *_flags(0, 4, 5)),
      Message.of(Id.START_CALL_STATE, *_flags(0, 1, 2, 3, 4, 11)),
    ]

  def _wifi(self) -> Message:
    wifi = self._config.wifi
    address = [] if wifi.access_point is None else [m.raw(0, wifi.access_point)]
    return Message.of(Id.WIFI, *address, m.text(1, wifi.name), m.text(2, wifi.passphrase), m.u8(3, wifi.security), m.u8(4, wifi.channel))

  def _start_session(self) -> Message:
    wifi, receiver = self._config.wifi, self._config.receiver
    return Message.of(
      Id.START_SESSION,
      m.group(
        1, m.text(0, wifi.name), m.text(1, wifi.passphrase), m.u8(2, wifi.channel),
        m.text(3, receiver.address), m.u8(4, wifi.security),
      ),
      m.u32(2, receiver.port),
      m.text(3, receiver.identifier),
      m.text(4, receiver.public_key.hex()),
      m.text(5, receiver.source_version),
    )


def _flags(*idents: int) -> list[bytes]:
  return [m.flag(ident) for ident in idents]
