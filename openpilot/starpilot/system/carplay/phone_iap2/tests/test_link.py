import random
from dataclasses import replace

import pytest
from openpilot.starpilot.system.carplay.phone_iap2.tests.phone import ACK, EAK, HELLO, RST, SYN, PhoneLink, packet, split_frames, syn_payload

from openpilot.starpilot.system.carplay.phone_iap2 import BLUETOOTH, TUNNEL, End
from openpilot.starpilot.system.carplay.phone_iap2.link import MAX_QUEUED_BYTES, Link, LinkState, LinkTerms


def frames(link, now=0.0):
  result = split_frames(b"".join(link.poll(now)))
  # Whatever was polled, nothing may be left that is already due.
  assert link.poll(now) == []
  assert link.deadline() is None or link.deadline() > now
  return result


def opened(first=20, phone=100, profile=BLUETOOTH, **terms):
  link = Link(profile, first)
  if not profile.tunnel:
    link.receive(HELLO, 0.0)
  frames(link)
  if profile.tunnel:
    terms = {"rto": 0, "ack": 0, "retries": 0, "cumulative": 0} | terms
  link.receive(packet(SYN | ACK, phone, first, 0, syn_payload(**terms)), 0.0)
  assert link.state is LinkState.OPEN
  assert frames(link) == [(ACK, first, phone, 0, b"")]
  return link


def data(seq, body, ack=20):
  return packet(ACK, seq, ack, 1, body)


# Opening

def test_bluetooth_repeats_hello_until_answered():
  link = Link(BLUETOOTH, 20)
  assert frames(link, 0.0) == [HELLO]
  assert frames(link, 0.5) == []
  assert frames(link, 1.0) == [HELLO]
  link.receive(b"junk" + HELLO, 1.1)
  (syn,) = frames(link, 1.1)
  assert syn[:4] == (SYN, 20, 0, 0)
  assert LinkTerms.decode(syn[4]) == BLUETOOTH.terms


def test_hello_goes_out_even_if_the_phone_was_first():
  link = Link(BLUETOOTH, 20)
  link.receive(HELLO, 0.0)
  sent = frames(link)
  assert sent[0] == HELLO and sent[1][0] == SYN


def test_tunnel_does_not_wait_for_hello_and_tolerates_it():
  link = Link(TUNNEL, 20)
  sent = frames(link)
  assert sent[0] == HELLO and sent[1][0] == SYN
  assert sent[1][4] == bytes([1, 4, 255, 255]) + bytes(6) + bytes([1, 0, 2, 2, 2, 1, 3, 1, 2])
  link.receive(HELLO, 0.0)
  assert frames(link) == []
  link = opened(profile=TUNNEL)
  link.receive(HELLO, 0.0)
  assert frames(link) == []


def test_late_hello_is_answered_at_most_once_per_interval():
  link = Link(BLUETOOTH, 20)
  link.receive(HELLO, 0.0)
  frames(link, 0.0)
  link.receive(HELLO * 5, 0.5)
  assert frames(link, 0.5) == []
  link.receive(HELLO * 5, 1.5)
  assert frames(link, 1.5).count(HELLO) == 1


@pytest.mark.parametrize("profile,attempts", [(BLUETOOTH, BLUETOOTH.hello_attempts), (TUNNEL, TUNNEL.syn_attempts)])
def test_silence_ends_the_opening(profile, attempts):
  link = Link(profile)
  now = 0.0
  while link.state is not LinkState.CLOSED:
    frames(link, now)
    now += 0.5
    assert now < 100
  assert link.end is End.NO_ANSWER
  assert now >= attempts


def test_crossing_syns_open_the_link():
  link = Link(BLUETOOTH, 20)
  link.receive(HELLO, 0.0)
  frames(link)
  link.receive(packet(SYN, 100, 0, 0, syn_payload()), 0.0)
  (answer,) = frames(link)
  assert answer[:3] == (SYN | ACK, 20, 100)
  link.receive(packet(ACK, 100, 20), 0.0)
  assert link.state is LinkState.OPEN


def test_repeated_syn_is_acknowledged_without_losing_state():
  link = opened()
  assert link.receive(data(101, b"a"), 0.0) == b"a"
  frames(link)
  link.receive(packet(SYN | ACK, 100, 20, 0, syn_payload()), 0.01)
  assert frames(link, 0.01) == [(ACK, 20, 101, 0, b"")]
  assert link.receive(data(102, b"b"), 0.02) == b"b"


