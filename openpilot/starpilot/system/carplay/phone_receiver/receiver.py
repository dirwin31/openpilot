"""The listening side: admits connections and decides which session is current."""

import logging
import socket
import threading
import time

from .capabilities import ReceiverConfig
from .interfaces import AudioFactory, Host, PairingFactory
from .net import Loop, listening_socket
from .session import CLOSE_WAIT, Session

log = logging.getLogger("phone_receiver")

REPLACE_WAIT = 1.0


class Receiver:
  """Listens until closed. A closed receiver cannot be started again."""

  def __init__(self, config: ReceiverConfig, pairing: PairingFactory, host: Host, audio: AudioFactory | None = None) -> None:
    self._config = config
    self._pairing = pairing
    self._host = host
    self._audio = audio
    self._lock = threading.Lock()
    self._sessions: list[Session] = []  # oldest first, including those still ending
    self._current: Session | None = None
    self._closed = False
    self._loop: Loop | None = None
    self._thread: threading.Thread | None = None
    self.port = 0

  def __enter__(self) -> "Receiver":
    self.start()
    return self

  def __exit__(self, *_: object) -> None:
    self.close()

  @property
  def session(self) -> Session | None:
    """The verified session in charge, if any."""
    return self._current

  def start(self) -> None:
    with self._lock:
      if self._closed or self._loop:
        raise RuntimeError("receiver already used")
      listener = listening_socket(self._config.host, self._config.port)
      try:
        loop = Loop()
      except OSError:
        listener.close()
        raise
      self.port = listener.getsockname()[1]
      loop.watch(listener, lambda _readable, _writable: self._accept(listener))
      thread = threading.Thread(target=self._run, args=(loop,), name="phone-receiver", daemon=True)
      try:
        thread.start()
      except RuntimeError:
        loop.close()
        raise
      self._loop, self._thread = loop, thread

  def close(self, wait: float = CLOSE_WAIT) -> bool:
    """Stop listening, end every session, and report whether all of it has fully ended."""
    deadline = time.monotonic() + wait
    with self._lock:
      self._closed = True
      sessions = list(self._sessions)
      loop, thread = self._loop, self._thread
    if loop is None or thread is None:
      return True
    loop.stop()
    for session in sessions:
      session.close(wait=0)  # ask all of them before waiting for any
    if threading.current_thread() is not thread:  # the pairing factory runs there and may call this
      thread.join(wait)
    ended = [session.close(max(0.0, deadline - time.monotonic())) for session in sessions]
    return all(ended) and not thread.is_alive()

  def _run(self, loop: Loop) -> None:
    try:
      loop.run()
    except Exception as error:
      log.error("receiver failed: %s", type(error).__name__)  # noqa: TRY400 - a traceback could hold secrets
    finally:
      loop.close()

  def _accept(self, listener: socket.socket) -> None:
    try:
      sock, _ = listener.accept()
    except OSError:
      time.sleep(0.05)  # out of descriptors, most likely; the listener stays readable, so do not spin
      return
    self._make_room()
    try:
      session = Session(sock, self._config, self._pairing(), self._host, self._audio, self._verified, self._finished)
    except Exception as error:
      log.error("connection refused: %s", type(error).__name__)  # noqa: TRY400 - a traceback could hold secrets
      sock.close()
      return
    with self._lock:
      admitted = not self._closed and len(self._sessions) < self._config.max_connections
      if admitted:
        self._sessions.append(session)
        try:
          session.start()
        except RuntimeError:
          self._sessions.remove(session)
          admitted = False
    if not admitted:
      session.abandon()

  def _make_room(self) -> None:
    """At the cap, the oldest connection that never verified gives way to the newcomer."""
    with self._lock:
      if len(self._sessions) < self._config.max_connections:
        return
      victim = next((session for session in self._sessions if not session.verified), None)
    if victim:
      victim.close(REPLACE_WAIT)

  # Called on session threads

  def _verified(self, session: Session) -> None:
    with self._lock:
      if session.closing:
        return
      previous, self._current = self._current, session
    if previous:
      log.info("a newer session replaces the current one")
      previous.close(REPLACE_WAIT)

  def _finished(self, session: Session) -> None:
    with self._lock:
      self._sessions.remove(session)
      if self._current is session:
        self._current = None
