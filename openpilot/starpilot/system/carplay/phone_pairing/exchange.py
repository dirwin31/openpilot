"""Shared request/reply handling for the two pairing conversations."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Generator
from dataclasses import dataclass
from threading import Lock

from . import tlv8
from .errors import ProtocolError, StoreError
from .tlv8 import Fields, Items, Tag

AUTHENTICATION_FAILED = 2

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reply[T]:
  """Bytes to send back. `outcome` is set only on the reply that completes the exchange."""

  body: bytes
  outcome: T | None = None
  failed: bool = False


type Conversation[T] = Generator[tuple[Items, T | None], Fields, None]


class Exchange[T](ABC):
  """Runs one conversation at a time, from any thread; its secrets are locals of a generator, so dropping it forgets them."""

  _name: str

  def __init__(self) -> None:
    self._lock = Lock()
    self._conversation: Conversation[T] | None = None
    self._next_state = 1
    self._closed = False

  @abstractmethod
  def _converse(self, request: Fields) -> Conversation[T]:
    """Yield (reply items, outcome) for each request, with an outcome only on the last."""

  def handle(self, body: bytes) -> Reply[T]:
    """Answer one message. Failures become an error reply rather than an exception."""
    with self._lock:
      # Taken out for the duration, so that any exception leaves the exchange reset.
      conversation, self._conversation = self._conversation, None
      expected, self._next_state = self._next_state, 1
      state = expected
      try:
        request = Fields(body)
        state = self._request_state(request)
        if self._closed:
          raise ProtocolError("exchange is closed")
        if state == 1:
          conversation = self._converse(request)
          items, outcome = next(conversation)
        elif conversation is None or state != expected:
          raise ProtocolError("message out of order")
        else:
          items, outcome = conversation.send(request)
      except (ProtocolError, StoreError) as error:
        logger.warning("%s M%d refused: %s", self._name, state, error)
        return Reply(self._encode(state, [(Tag.ERROR, bytes([AUTHENTICATION_FAILED]))]), failed=True)

      if outcome is None:
        self._conversation, self._next_state = conversation, state + 2
      return Reply(self._encode(state, items), outcome)

  def close(self) -> None:
    """Forget any exchange in progress and refuse further messages. Waits for a running handle()."""
    with self._lock:
      self._closed = True
      self._conversation = None

  @staticmethod
  def _request_state(request: Fields) -> int:
    state = request.get(Tag.STATE, size=1)[0]
    if state not in (1, 3, 5):
      raise ProtocolError("not a request state")
    return state

  @staticmethod
  def _encode(request_state: int, items: Items) -> bytes:
    return tlv8.encode([(Tag.STATE, bytes([request_state + 1])), *items])
