"""The link layer as a state machine: bytes and the current time in, frames out."""
import secrets
import struct
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto

from .outcome import End
from .packet import HELLO, MAX_PACKET, OVERHEAD, Control, Packet, Scanner

CONTROL_SESSION_TYPE = 0
# (id, type, version). Known-working receivers advertise all three; only control is used.
SESSIONS = ((1, CONTROL_SESSION_TYPE, 2), (2, 2, 1), (3, 1, 2))

MIN_PEER_PACKET = 32
MAX_IN_FLIGHT = 64  # far below half the sequence space, so old and new never look alike
MAX_PEER_SESSIONS = 16
MAX_QUEUED_BYTES = 256 * 1024
MAX_DISCARDED_BYTES = 256 * 1024  # a few damaged packets of the largest size

_TERMS = struct.Struct(">BBHHHBB")


@dataclass(frozen=True, slots=True)
class LinkTerms:
  """The SYN payload. Times are in milliseconds; sessions are (id, type, version)."""
  window: int = 4
  max_packet: int = MAX_PACKET
  retransmit_ms: int = 0
  ack_ms: int = 0
  retries: int = 0
  ack_every: int = 0
  sessions: tuple[tuple[int, int, int], ...] = SESSIONS

  def encode(self) -> bytes:
    head = _TERMS.pack(1, self.window, self.max_packet, self.retransmit_ms, self.ack_ms, self.retries, self.ack_every)
    return head + b"".join(bytes(session) for session in self.sessions)

  @classmethod
  def decode(cls, payload: bytes) -> "LinkTerms":
    if len(payload) < _TERMS.size:
      raise ValueError("bad SYN size")
    version, *limits = _TERMS.unpack_from(payload)
    if version != 1:
      raise ValueError("unknown link version")
    table = payload[_TERMS.size:]
    count = min(len(table) // 3, MAX_PEER_SESSIONS)  # phones may add stray bytes
    return cls(*limits, tuple((table[i], table[i + 1], table[i + 2]) for i in range(0, count * 3, 3)))

  @property
  def control_ids(self) -> set[int]:
    return {ident for ident, kind, _ in self.sessions if kind == CONTROL_SESSION_TYPE}


@dataclass(frozen=True, slots=True)
class LinkProfile:
  terms: LinkTerms
  tunnel: bool  # the transport is reliable: no waiting for a hello, no data acknowledgments
  hello_interval: float = 1.0
  hello_attempts: int = 30
  syn_interval: float = 1.0
  syn_attempts: int = 10

  def __post_init__(self) -> None:
    terms = self.terms
    reliability = (terms.retransmit_ms, terms.ack_ms, terms.retries, terms.ack_every)
    if self.tunnel and any(reliability) or not self.tunnel and not all(reliability):
      raise ValueError("reliability terms do not suit the profile")
    if not 1 <= terms.window <= MAX_IN_FLIGHT or not MIN_PEER_PACKET <= terms.max_packet <= MAX_PACKET:
      raise ValueError("window or packet size out of range")
    if not terms.control_ids:
      raise ValueError("a control session is required")


BLUETOOTH = LinkProfile(LinkTerms(retransmit_ms=2000, ack_ms=200, retries=5, ack_every=2), tunnel=False)
TUNNEL = LinkProfile(LinkTerms(), tunnel=True)


class LinkState(Enum):
  HELLO = auto()
  NEGOTIATING = auto()
  OPEN = auto()
  CLOSED = auto()


@dataclass(slots=True)
class _Sent:
  sequence: int
  payload: bytes = field(repr=False)
  due: float
  retries: int = 0
  requested_at: float = float("-inf")
  resend: bool = False


class Link:
  """Call receive() with input, then poll() for frames to write, and again by deadline(); network input never raises."""

  def __init__(self, profile: LinkProfile, first_sequence: int | None = None) -> None:
    self.state = LinkState.NEGOTIATING if profile.tunnel else LinkState.HELLO
    self.end: End | None = None
    self.peer: LinkTerms | None = None
    self.delivered = 0  # chunks acknowledged, or in a tunnel handed out by poll()
    self._profile = profile
    self._scanner = Scanner(profile.terms.max_packet)
    # Random, so a stray packet from an earlier link is unlikely to fit this one.
    self._sequence = secrets.randbelow(256) if first_sequence is None else first_sequence
    self._received = 0  # last sequence number accepted in order
    self._peer_syn = 0
    self._syn_acked = False
    self._timer = float("-inf")
    self._attempts = 0
    self._hello_at = float("-inf")
    self._want_hello = profile.tunnel
    self._want_syn = False
    self._want_ack = False
    self._want_gaps = False
    self._want_reset = False

    self._queue: deque[bytes] = deque()
    self._queued_bytes = 0
    self._accepted = 0
    self._in_flight: deque[_Sent] = deque()
    self._held: dict[int, Packet] = {}
    self._unacked = 0
    self._ack_due = 0.0
    self._gaps_sent: list[int] = []
    self._gaps_at = float("-inf")
    # Set from the peer's terms when the link opens.
    self._control_ids: set[int] = set()
    self._window = self._ack_every = self._max_retries = 1
    self._retransmit_after = self._ack_after = 0.0

  def send(self, data: bytes) -> int:
    """Queues control-session bytes; they are delivered once `delivered` reaches the result."""
    if self.peer is None:
      raise RuntimeError("link is not open")
    if self._queued_bytes + len(data) > MAX_QUEUED_BYTES:
      self._stop(End.LIMIT)
    if self.state is LinkState.CLOSED:
      return self._accepted + 1  # never reached
    room = self.peer.max_packet - OVERHEAD
    chunks = [data[i:i + room] for i in range(0, len(data), room)]
    self._queue.extend(chunks)
    self._queued_bytes += len(data)
    self._accepted += len(chunks)
    return self._accepted

  def acknowledge(self) -> None:
    """Lets the next poll() acknowledge received data without waiting for more."""
    self._want_ack |= self._unacked > 0

  def close(self) -> None:
    self._stop(None)

  def _stop(self, end: End | None) -> None:
    if self.state is LinkState.CLOSED:
      return
    self._want_reset = self.state is not LinkState.HELLO and end is not End.PEER_RESET
    self.state = LinkState.CLOSED
    self.end = end
    self._queue.clear()
    self._in_flight.clear()
    self._held.clear()

  # Input

  def receive(self, data: bytes, now: float) -> bytes:
    """Returns the control-session bytes that data completed, in order."""
    if self.state is LinkState.CLOSED:
      return b""
    delivered = bytearray()
    for item in self._scanner.feed(data):
      if isinstance(item, Packet):
        delivered += self._on_packet(item, now)
      else:
        self._on_hello(now)
      if self.state is LinkState.CLOSED:
        break
    if self._scanner.discarded > MAX_DISCARDED_BYTES:
      self._stop(End.LIMIT)
    return bytes(delivered)

  def _on_hello(self, now: float) -> None:
    if self.state is LinkState.HELLO:
      self._negotiate(now)
    elif self.state is LinkState.NEGOTIATING and not self._profile.tunnel:
      # The phone is still asking, so it may have missed ours. The interval stops an echo loop.
      self._want_hello |= now >= self._hello_at + self._profile.hello_interval

  def _negotiate(self, now: float) -> None:
    self.state = LinkState.NEGOTIATING
    self._timer = now
    self._attempts = 0
    self._want_hello = self._hello_at == float("-inf")

  def _on_packet(self, packet: Packet, now: float) -> bytes:
    if packet.control & Control.RST:
      self._stop(End.PEER_RESET)
      return b""
    if packet.control & Control.SYN:
      self._on_syn(packet, now)
      return b""
    if packet.control & Control.ACK:
      self._on_ack(packet.acknowledgement)
    if self.state is not LinkState.OPEN:
      return b""
    if packet.control & Control.EAK:
      self._on_gaps(packet.payload, now)
      return b""
    return self._on_data(packet, now) if packet.payload else b""

  def _on_syn(self, packet: Packet, now: float) -> None:
    if self.state is LinkState.OPEN:
      if packet.sequence == self._peer_syn:
        self._want_ack = True
      else:
        self._stop(End.PROTOCOL_ERROR)  # the phone started over; our conversation is stale
      return
    if self.state is LinkState.HELLO:
      self._negotiate(now)
    try:
      terms = LinkTerms.decode(packet.payload)
    except ValueError:
      self._stop(End.NEGOTIATION)
      return
    if terms.window == 0 or terms.max_packet < MIN_PEER_PACKET:
      self._stop(End.NEGOTIATION)
      return
    self.peer = terms
    self._peer_syn = self._received = packet.sequence
    if packet.control & Control.ACK and self._answers_syn(packet.acknowledgement):
      self._syn_acked = True
    if self._syn_acked:
      self._open()
      self._want_ack = True
    else:
      self._want_syn = True

  def _answers_syn(self, acknowledged: int) -> bool:
    # In a tunnel, once the phone's SYN is here, its ACK counts whatever number it carries.
    return acknowledged == self._sequence or self._profile.tunnel and self.peer is not None

  def _open(self) -> None:
    assert self.peer is not None
    ours, theirs = self._profile.terms, self.peer
    # Obey the phone's limits, but not values that would spin, stall or give up at once.
    self._control_ids = ours.control_ids | theirs.control_ids
    self._window = min(theirs.window, MAX_IN_FLIGHT)
    self._retransmit_after = min(max(theirs.retransmit_ms or ours.retransmit_ms, 100), 10_000) / 1000
    self._ack_after = min(theirs.ack_ms / 1000, self._retransmit_after / 2)
    self._ack_every = min(max(theirs.ack_every, 1), ours.window)
    self._max_retries = min(max(theirs.retries, 1), 30)
    self.state = LinkState.OPEN

  def _on_ack(self, acknowledged: int) -> None:
    if self.state is LinkState.NEGOTIATING:
      if self._answers_syn(acknowledged):
        self._syn_acked = True
        if self.peer is not None:
          self._open()
    elif self._in_flight:
      covered = (acknowledged - self._in_flight[0].sequence & 0xFF) + 1
      if covered <= len(self._in_flight):
        for _ in range(covered):
          self._in_flight.popleft()
        self.delivered += covered

  def _on_gaps(self, missing: bytes, now: float) -> None:
    for sent in self._in_flight:
      if sent.sequence in missing and now >= sent.requested_at + self._retransmit_after / 4:
        sent.requested_at = now
        sent.resend = True

  def _on_data(self, packet: Packet, now: float) -> bytes:
    ahead = packet.sequence - self._received - 1 & 0xFF
    if self._profile.tunnel:
      if ahead == 0:
        return self._accept(packet)
      if ahead < 128:
        self._stop(End.PROTOCOL_ERROR)  # nobody will resend the missing data
      return b""

    if ahead >= self._profile.terms.window:
      self._want_ack = True  # a repeat, so our acknowledgement was lost; or beyond our window
      return b""
    self._held[packet.sequence] = packet
    if ahead:
      gaps = self._gaps()
      self._want_gaps |= gaps != self._gaps_sent or now >= self._gaps_at + self._retransmit_after / 2
      return b""
    delivered = bytearray()
    while (ready := self._held.pop(self._received + 1 & 0xFF, None)) is not None:
      delivered += self._accept(ready)
      if self._unacked == 0:
        self._ack_due = now + self._ack_after
      self._unacked += 1
    return bytes(delivered)

  def _accept(self, packet: Packet) -> bytes:
    self._received = packet.sequence
    return packet.payload if packet.session in self._control_ids else b""

  def _gaps(self) -> list[int]:
    furthest = max((sequence - self._received - 1 & 0xFF for sequence in self._held), default=0)
    expected = (self._received + 1 + i & 0xFF for i in range(furthest))
    return [sequence for sequence in expected if sequence not in self._held]

  # Output

  def deadline(self) -> float | None:
    """When poll() next has timed work, given that it has been called since the last input."""
    if self.state in (LinkState.HELLO, LinkState.NEGOTIATING):
      return self._timer
    if self.state is LinkState.CLOSED:
      return None
    due = [sent.due for sent in self._in_flight]
    if self._unacked:
      due.append(self._ack_due)
    return min(due, default=None)

  def poll(self, now: float) -> list[bytes]:
    """Returns every frame that may be written now; acknowledgments are built here, so they cannot pile up."""
    frames: list[bytes] = []
    if self.state in (LinkState.HELLO, LinkState.NEGOTIATING):
      self._poll_opening(frames, now)
    elif self.state is LinkState.OPEN:
      self._poll_open(frames, now)
    if self.state is LinkState.CLOSED and self._want_reset:
      self._want_reset = False
      frames.append(self._frame(Control.RST))
    return frames

  def _poll_opening(self, frames: list[bytes], now: float) -> None:
    profile = self._profile
    greeting = self.state is LinkState.HELLO
    if now >= self._timer:
      if self._attempts >= (profile.hello_attempts if greeting else profile.syn_attempts):
        self._stop(End.NO_ANSWER)
        return
      self._attempts += 1
      self._timer = now + (profile.hello_interval if greeting else profile.syn_interval)
      if greeting:
        self._want_hello = True
      else:
        self._want_syn = True
    if self._want_hello:
      self._want_hello = False
      self._hello_at = now
      frames.append(HELLO)
    if self._want_syn:
      self._want_syn = False
      control = Control.SYN if self.peer is None else Control.SYN | Control.ACK
      frames.append(self._frame(control, payload=profile.terms.encode()))

  def _poll_open(self, frames: list[bytes], now: float) -> None:
    if self._want_gaps and (gaps := self._gaps()):
      self._gaps_sent, self._gaps_at = gaps, now
      frames.append(self._frame(Control.EAK | Control.ACK, payload=bytes(gaps)))
    elif self._want_ack:
      frames.append(self._frame(Control.ACK))
    self._want_gaps = self._want_ack = False

    for sent in self._in_flight:
      expired = now >= sent.due
      if expired and sent.retries >= self._max_retries:
        self._stop(End.NO_ANSWER)
        return
      if expired or sent.resend:
        sent.retries += expired
        sent.resend = False
        sent.due = now + self._retransmit_after
        frames.append(self._data(sent.sequence, sent.payload))

    while self._queue and (self._profile.tunnel or len(self._in_flight) < self._window):
      payload = self._queue.popleft()
      self._queued_bytes -= len(payload)
      self._sequence = self._sequence + 1 & 0xFF
      frames.append(self._data(self._sequence, payload))
      if self._profile.tunnel:
        self.delivered += 1
      else:
        self._in_flight.append(_Sent(self._sequence, payload, now + self._retransmit_after))

    if self._unacked and (self._unacked >= self._ack_every or now >= self._ack_due):
      frames.append(self._frame(Control.ACK))

  def _data(self, sequence: int, payload: bytes) -> bytes:
    self._unacked = 0
    session = min(self._profile.terms.control_ids)
    return Packet(Control.ACK, sequence, self._received, session, payload).encode()

  def _frame(self, control: int, payload: bytes = b"") -> bytes:
    if control & Control.ACK:
      self._unacked = 0
    return Packet(control, self._sequence, self._received, 0, payload).encode()
