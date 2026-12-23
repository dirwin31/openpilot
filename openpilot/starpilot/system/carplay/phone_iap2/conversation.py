"""Joins link, message reader and handoff. Still no threads or I/O."""
from collections.abc import Callable

from .config import HandoffConfig
from .handoff import Handoff, tell_host
from .link import Link, LinkProfile, LinkState
from .message import MalformedMessage, Message, MessageId, MessageReader
from .outcome import End, Progress


type OnMessage = Callable[[Message], None]
type OnTraffic = Callable[[str, int, int], None]


class Conversation:
  def __init__(self, config: HandoffConfig, profile: LinkProfile, on_message: OnMessage | None = None,
               on_traffic: OnTraffic | None = None) -> None:
    self.link = Link(profile)
    self._tunnel = profile.tunnel
    self._handoff = Handoff(config, on_message)
    self._on_traffic = on_traffic
    self._reader = MessageReader()
    self._drained = True
    self._malformed = False
    self._linked = False
    self._start_mark: int | None = None
    self._delivered = False

  @property
  def end(self) -> End | None:
    if self._malformed:
      return End.PROTOCOL_ERROR
    # A link that stopped may have brought a more telling message first, such as a refusal.
    return self._handoff.end or (self.link.end if self._drained else None)

  @property
  def progress(self) -> Progress:
    linked = Progress.LINKED if self._linked else Progress.NONE
    delivered = Progress.START_DELIVERED if self._delivered else Progress.NONE
    return self._handoff.progress | linked | delivered

  def receive(self, data: bytes, now: float) -> None:
    stream = self.link.receive(data, now)
    self._linked |= self.link.state is LinkState.OPEN or bool(stream)
    if stream:
      self._reader.feed(stream)
      # Handling a message may call slow host code on this thread, and timers stop meanwhile.
      self.link.acknowledge()
      self._drained = False
    if not self._tunnel:
      self._note_delivery()

  def dispatch(self) -> bool:
    """Handles one received message, so acknowledgments can go out before slow host code; False when none is waiting."""
    try:
      message = None if self._drained or self._malformed else self._reader.next()
    except MalformedMessage:
      self._malformed = True
      return False
    if message is None:
      self._drained = True
      return False
    tell_host("on_traffic", self._on_traffic, "rx", message.id, len(message.body))
    self._send(self._handoff.handle(message))
    return True

  def poll(self, now: float) -> list[bytes]:
    return self.link.poll(now)

  def written(self) -> None:
    """The transport took every frame poll() returned; in a tunnel that is delivery."""
    self._note_delivery()

  def _send(self, messages: list[Message]) -> None:
    for message in messages:
      mark = self.link.send(message.encode())
      if self._start_mark is None and message.id == MessageId.START_SESSION:
        self._start_mark = mark
      if self.link.state is LinkState.OPEN:  # otherwise the link discarded it
        tell_host("on_traffic", self._on_traffic, "tx", int(message.id), len(message.body))

  def _note_delivery(self) -> None:
    if self._start_mark is not None and self.link.delivered >= self._start_mark:
      self._delivered = True
