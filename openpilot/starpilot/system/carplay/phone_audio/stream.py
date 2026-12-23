"""One audio stream: its two sockets and the thread that plays what arrives on them."""

import contextlib
import selectors
import socket
import threading
from collections.abc import Callable

from .codecs import Decoder
from .microphone import MicrophoneSender
from .packets import PacketOpener
from .setup import StreamInfo, log_name

MAX_DATAGRAM = 65535
ERROR_PAUSE = 0.05
STOP_TIMEOUT = 5.0  # for an application that is stuck playing
# Room for 200 ms of the heaviest audio (39 kB) plus the kernel's overhead of a few kB per packet.
RECEIVE_BUFFER = 2**20


class _ReceiverThread(threading.Thread):
  """A distinct type, so that code can tell whether it is running inside an audio callback."""


def _bind(family: int, address: str) -> socket.socket:
  sock = socket.socket(family, socket.SOCK_DGRAM)
  try:
    sock.bind((address, 0))
    sock.setblocking(False)
  except BaseException:
    sock.close()
    raise
  return sock


def _enlarge_buffer(sock: socket.socket) -> None:
  # Never shrinks a larger default. Linux grants what net.core.rmem_max allows; macOS raises instead.
  if sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF) < RECEIVE_BUFFER:
    with contextlib.suppress(OSError):
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RECEIVE_BUFFER)


class AudioStream:
  """One stream from the phone; request_stop() silences it at once and wait_stopped() waits for the application."""

  def __init__(self, info: StreamInfo, opener: PacketOpener, decoder: Decoder | None, family: int, bind_address: str,
               play: Callable[[StreamInfo, bytes], None], log: Callable[[str], None]):
    """Without a decoder the audio is discarded. Takes ownership of the decoder, unless it raises."""
    self.info = info
    self._opener = opener
    self._decoder = decoder
    self._play = play
    self._log = log
    self._lock = threading.Lock()
    self._stopping = threading.Event()
    self._thread: _ReceiverThread | None = None
    self._microphone: MicrophoneSender | None = None
    self._reported: set[str] = set()
    self._sockets: list[socket.socket] = []
    try:
      for _ in range(2):
        self._sockets.append(_bind(family, bind_address))
      _enlarge_buffer(self._sockets[0])
      self._sockets += socket.socketpair()
    except BaseException:
      self._close_sockets()
      raise
    self._data, self._control, self._wake_receiver, self._waker = self._sockets
    self.data_port: int = self._data.getsockname()[1]
    self.control_port: int = self._control.getsockname()[1]

  def start(self) -> bool:
    """False if the stream was stopped before it could start."""
    with self._lock:
      if self._stopping.is_set():
        return False
      thread = _ReceiverThread(target=self._run, name=f"phone-audio-{self.info.type}", daemon=True)
      thread.start()
      self._thread = thread
      return True

  def microphone_socket(self) -> socket.socket:
    """A socket sending from the data port, for the caller to own. OSError if the stream has stopped."""
    with self._lock:
      if self._stopping.is_set():
        raise OSError("stream has stopped")
      return self._data.dup()

  def attach_microphone(self, microphone: MicrophoneSender) -> bool:
    """False if the stream has stopped, in which case the caller still owns the microphone."""
    with self._lock:
      if self._stopping.is_set():
        return False
      self._microphone = microphone
      return True

  def request_stop(self) -> None:
    with self._lock:
      if self._stopping.is_set():
        return
      # Wake first: the receiver closes this socket as soon as it sees the flag.
      self._waker.send(b"x")
      self._stopping.set()
      if self._microphone:
        self._microphone.mute()
      if self._thread is None:
        self._release()

  def wait_stopped(self) -> bool:
    """Whether playback has really finished; from inside an audio callback this does not wait, since two could wait for each other."""
    with self._lock:
      microphone, self._microphone = self._microphone, None
      thread = self._thread
    if microphone:
      try:
        microphone.close()
      except Exception as error:
        self._log(f"{log_name(self.info)}: stopping capture failed ({type(error).__name__})")
    if thread and not isinstance(threading.current_thread(), _ReceiverThread):
      thread.join(STOP_TIMEOUT)
    return thread is None or not thread.is_alive()

  def _run(self) -> None:
    try:
      # Not select(), which fails once the host process has more than 1024 files open.
      with selectors.PollSelector() as selector:
        for sock in (self._data, self._control, self._wake_receiver):
          selector.register(sock, selectors.EVENT_READ, sock)
        while not self._stopping.is_set():
          for key, _ in selector.select():
            if key.data is not self._wake_receiver:
              self._receive(key.data)
    finally:
      self._release()

  def _receive(self, sock: socket.socket) -> None:
    try:
      datagram = sock.recv(MAX_DATAGRAM)
    except BlockingIOError:
      return
    except OSError as error:
      self._report_once("receiving failed", error)
      self._stopping.wait(ERROR_PAUSE)  # a lasting error must not become a busy loop
      return
    if sock is self._control or self._decoder is None:
      return
    try:
      pcm = self._decoder.decode(self._opener.open(datagram).body)
    except Exception as error:  # nothing a packet contains may end the thread
      self._report_once("dropping bad packets", error)
      return
    if self._stopping.is_set():
      return
    try:
      self._play(self.info, pcm)
    except Exception as error:
      self._report_once("the application failed to play audio", error)

  def _report_once(self, problem: str, error: Exception) -> None:
    kind = type(error).__name__
    if (key := problem + kind) not in self._reported:
      self._reported.add(key)
      self._log(f"{log_name(self.info)}: {problem} ({kind})")

  def _release(self) -> None:
    self._close_sockets()
    if self._decoder:
      self._decoder.close()

  def _close_sockets(self) -> None:
    for sock in self._sockets:
      sock.close()
