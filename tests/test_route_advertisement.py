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
    assert value["learned_before_withdrawal"][0]["prefix"] == "fd00::c/128"
