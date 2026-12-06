"""Multi-peer route runtime: authenticated links, forwarding and recovery."""

import ipaddress
import json
from pathlib import Path
import subprocess
import sys

import pytest

from meshticulum.routing import (
    FabricPacketLink,
    MeshRouteRuntime,
    PacketRouter,
    RouteAdvertisementLink,
    RouteTable,
    RoutedPacket,
    echo_reply,
    echo_request,
    ip_packet_info,
    parse_echo,
)


NODE_A = b"a" * 32
NODE_B = b"b" * 32
NODE_C = b"c" * 32
ROOT = Path(__file__).resolve().parents[1]


class Channel:
    ready = True

    def __init__(self):
        self.peer = None
        self.pending = bytearray()

    @property
    def buffered_receive_bytes(self):
        return len(self.pending)

    def send(self, data):
        self.peer.pending.extend(data)

    def recv(self):
        value = bytes(self.pending)
        self.pending.clear()
        return value


class Endpoint:
    def __init__(self, node_id, addresses, deliver, clock):
        table = RouteTable()
        for address in addresses:
            table.add_local(address)
        self.delivered = []
        self.router = PacketRouter(
            node_id,
            table,
            deliver=lambda packet: (
                self.delivered.append(packet),
                deliver(packet),
            ),
            clock=clock,
        )
        self.runtime = MeshRouteRuntime(
            self.router,
            dynamic_routes=True,
            advertisement_seconds=1,
            hold_seconds=4,
            clock_ms=lambda: int(clock() * 1000),
            clock=clock,
        )


def channels():
    left = Channel()
    right = Channel()
    left.peer = right
    right.peer = left
    return left, right


def bind(left, right, left_id, right_id):
    data_left, data_right = channels()
    control_left, control_right = channels()
    packet_left = FabricPacketLink(
        left.router,
        data_left,
        link_id=left_id,
        peer=right.router.node_id,
    )
    packet_right = FabricPacketLink(
        right.router,
        data_right,
        link_id=right_id,
        peer=left.router.node_id,
    )
    advertisement_left = RouteAdvertisementLink(
        control_left,
        left.runtime.learner,
        link_id=left_id,
        peer=right.router.node_id,
    )
    advertisement_right = RouteAdvertisementLink(
        control_right,
        right.runtime.learner,
        link_id=right_id,
        peer=left.router.node_id,
    )
    left.runtime.add_peer(packet_left, advertisement_left)
    right.runtime.add_peer(packet_right, advertisement_right)
    return {
        "data_left": data_left,
        "data_right": data_right,
        "control_left": control_left,
        "control_right": control_right,
    }


def converge(now, runtimes, ticks=6):
    for _ in range(ticks):
        now[0] += 1
        for runtime in runtimes:
            runtime.tick()


def topology():
    now = [1.0]

    def clock():
        return now[0]

    a = Endpoint(NODE_A, ("fd00::a", "10.44.0.1"), lambda packet: None, clock)

    def receive_c(packet):
        c.router.send(echo_reply(packet.ip_packet), packet_id=b"r" * 16)

    b = Endpoint(NODE_B, ("fd00::b", "10.44.0.2"), lambda packet: None, clock)
    c = Endpoint(NODE_C, ("fd00::c", "10.44.0.3"), receive_c, clock)
    bind(a, b, "a-b", "b-a")
    bind(b, c, "b-c", "c-b")
    return now, a, b, c


@pytest.mark.parametrize(
    ("source", "destination"),
    [
        ("10.44.0.1", "10.44.0.3"),
        ("fd00::a", "fd00::c"),
    ],
)
def test_multi_peer_dynamic_routes_forward_echo_both_directions(source, destination):
    now, a, b, c = topology()
    converge(now, (a.runtime, b.runtime, c.runtime))

    assert a.router.routes.resolve(destination).link_id == "a-b"
    assert b.router.routes.resolve(destination).link_id == "b-c"
    assert c.router.routes.resolve(source).link_id == "c-b"

    request = echo_request(
        source,
        destination,
        identifier=7,
        sequence=1,
        payload=b"multi-peer",
    )
    assert a.router.send(request, packet_id=b"q" * 16).link_id == "a-b"

    b.runtime.tick()
    c.runtime.tick()
    assert len(c.delivered) == 1
    assert ip_packet_info(c.delivered[0].ip_packet).hop_limit == 63
    assert parse_echo(c.delivered[0].ip_packet).payload == b"multi-peer"

    b.runtime.tick()
    a.runtime.tick()
    assert len(a.delivered) == 1
    reply = parse_echo(a.delivered[0].ip_packet)
    assert reply.request is False
    assert reply.source == ipaddress.ip_address(destination)
    assert reply.destination == ipaddress.ip_address(source)
    assert ip_packet_info(a.delivered[0].ip_packet).hop_limit == 63
    assert not b.delivered


def test_multi_peer_route_withdrawal_and_reconnect_restore_forwarding():
    now, a, b, c = topology()
    converge(now, (a.runtime, b.runtime, c.runtime))
    assert a.router.routes.resolve("fd00::c") is not None

    b.runtime.remove_peer("b-c")
    c.runtime.remove_peer("c-b")
    converge(now, (a.runtime, b.runtime, c.runtime), ticks=2)
    assert a.router.routes.resolve("fd00::c") is None
    assert b.router.routes.resolve("fd00::c") is None

    bind(b, c, "b-c-2", "c-b-2")
    converge(now, (a.runtime, b.runtime, c.runtime))
    assert a.router.routes.resolve("fd00::c").link_id == "a-b"
    assert b.router.routes.resolve("fd00::c").link_id == "b-c-2"
    assert c.router.routes.resolve("fd00::a").link_id == "c-b-2"

    packet = RoutedPacket(
        b"z" * 16,
        NODE_A,
        echo_request(
            "fd00::a",
            "fd00::c",
            identifier=9,
            sequence=2,
        ),
    )
    assert b.router.receive("b-a", packet.encode()).link_id == "b-c-2"


def test_mesh_runtime_loopback_runs_ipv4_ipv6_and_recovery():
    result = subprocess.run(
        [sys.executable, "examples/mesh_runtime_loopback.py"],
        cwd=ROOT,
        env={"PYTHONPATH": f"{ROOT / 'src'}:{ROOT / 'examples'}"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["path"] == ["a", "b", "c"]
    assert value["ipv4"]["route_prefix"] == "10.44.0.3/32"
    assert value["ipv6"]["route_prefix"] == "fd00::c/128"
    assert value["ipv4"]["path_mtu"] == 1280
    assert value["ipv6"]["path_mtu"] == 1280
    assert value["ipv4"]["request_hop_limit_at_c"] == 63
    assert value["ipv6"]["request_hop_limit_at_c"] == 63
    assert value["withdrawn"] is True
    assert value["reconnect_restored"] is True
