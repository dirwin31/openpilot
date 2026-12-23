"""What the surrounding application plugs in."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
  from .media import CodecConfig
  from .session import Session


@dataclass(frozen=True)
class SessionKeys:
  shared_secret: bytes = field(repr=False)
  from_phone: bytes = field(repr=False)
  to_phone: bytes = field(repr=False)


@dataclass(frozen=True)
class VerifyResult:
  body: bytes
  keys: SessionKeys | None = None  # set on the reply that completes verification


class Pairing(Protocol):
  """Pairing state of one control connection."""

  def pair_setup(self, body: bytes) -> bytes: ...
  def pair_verify(self, body: bytes) -> VerifyResult: ...
  def auth_setup(self, body: bytes) -> bytes: ...


@dataclass(frozen=True)
class AudioContext:
  """Socket addresses are as returned by the socket module, so IPv6 scopes survive."""
  local: tuple[Any, ...] = field(repr=False)
  phone: tuple[Any, ...] = field(repr=False)
  shared_secret: bytes = field(repr=False)
  clock_offset: Callable[[], float | None] = field(repr=False)  # phone clock minus timing.ntp_now, seconds


class AudioStreams(Protocol):
  """Audio of one session, on the session thread, close last; set_call_active repeats every report, even an unchanged one."""

  def setup(self, stream: dict[str, Any]) -> dict[str, Any] | None: ...
  def stop(self, stream_type: int) -> None: ...
  def set_call_active(self, active: bool) -> None: ...
  def close(self) -> None: ...


PairingFactory = Callable[[], Pairing]
AudioFactory = Callable[["Session", AudioContext], AudioStreams]


class Host:
  """Receives session events on the session's own thread, which also answers the phone, so hand slow work elsewhere."""

  def session_active(self, session: Session) -> None: ...
  def events_ready(self, session: Session) -> None:
    """Sending works from now on. Comes again when the phone replaces the event channel; anything unsent is gone."""

  def codec_config(self, session: Session, config: CodecConfig) -> None: ...
  def video_frame(self, session: Session, annex_b: bytes) -> None: ...
  def tunnel_opened(self, session: Session) -> None: ...
  def tunnel_data(self, session: Session, data: bytes) -> None: ...
  def command(self, session: Session, kind: str, params: dict[str, Any]) -> None: ...
  def session_closed(self, session: Session) -> None: ...
