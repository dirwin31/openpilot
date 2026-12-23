"""Exceptions, split by who is at fault; messages never contain peer data, so they are safe to log."""


class ProtocolError(Exception):
  """The peer sent something malformed, out of order, or not authentic."""


class StoreError(Exception):
  """The paired-phone file could not be read or updated."""


class SignerError(Exception):
  """The host's certificate signer failed or returned something unusable."""
