"""SRP against the public HomeKit specification's vector and an independent client."""

import pytest
from openpilot.starpilot.system.carplay.phone_pairing.tests.phone_client import N, SrpClient, number

from openpilot.starpilot.system.carplay.phone_pairing import ProtocolError
from openpilot.starpilot.system.carplay.phone_pairing.srp import PRIME, SrpServer


def agree(client: SrpClient, server: SrpServer) -> bytes:
  key, server_proof = server.confirm(client.A, client.answer(server.salt, server.public_key))
  assert key == client.K
  assert server_proof == client.expected_server_proof
  return key


def test_prime_matches_its_published_formula():
  assert PRIME == N


def test_homekit_vector():
  salt = bytes.fromhex("BEB25379D1A8581EB5A727673A2441EE")
  client = SrpClient("alice", "password123", 0x60975527035CF2AD1989806F0407210BC81EDC04E2762A56AFD529DDDA2D4393)
  server = SrpServer("alice", "password123", salt=salt, secret=0xE487CB59D31AC550471E81F00F6928E01DDA08E974A004F49E61F5D105284D20)
  key = agree(client, server)
  assert client.A.hex().upper().startswith("FAB6F5D2615D1E323512E7991CC37443")
  assert f"{client.u:0128X}" == (
    "03AE5F3C3FA9EFF1A50D7DBB8D2F60A1EA66EA712D50AE976EE34641A1CD0E51" +
    "C4683DA383E8595D6CB56A15D5FBC7543E07FBDDD316217E01A391A18EF06DFF"
  )
  assert key.hex().upper() == (
    "5CBC219DB052138EE1148C71CD4498963D682549CE91CA24F098468F06015BEB" +
    "6AF245C2093F98C3651BCA83AB8CAB2B580BBF02184FEFDF26142F73DF95AC50"
  )


def test_leading_zero_bytes():
  # Offsets found by search: the first gives a short shared secret, the second a short server key.
  client = SrpClient("Pair-Setup", "3939", number(bytes(range(32))))
  short = 2 ** (383 * 8)
  servers = [SrpServer("Pair-Setup", "3939", salt=bytes(range(16)), secret=2**255 + offset) for offset in (30, 48)]
  agree(client, servers[0])
  assert client.S < short
  agree(client, servers[1])
  assert number(servers[1].public_key) < short and len(servers[1].public_key) == 384


def test_wrong_password():
  client, server = SrpClient("Pair-Setup", "0000"), SrpServer("Pair-Setup", "3939")
  with pytest.raises(ProtocolError, match="proof"):
    server.confirm(client.A, client.answer(server.salt, server.public_key))


@pytest.mark.parametrize("key", [b"", bytes(384), N.to_bytes(384), (2 * N).to_bytes(385), (N + 5).to_bytes(384), b"z" * 4000])
def test_degenerate_client_keys(key):
  with pytest.raises(ProtocolError, match="out of range"):
    SrpServer("Pair-Setup", "3939").confirm(key, bytes(64))


def test_every_attempt_is_fresh():
  first, second = SrpServer("a", "b"), SrpServer("a", "b")
  assert first.salt != second.salt and first.public_key != second.public_key
