"""Bounded route advertisement, learning, replacement and expiry controls."""

import ipaddress
import json
from pathlib import Path
import subprocess
import sys

import pytest

from meshticulum.routing import (
    AdvertisedRoute,
    RouteAdvertisement,
    RouteAdvertisementLink,
    RouteAdvertisementStream,
    RouteAdvertiser,
    RouteLearner,
    RouteTable,
)
from meshticulum.transport import TransportError


NODE_A = b"a" * 32
NODE_B = b"b" * 32
NODE_C = b"c" * 32
ROOT = Path(__file__).resolve().parents[1]


def advertisement(sequence=1, *, routes=None, hold_ms=30000):
    return RouteAdvertisement(
        NODE_C,
        sequence,
        hold_ms,
        tuple(routes or (
            AdvertisedRoute(ipaddress.ip_network("fd00:c::/48"), 2),
            AdvertisedRoute(ipaddress.ip_network("10.30.0.0/16"), 3),
        )),
    )


def test_route_advertisement_round_trip_and_strict_refusal():
    value = advertisement()
    assert RouteAdvertisement.decode(value.encode()) == value
    damaged = bytearray(value.encode())
    damaged[0] ^= 1
    with pytest.raises(TransportError, match="invalid_route_advertisement"):
        RouteAdvertisement.decode(bytes(damaged))
    with pytest.raises(TransportError, match="duplicate_advertised_route"):
        RouteAdvertisement(NODE_C, 1, 30000, (
            AdvertisedRoute(ipaddress.ip_network("fd00::/64")),
            AdvertisedRoute(ipaddress.ip_network("fd00::/64")),
        ))


def test_route_advertisement_v1_remains_readable_with_default_mtu():
    value = RouteAdvertisement(
        NODE_C,
        7,
        30000,
        (AdvertisedRoute(ipaddress.ip_network("fd00:c::/48"), 2),),
        version=1,
    )
    decoded = RouteAdvertisement.decode(value.encode())
    assert decoded == value
    assert decoded.version == 1
    assert decoded.routes[0].mtu == 1500


def test_route_learner_clamps_and_re_advertises_path_mtu():
    table = RouteTable()
    learner = RouteLearner(table, clock_ms=lambda: 1000)
    learner.accept(
        RouteAdvertisement(
            NODE_C,
            1,
            30000,
            (AdvertisedRoute(
                ipaddress.ip_network("fd00:c::/48"),
                metric=1,
                mtu=1500,
            ),),
        ),
        link_id="b-c",
        next_hop=NODE_C,
        link_mtu=1280,
    )
    entry = table.resolve("fd00:c::1")
    assert entry.mtu == 1280
    advertiser = RouteAdvertiser(NODE_B, table, learner)
    forwarded = advertiser.advertisement(
        link_id="b-a",
        peer=NODE_A,
        hold_ms=30000,
    )
    route = next(row for row in forwarded.routes if str(row.prefix) == "fd00:c::/48")
    assert route.mtu == 1280
    assert forwarded.version == 2


def test_route_learner_replaces_stale_prefix_and_withdraws():
    now = [1000]
    table = RouteTable()
    learner = RouteLearner(table, clock_ms=lambda: now[0])
    learner.accept(advertisement(), link_id="b-c", next_hop=NODE_C)
    assert table.resolve("fd00:c::1").link_id == "b-c"

    changed = advertisement(2, routes=(
        AdvertisedRoute(ipaddress.ip_network("fd00:c::/48"), 1),
    ))
    learner.accept(changed, link_id="b-c", next_hop=NODE_C)
    assert table.resolve("10.30.0.1") is None
    assert table.resolve("fd00:c::1").metric == 1
    assert learner.withdraw(link_id="b-c", next_hop=NODE_C) == 1
    assert table.resolve("fd00:c::1") is None


def test_route_learner_refuses_stale_and_mismatched_peer():
    table = RouteTable()
    learner = RouteLearner(table, clock_ms=lambda: 1000)
    learner.accept(advertisement(4), link_id="b-c", next_hop=NODE_C)
    with pytest.raises(TransportError, match="stale_route_advertisement"):
        learner.accept(advertisement(4), link_id="b-c", next_hop=NODE_C)
    with pytest.raises(TransportError, match="route_advertisement_peer_mismatch"):
        learner.accept(advertisement(5), link_id="b-c", next_hop=NODE_B)


