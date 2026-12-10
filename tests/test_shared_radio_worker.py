"""Source controls for one physical radio serving multiple authenticated sessions."""

from collections import deque
from types import SimpleNamespace

from meshticulum.bench.serial_protocol import RawReceive
from meshticulum.bench.shared_worker import SharedRadioMedium
from meshticulum.bench.wire import HEADER


class Channel:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class Physical:
    def __init__(self):
        self.channel = Channel()
        self.identity = "identity"
        self.fenced = False
        self.incoming = deque()
        self.transmits = []
        self.arm_calls = []
        self.disarmed = 0
        self.has_buffered_activity = False
        self.journal = None
        self.authorize = None
        self.deadline = None
        self.profile = None

    def arm(self, **value):
        self.arm_calls.append(value)
        self.journal = value["journal"]
        self.authorize = value["authorize"]
        self.deadline = value["authority_deadline"]
        self.profile = value["profile"]

    def transmit(self, packet):
        self.transmits.append((self.journal, packet))
        return "sent"

    def receive(self, timeout):
        return self.incoming.popleft() if self.incoming else None

    def disarm(self):
        self.disarmed += 1


def profile():
    return SimpleNamespace(encode=lambda *, board_id: b"profile")


def packet(session_id, byte):
    body = bytes([byte])
    return (
        HEADER.pack(b"MT", 1, 1, 0, session_id, 1, len(body))
        + body
    )


def test_shared_medium_demultiplexes_receive_and_switches_journals():
    physical = Physical()
    medium = SharedRadioMedium(physical)
    a_id, b_id = b"a" * 16, b"b" * 16
    journal_a = SimpleNamespace(name="a")
    journal_b = SimpleNamespace(name="b")
    auth_a = lambda: True
    auth_b = lambda: True
    current = profile()
    a = medium.attach(
        session_id=a_id,
        journal=journal_a,
        profile=current,
        authorize=auth_a,
        deadline=20,
    )
    b = medium.attach(
        session_id=b_id,
        journal=journal_b,
        profile=current,
        authorize=auth_b,
        deadline=30,
    )
    medium.activate(
        profile=current,
        context_digest=b"c" * 32,
        journal=journal_a,
        authorize=lambda: True,
        deadline=20,
    )

    physical.incoming.append((0.0, RawReceive(0, 0, packet(b_id, 2))))
    physical.incoming.append((0.0, RawReceive(0, 0, packet(a_id, 1))))

    assert a.receive(0) is None
    assert b.receive(0)[1].packet == packet(b_id, 2)
    assert a.receive(0)[1].packet == packet(a_id, 1)
    assert medium.snapshot()["sessions"] == 2
    assert medium.snapshot()["activated"] is True
    physical.has_buffered_activity = True
    assert a.has_buffered_activity is True
    physical.has_buffered_activity = False

    assert a.transmit(b"one") == "sent"
    assert b.transmit(b"two") == "sent"
    assert physical.transmits == [(journal_a, b"one"), (journal_b, b"two")]

    medium.close()
    assert physical.disarmed == 1


def test_shared_medium_refuses_unknown_session_and_keeps_queue_bounded():
    physical = Physical()
    medium = SharedRadioMedium(physical)
    profile_value = profile()
    a_id = b"a" * 16
    a = medium.attach(
        session_id=a_id,
        journal=object(),
        profile=profile_value,
        authorize=lambda: True,
        deadline=20,
    )
    medium.activate(
        profile=profile_value,
        context_digest=b"c" * 32,
        journal=a.journal,
        authorize=lambda: True,
        deadline=20,
    )
    physical.incoming.append((0.0, RawReceive(0, 0, packet(b"z" * 16, 1))))
    assert a.receive(0) is None
    assert medium.snapshot()["unknown_packets"] == 1
    medium.close()


def test_shared_medium_bounds_one_session_queue():
    physical = Physical()
    medium = SharedRadioMedium(physical)
    current = profile()
    a_id, b_id = b"a" * 16, b"b" * 16
    a = medium.attach(
        session_id=a_id,
        journal=object(),
        profile=current,
        authorize=lambda: True,
        deadline=20,
    )
    b = medium.attach(
        session_id=b_id,
        journal=object(),
        profile=current,
        authorize=lambda: True,
        deadline=20,
    )
    medium.activate(
        profile=current,
        context_digest=b"c" * 32,
        journal=a.journal,
        authorize=lambda: True,
        deadline=20,
    )

    for byte in range(33):
        physical.incoming.append(
            (0.0, RawReceive(0, 0, packet(b_id, byte)))
        )
        assert a.receive(0) is None

    snapshot = medium.snapshot()
    assert snapshot["buffered"][b_id.hex()] == 32
    assert snapshot["dropped_packets"] == 1
    assert b.receive(0)[1].packet == packet(b_id, 0)
    medium.close()


def test_shared_medium_stays_live_until_last_session_deadline():
    physical = Physical()
    medium = SharedRadioMedium(physical)
    current = profile()
    first = medium.attach(
        session_id=b"a" * 16,
        journal=object(),
        profile=current,
        authorize=lambda: True,
        deadline=10,
    )
    medium.attach(
        session_id=b"b" * 16,
        journal=object(),
        profile=current,
        authorize=lambda: True,
        deadline=20,
    )
    medium.activate(
        profile=current,
        context_digest=b"c" * 32,
        journal=first.journal,
        authorize=lambda: True,
        deadline=10,
    )

    physical.channel.now = 15
    assert physical.authorize() is True
    physical.channel.now = 21
    assert physical.authorize() is False
    medium.close()