def test_syn_with_another_sequence_ends_an_open_link():
  link = opened()
  link.receive(packet(SYN, 5, 0, 0, syn_payload()), 0.0)
  assert link.end is End.PROTOCOL_ERROR
  assert frames(link)[0][0] == RST


def test_first_data_stands_in_for_a_lost_final_ack():
  link = Link(BLUETOOTH, 20)
  link.receive(HELLO, 0.0)
  frames(link)
  link.receive(packet(SYN, 100, 0, 0, syn_payload()), 0.0)
  frames(link)
  assert link.receive(data(101, b"early"), 0.0) == b"early"


@pytest.mark.parametrize("payload", [
  b"", b"\x01", syn_payload()[:9], b"\x02" + syn_payload()[1:], syn_payload(window=0), syn_payload(size=10),
])
def test_unusable_terms_end_negotiation(payload):
  link = Link(TUNNEL, 20)
  frames(link)
  link.receive(packet(SYN | ACK, 100, 20, 0, payload), 0.0)
  assert link.end is End.NEGOTIATION


@pytest.mark.parametrize("profile", [BLUETOOTH, TUNNEL])
@pytest.mark.parametrize("payload", [
  syn_payload(sessions=()), syn_payload(sessions=((2, 2, 1),)), syn_payload() + b"\x07", syn_payload() + b"\x07\x08",
  syn_payload(sessions=()) + b"\x07", syn_payload(sessions=((1, 0, 2), (1, 0, 2))),
])
def test_odd_session_tables_fall_back_to_our_ids(profile, payload):
  link = Link(profile, 20)
  link.receive(HELLO, 0.0)
  frames(link)
  link.receive(packet(SYN | ACK, 100, 20, 0, payload), 0.0)
  assert link.state is LinkState.OPEN
  frames(link)
  assert link.receive(data(101, b"in"), 0.0) == b"in"
  link.send(b"out")
  assert frames(link) == [(ACK, 21, 101, 1, b"out")]


def test_a_huge_session_table_is_cut_short():
  link = Link(TUNNEL, 20)
  frames(link)
  table = tuple((i % 256, 0, 2) for i in range(21_800))
  link.receive(packet(SYN | ACK, 100, 20, 0, syn_payload(sessions=table)), 0.0)
  assert link.state is LinkState.OPEN
  assert link.peer is not None and len(link.peer.sessions) <= 16
  assert link.receive(data(101, b"in"), 0.0) == b"in"


@pytest.mark.parametrize("profile", [BLUETOOTH, TUNNEL])
def test_both_profiles_advertise_the_known_working_terms(profile):
  assert profile.terms.max_packet == 65535
  assert [session[1:] for session in profile.terms.sessions] == [(0, 2), (2, 1), (1, 2)]
  assert len({session[0] for session in profile.terms.sessions}) == 3


@pytest.mark.parametrize("control", [SYN, SYN | ACK])
def test_any_ack_completes_negotiation_in_the_tunnel(control):
  link = Link(TUNNEL, 20)
  frames(link)
  link.receive(packet(control, 100, 99, 0, syn_payload()), 0.0)
  if control == SYN:
    assert link.state is LinkState.NEGOTIATING
    assert frames(link)[0][:3] == (SYN | ACK, 20, 100)
    link.receive(packet(ACK, 100, 55), 0.0)
  assert link.state is LinkState.OPEN


def test_an_ack_before_the_phones_syn_does_not_count():
  link = Link(TUNNEL, 20)
  frames(link)
  link.receive(packet(ACK, 0, 55) + packet(SYN, 100, 0, 0, syn_payload()), 0.0)
  assert link.state is LinkState.NEGOTIATING


def test_bluetooth_still_compares_the_acknowledgement():
  link = Link(BLUETOOTH, 20)
  link.receive(HELLO, 0.0)
  frames(link)
  link.receive(packet(SYN | ACK, 100, 99, 0, syn_payload()) + packet(ACK, 100, 55), 0.0)
  assert link.state is LinkState.NEGOTIATING


@pytest.mark.parametrize("change", [
  {"tunnel": True}, {"terms": LinkTerms()}, {"terms": replace(BLUETOOTH.terms, window=0)},
  {"terms": replace(BLUETOOTH.terms, max_packet=20)}, {"terms": replace(BLUETOOTH.terms, sessions=())},
])
def test_inconsistent_profiles_are_refused(change):
  with pytest.raises(ValueError):
    replace(BLUETOOTH, **change)


# Data