def test_route_learner_expires_without_removing_a_replacement():
    now = [1000]
    table = RouteTable()
    learner = RouteLearner(table, clock_ms=lambda: now[0])
    learner.accept(advertisement(1, hold_ms=1000), link_id="b-c", next_hop=NODE_C)
    table.replace_route("fd00:c::/48", "b-a", NODE_A, metric=0)
    now[0] = 2000
    assert learner.expire() == 1
    assert table.resolve("fd00:c::1").link_id == "b-a"


def test_route_learner_never_replaces_operator_pinned_route():
    table = RouteTable()
    table.add_route("fd00:c::/48", "operator", NODE_A, metric=0)
    learner = RouteLearner(table, clock_ms=lambda: 1000)
    installed = learner.accept(
        advertisement(1),
        link_id="b-c",
        next_hop=NODE_C,
    )
    assert installed == 1
    assert table.resolve("fd00:c::1").link_id == "operator"
    assert table.resolve("10.30.0.1").link_id == "b-c"


def test_route_advertiser_applies_split_horizon_and_metric():
    table = RouteTable()
    table.add_local("fd00::b")
    table.add_route("fd00::a/128", "b-a", NODE_A, metric=2)
    learner = RouteLearner(table, clock_ms=lambda: 1000)
    learner.accept(
        RouteAdvertisement(
            NODE_C,
            1,
            30000,
            (AdvertisedRoute(ipaddress.ip_network("fd00::c/128"), 4),),
        ),
        link_id="b-c",
        next_hop=NODE_C,
    )
    advertiser = RouteAdvertiser(NODE_B, table, learner)
    value = advertiser.advertisement(
        link_id="b-a",
        peer=NODE_A,
        hold_ms=30000,
    )
    metrics = {str(route.prefix): route.metric for route in value.routes}
    assert metrics == {
        "fd00::b/128": 0,
        "fd00::c/128": 5,
    }
    assert value.sequence == 1
    assert value.version == 1
    withdrawal = advertiser.withdrawal(hold_ms=30000)
    assert withdrawal.sequence == 2 and withdrawal.routes == ()


def test_route_advertisement_stream_accepts_split_order_preserving_frames():
    stream = RouteAdvertisementStream()
    first = advertisement(1)
    second = advertisement(2)
    encoded = stream.encode(first) + stream.encode(second)
    assert stream.feed(encoded[:7]) == ()
    decoded = (
        *stream.feed(encoded[7:19]),
        *stream.feed(encoded[19:]),
    )
    assert list(decoded) == [first, second]
    stream.assert_closed()


def test_route_advertisement_link_sends_and_learns_exact_peer_routes():
    class Channel:
        ready = True

        def __init__(self):
            self.sent = []
            self.pending = bytearray()

        @property
        def buffered_receive_bytes(self):
            return len(self.pending)

        def send(self, data):
            self.sent.append(data)

        def recv(self):
            value = bytes(self.pending)
            self.pending.clear()
            return value

    table = RouteTable()
    learner = RouteLearner(table, clock_ms=lambda: 1000)
    channel = Channel()
    link = RouteAdvertisementLink(
        channel,
        learner,
        link_id="b-c",
        peer=NODE_C,
    )
    link.send(advertisement(1))
    assert len(channel.sent) == 1
    channel.pending.extend(channel.sent[0])
    assert link.drain() == len(channel.sent[0])
    assert link.received_advertisements == 1
    assert link.installed_routes == 2
    assert table.resolve("fd00:c::1").link_id == "b-c"
    link.assert_closed()


def test_route_advertisement_loopback_propagates_and_withdraws():
    result = subprocess.run(
        [sys.executable, "examples/route_advertisement_loopback.py"],
        cwd=ROOT,
        env={"PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["ping_reply_bytes"] == 14
    assert value["withdrawn"] is True
    learned = {
        row["prefix"]: row["metric"]
        for row in value["learned_before_withdrawal"]
    }
    assert learned == {
        "fd00::b/128": 0,
        "fd00::c/128": 1,
    }
