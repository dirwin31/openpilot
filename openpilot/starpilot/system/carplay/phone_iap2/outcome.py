"""How far a handoff got and why it stopped."""
from dataclasses import dataclass
from enum import Enum, Flag, auto


class End(Enum):
  CLOSED = "closed by the host"
  FINISHED = "handoff delivered and linger time over"
  TIMEOUT = "handoff not delivered in time"
  PEER_CLOSED = "end of stream"
  PEER_RESET = "link reset by the phone"
  NO_ANSWER = "retries exhausted"
  NEGOTIATION = "unusable link terms"
  PROTOCOL_ERROR = "malformed or out of order traffic"
  LIMIT = "size limit exceeded"
  REJECTED = "identification rejected"
  AUTH_FAILED = "authentication failed"
  SIGNER_FAILED = "signer failed"
  TRANSPORT_ERROR = "transport failed"


class Progress(Flag):
  """A set, not a scale: the phone may authenticate and identify in either order."""
  NONE = 0
  LINKED = auto()
  IDENTIFIED = auto()
  AUTHENTICATED = auto()
  WIFI_ANSWERED = auto()
  START_ANSWERED = auto()
  START_DELIVERED = auto()


@dataclass(frozen=True, slots=True)
class Result:
  end: End
  progress: Progress

  @property
  def delivered(self) -> bool:
    """The start message was acknowledged (Bluetooth) or accepted by the tunnel."""
    return Progress.START_DELIVERED in self.progress