def test_window_and_packet_limit_of_the_phone_are_obeyed():
  link = opened(window=3, size=40)
  mark = link.send(bytes(200))
  assert mark == 7
  sent = frames(link)
  assert [(item[1], len(item[4])) for item in sent] == [(21, 30), (22, 30), (23, 30)]
  link.receive(packet(ACK, 100, 22), 0.0)
  assert [item[1] for item in frames(link)] == [24, 25]
  assert link.delivered == 2


def test_acks_for_things_never_sent_are_ignored():
  link = opened()
  link.send(b"x")
  frames(link)
  for ack in (22, 60, 200, 20):
    link.receive(packet(ACK, 100, ack), 0.0)
  assert link.delivered == 0
  link.receive(packet(ACK, 100, 21), 0.0)
  link.receive(packet(ACK, 100, 21), 0.0)
  assert link.delivered == 1


def test_retransmits_with_a_fresh_ack_then_gives_up():
  link = opened(rto=1000, retries=2)
  link.send(b"hello")
  assert frames(link, 0.0) == [(ACK, 21, 100, 1, b"hello")]
  link.receive(data(101, b"x"), 0.5)
  frames(link, 0.9)
  assert frames(link, 1.0) == [(ACK, 21, 101, 1, b"hello")]
  assert frames(link, 2.0) == [(ACK, 21, 101, 1, b"hello")]
  assert frames(link, 3.0) == [(RST, 21, 101, 0, b"")]
  assert link.end is End.NO_ANSWER


def test_acks_wait_for_company_but_not_past_the_limits():
  link = opened(ack=100, cumulative=2)
  link.receive(data(101, b"a"), 0.0)
  assert frames(link, 0.05) == []
  assert frames(link, 0.1) == [(ACK, 20, 101, 0, b"")]
  link.receive(data(102, b"b") + data(103, b"c"), 0.2)
  assert frames(link, 0.2) == [(ACK, 20, 103, 0, b"")]


def test_ack_count_larger_than_our_window_cannot_stall_the_phone():
  link = opened(cumulative=255, ack=65535)
  link.receive(b"".join(data(101 + i, b"x") for i in range(4)), 0.0)
  assert frames(link) == [(ACK, 20, 104, 0, b"")]


def test_reordering_and_duplicates_deliver_once_in_order():
  link = opened()
  assert link.receive(data(103, b"c") + data(102, b"b") + data(103, b"c"), 0.0) == b""
  assert frames(link)[0] == (EAK | ACK, 20, 100, 0, bytes([101]))
  assert link.receive(data(101, b"a"), 0.0) == b"abc"
  frames(link)
  assert link.receive(data(102, b"b"), 0.0) == b""
  assert frames(link) == [(ACK, 20, 103, 0, b"")]


def test_early_packets_are_bounded_by_our_window():
  link = opened()
  for ahead in range(1, 128):
    link.receive(data(101 + ahead & 0xFF, bytes(1000)), 0.0)
  assert len(link._held) == 3


def test_gap_requests_are_answered_at_once_but_rate_limited():
  link = opened(rto=1000)
  link.send(b"a")
  link.send(b"b")
  frames(link)
  ask = packet(EAK | ACK, 100, 20, 0, bytes([21]) * 100)
  link.receive(ask, 0.01)
  assert [item[1] for item in frames(link, 0.01)] == [21]
  link.receive(ask * 20, 0.02)
  assert frames(link, 0.02) == []


@pytest.mark.parametrize("session", [2, 3, 9])
@pytest.mark.parametrize("profile", [BLUETOOTH, TUNNEL])
def test_data_on_other_sessions_is_acknowledged_and_dropped(profile, session):
  link = opened(profile=profile)
  assert link.receive(packet(ACK, 101, 20, session, b"other"), 0.0) == b""
  assert frames(link, 0.05) == ([] if profile.tunnel else [(ACK, 20, 101, 0, b"")])
  assert link.receive(data(102, b"mine"), 0.1) == b"mine"


@pytest.mark.parametrize("profile", [BLUETOOTH, TUNNEL])
def test_packets_of_the_advertised_size_are_accepted(profile):
  link = opened(profile=profile)
  body = bytes(range(256)) * 255 + bytes(245)
  frame = data(101, body)
  assert len(frame) == 65535
  assert b"".join(link.receive(frame[i:i + 4096], 0.0) for i in range(0, len(frame), 4096)) == body
  assert link.end is None


def test_data_before_a_reset_is_still_returned():
  link = opened()
  assert link.receive(data(101, b"last") + packet(RST, 101) + data(102, b"no"), 0.0) == b"last"
  assert link.end is End.PEER_RESET
  assert frames(link) == []


