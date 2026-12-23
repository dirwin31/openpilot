class ProtocolError(Exception):
  """The byte stream can no longer be trusted, so its connection has to end."""


class Refused(Exception):
  """One request is unacceptable; it gets an error status and the connection lives on."""

  def __init__(self, status: int) -> None:
    super().__init__(status)
    self.status = status