def test_limits_on_output_and_garbage():
  link = opened()
  mark = link.send(bytes(MAX_QUEUED_BYTES + 1))
  assert link.end is End.LIMIT and link.delivered < mark
  link = opened()
  for _ in range(80):
    link.receive(bytes(4096), 0.0)
  assert link.end is End.LIMIT


@pytest.mark.parametrize("terms", [
  {"rto": 0, "ack": 0, "retries": 0, "cumulative": 0}, {"rto": 1, "ack": 65535, "retries": 255, "window": 255},
])
def test_absurd_terms_neither_spin_nor_stall(terms):
  link = opened(**terms)
  link.send(bytes(100_000))
  polls = 0
  now = 0.0
  while link.state is LinkState.OPEN:
    assert frames(link, now)
    polls += 1
    now = link.deadline() or now
  assert polls <= 40 and now >= 0.1


# Tunnel

def test_tunnel_neither_acknowledges_nor_waits():
  link = opened(profile=TUNNEL)
  mark = link.send(bytes(100_000))
  assert len(frames(link)) == mark > TUNNEL.terms.window
  assert link.receive(b"".join(data(101 + i, b"x") for i in range(50)), 0.0) == b"x" * 50
  assert frames(link, 1000.0) == []
  assert link.deadline() is None


def test_tunnel_drops_repeats_and_ends_on_a_gap():
  link = opened(profile=TUNNEL)
  assert link.receive(data(101, b"a") * 2, 0.0) == b"a"
  link.receive(data(103, b"c"), 0.0)
  assert link.end is End.PROTOCOL_ERROR


# Lossy exchange

PATIENT = replace(BLUETOOTH, hello_attempts=500, syn_attempts=500,
                  terms=replace(BLUETOOTH.terms, max_packet=60, retransmit_ms=300, ack_ms=50, retries=30))


class EnginePeer:
  """Our own link on the far side, as a second opinion to the independent one."""

  def __init__(self):
    self.link = Link(PATIENT, 250)
    self.pending = b""

  def send(self, payload, size):
    self.pending = payload

  def receive(self, received, now):
    return self.link.receive(received, now)

  def poll(self, now):
    if self.pending and self.link.state is LinkState.OPEN:
      self.link.send(self.pending)
      self.pending = b""
    return self.link.poll(now)


@pytest.mark.parametrize("peer", [lambda: PhoneLink(size=60), EnginePeer], ids=["phone", "engine"])
@pytest.mark.parametrize("seed", range(12))
def test_lossy_channel_delivers_everything_once_in_order(peer, seed):
  rng = random.Random(seed)
  far, near = peer(), Link(PATIENT, 240)
  ours, theirs = rng.randbytes(20_000), rng.randbytes(20_000)  # 400 packets each way, so sequences wrap
  far.send(theirs, 50)
  wire = []  # (arrival, order, to_near, frame)
  got_near, got_far = b"", b""
  now, queued, order = 0.0, False, 0
  while now < 600 and (got_near != theirs or got_far != ours or near.delivered < 400):
    if near.state is LinkState.OPEN and not queued:
      queued = True
      assert near.send(ours) == 400
    for to_near, side in ((False, near), (True, far)):
      for frame in side.poll(now):
        for _ in range(rng.choices((0, 1, 2), (15, 75, 10))[0]):
          order += 1
          wire.append((now + rng.uniform(0.001, 0.03), order, to_near, frame))
    now += 0.005
    wire.sort()
    while wire and wire[0][0] <= now:
      _, _, to_near, frame = wire.pop(0)
      if to_near:
        got_near += near.receive(frame, now)
      else:
        got_far += far.receive(frame, now)
    assert near.end is None
  assert got_near == theirs and got_far == ours


@pytest.mark.parametrize("seed", range(30))
def test_hostile_streams_never_raise(seed):
  rng = random.Random(seed)
  link = opened()
  now = 0.0
  for _ in range(400):
    control = rng.choice((ACK, ACK, EAK, EAK | ACK, 0, SYN if rng.random() < 0.02 else ACK, rng.randrange(16)))
    frame = packet(control, rng.randrange(98, 110), rng.randrange(256), rng.randrange(3), rng.randbytes(rng.randrange(40)))
    link.receive(rng.choice((frame, frame[:rng.randrange(len(frame))], b"\xff\x5a" + rng.randbytes(9))), now)
    if link.state is LinkState.OPEN and rng.random() < 0.2:
      link.send(rng.randbytes(100))
    link.poll(now)
    now += 0.01
    assert len(link._held) <= 4 and len(link._in_flight) <= 4
