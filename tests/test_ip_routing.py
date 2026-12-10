"""IPv4/IPv6 packet routing controls; no TUN, socket or radio."""

import ipaddress
import json
import socket
import struct
from pathlib import Path
import subprocess
import sys

import pytest

from meshticulum.routing import (
    PacketDisposition,
    PacketRouter,
    RouteTable,
    RouteType,
    RoutedPacket,
    TunPacketAdapter,
    decode_packet,
    ip_packet_info,
)
from meshticulum.routing.packet import decrement_hop_limit
from meshticulum.routing.router import RoutingLink
from meshticulum.transport import TransportError


NODE_A = b"a" * 32
NODE_B = b"b" * 32
NODE_C = b"c" * 32
ROOT = Path(__file__).resolve().parents[1]


def ipv6_packet(source, destination, payload=b"hello", hop_limit=64):
    source = ipaddress.IPv6Address(source).packed
    destination = ipaddress.IPv6Address(destination).packed
    return (
        struct.pack("!IHBB", 6 << 28, len(payload), 59, hop_limit)
        + source
        + destination
        + payload
    )


def checksum(value):
    if len(value) % 2:
        value += b"\0"
    total = sum(struct.unpack("!" + "H" * (len(value) // 2), value))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def ipv4_packet(source, destination, payload=b"hello", ttl=64):
    source = ipaddress.IPv4Address(source).packed
    destination = ipaddress.IPv4Address(destination).packed
    total = 20 + len(payload)
    header = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        total,
        1,
        0,
        ttl,
        17,
        0,
        source,
        destination,
    )
    header = header[:10] + struct.pack("!H", checksum(header)) + header[12:]
    return header + payload


def test_routed_packet_round_trip_and_ip_validation():
    packet = RoutedPacket(b"p" * 16, NODE_A, ipv6_packet("fd00::1", "fd00::2"))
    assert decode_packet(packet.encode()) == packet
    assert ip_packet_info(packet.ip_packet).destination == ipaddress.IPv6Address("fd00::2")
    assert decrement_hop_limit(packet.ip_packet)[7] == 63

    malformed = bytearray(packet.ip_packet)
    struct.pack_into("!H", malformed, 4, 999)
    with pytest.raises(TransportError, match="invalid_ipv6_length"):
        RoutedPacket(b"q" * 16, NODE_A, bytes(malformed))


def test_route_table_uses_longest_prefix_and_metric():
    table = RouteTable()
    table.add_route("fd00::/16", "wide", NODE_B, metric=1)
    table.add_route("fd00:1::/32", "narrow", NODE_B, metric=9)
    table.add_route("fd00:1::/32", "preferred", NODE_C, metric=2)
    table.add_local("fd00:1::b")
    assert table.resolve("fd00:1::c").link_id == "preferred"
    assert table.resolve("fd00:2::c").link_id == "wide"
    assert table.resolve("fd00:1::b").kind is RouteType.LOCAL
    assert table.resolve("2001:db8::1") is None


def test_route_table_refuses_equal_cost_ambiguity():
    table = RouteTable()
    table.add_route("fd00::/64", "left", NODE_B, metric=2)
    table.add_route("fd00::/64", "right", NODE_C, metric=2)
    with pytest.raises(TransportError, match="ambiguous_route"):
        table.resolve("fd00::1")


def test_router_refuses_packet_above_selected_path_mtu():
    table = RouteTable()
    table.add_route("fd00::/64", "next", NODE_C, mtu=1280)
    sent = []
    router = PacketRouter(NODE_B, table, deliver=lambda packet: None, clock=lambda: 1)
    router.add_link(RoutingLink("next", NODE_C, sent.append, mtu=1500))
    packet = ipv6_packet("fd00::1", "fd00::2", payload=b"x" * 1260)
    result = router.send(packet)
    assert result.disposition is PacketDisposition.PACKET_TOO_BIG
    assert result.mtu == 1280
    assert not sent


def test_router_requires_route_mtu_to_fit_link_mtu():
    table = RouteTable()
    table.add_route("fd00::/64", "next", NODE_C)
    router = PacketRouter(NODE_B, table, deliver=lambda packet: None, clock=lambda: 1)
    router.add_link(RoutingLink("next", NODE_C, lambda raw: None, mtu=1280))
    with pytest.raises(TransportError, match="route_mtu_exceeds_link_mtu"):
        router.send(ipv6_packet("fd00::1", "fd00::2"))


def test_ipv4_forwarding_repairs_checksum_and_decrements_ttl():
    table = RouteTable()
    table.add_route("10.20.0.0/16", "to-b", NODE_C)
    delivered = []
    sent = []
    router = PacketRouter(
        NODE_B,
        table,
        deliver=delivered.append,
        clock=lambda: 1,
    )
    router.add_link(RoutingLink("from-a", NODE_A, lambda _raw: None))
    router.add_link(RoutingLink("to-b", NODE_C, sent.append))
    source_packet = RoutedPacket(
        b"r" * 16,
        NODE_A,
        ipv4_packet("10.10.0.1", "10.20.0.2", ttl=8),
    )
    result = router.receive("from-a", source_packet.encode())
    assert result.disposition is PacketDisposition.FORWARDED
    forwarded = decode_packet(sent[0]).ip_packet
    assert forwarded[8] == 7
    assert ip_packet_info(forwarded).destination == ipaddress.IPv4Address("10.20.0.2")
    assert not delivered


def test_three_node_route_and_local_delivery():
    a_routes = RouteTable()
    a_routes.add_local("fd00::a")
    a_routes.add_route("fd00::c/128", "a-b", NODE_B)
    b_routes = RouteTable()
    b_routes.add_local("fd00::b")
    b_routes.add_route("fd00::a/128", "b-a", NODE_A)
    b_routes.add_route("fd00::c/128", "b-c", NODE_C)
    c_routes = RouteTable()
    c_routes.add_local("fd00::c")
    c_routes.add_route("fd00::a/128", "c-b", NODE_B)

    delivered = {"a": [], "b": [], "c": []}
    send = {}
    routers = {}
    for node, node_id, table in (
        ("a", NODE_A, a_routes),
        ("b", NODE_B, b_routes),
        ("c", NODE_C, c_routes),
    ):
        routers[node] = PacketRouter(
            node_id,
            table,
            deliver=delivered[node].append,
            clock=lambda: 1,
        )

    routers["a"].add_link(
        RoutingLink("a-b", NODE_B, lambda raw: send["a-b"](raw))
    )
    routers["b"].add_link(
        RoutingLink("b-a", NODE_A, lambda raw: send["b-a"](raw))
    )
    routers["b"].add_link(
        RoutingLink("b-c", NODE_C, lambda raw: send["b-c"](raw))
    )
    routers["c"].add_link(
        RoutingLink("c-b", NODE_B, lambda raw: send["c-b"](raw))
    )
    send.update({
        "a-b": lambda raw: routers["b"].receive("b-a", raw),
        "b-a": lambda raw: routers["a"].receive("a-b", raw),
        "b-c": lambda raw: routers["c"].receive("c-b", raw),
        "c-b": lambda raw: routers["b"].receive("b-c", raw),
    })

    source = ipv6_packet("fd00::a", "fd00::c", payload=b"three nodes")
    result = routers["a"].send(source, packet_id=b"s" * 16)
    assert result.disposition is PacketDisposition.FORWARDED
    assert [packet.ip_packet for packet in delivered["c"]] == [source[:7] + b"\x3f" + source[8:]]
    assert not delivered["b"]


def test_duplicate_hop_limit_same_link_and_no_route_refusals():
    table = RouteTable()
    table.add_route("fd00::/64", "to-peer", NODE_A)
    router = PacketRouter(NODE_B, table, deliver=lambda packet: None, clock=lambda: 1)
    sent = []
    router.add_link(RoutingLink("to-peer", NODE_A, sent.append))
    low_hop = RoutedPacket(
        b"h" * 16,
        NODE_A,
        ipv6_packet("fd00::1", "fd00::2", hop_limit=1),
    )
    assert router.receive("to-peer", low_hop.encode()).disposition is PacketDisposition.SAME_LINK_LOOP

    router = PacketRouter(
        NODE_B,
        RouteTable(),
        deliver=lambda packet: None,
        clock=lambda: 1,
    )
    router.add_link(RoutingLink("from", NODE_A, lambda raw: None))
    no_route = RoutedPacket(
        b"n" * 16,
        NODE_A,
        ipv6_packet("fd00::1", "fd00::2"),
    )
    assert router.receive("from", no_route.encode()).disposition is PacketDisposition.NO_ROUTE

    routes = RouteTable()
    routes.add_route("fd00::2/128", "next", NODE_C)
    router = PacketRouter(NODE_B, routes, deliver=lambda packet: None, clock=lambda: 1)
    sent = []
    router.add_link(RoutingLink("from", NODE_A, lambda raw: None))
    router.add_link(RoutingLink("next", NODE_C, sent.append))
    first = RoutedPacket(b"d" * 16, NODE_A, ipv6_packet("fd00::1", "fd00::2", hop_limit=1))
    assert router.receive("from", first.encode()).disposition is PacketDisposition.HOP_LIMIT
    seen = RoutedPacket(b"z" * 16, NODE_A, ipv6_packet("fd00::1", "fd00::2"))
    assert router.receive("from", seen.encode()).disposition is PacketDisposition.FORWARDED
    assert router.receive("from", seen.encode()).disposition is PacketDisposition.DUPLICATE
    assert len(sent) == 1


def test_local_route_delivers_original_packet():
    table = RouteTable()
    table.add_local("fd00::b")
    delivered = []
    router = PacketRouter(NODE_B, table, deliver=delivered.append, clock=lambda: 1)
    router.add_link(RoutingLink("from", NODE_A, lambda raw: None))
    source = ipv6_packet("fd00::a", "fd00::b", hop_limit=1)
    packet = RoutedPacket(b"l" * 16, NODE_A, source)
    assert router.receive("from", packet.encode()).disposition is PacketDisposition.LOCAL
    assert delivered == [packet]


def test_origin_loop_is_dropped_without_crashing_router():
    routes = RouteTable()
    routes.add_local("fd00::a")
    router = PacketRouter(NODE_A, routes, deliver=lambda packet: None, clock=lambda: 1)
    router.add_link(RoutingLink("peer", NODE_B, lambda raw: None))
    packet = RoutedPacket(
        b"o" * 16,
        NODE_A,
        ipv6_packet("fd00::a", "fd00::b"),
    )
    assert router.receive("peer", packet.encode()).disposition is PacketDisposition.ORIGIN_LOOP


def test_caller_owned_tun_descriptor_reads_and_writes_complete_ip_packets():
    local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    routes = RouteTable()
    routes.add_local("fd00::b")
    with TunPacketAdapter(local.detach()) as adapter:
        router = PacketRouter(
            NODE_B,
            routes,
            deliver=adapter.deliver,
            clock=lambda: 1,
        )
        packet = ipv6_packet("fd00::a", "fd00::b")
        peer.send(packet)
        result = adapter.read_and_route(router)
        assert result.disposition is PacketDisposition.LOCAL
        assert peer.recv(2048) == packet
    peer.close()


def test_three_node_routing_demo_runs_without_hardware():
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples/ip_routing_loopback.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["path"] == ["a", "b", "c"]
    assert value["delivered_hop_limit"] == 63
    assert value["payload"] == "three-node route"


def test_route_next_hop_must_match_registered_link_peer():
    routes = RouteTable()
    routes.add_route("fd00::c/128", "next", NODE_C)
    router = PacketRouter(NODE_A, routes, deliver=lambda packet: None, clock=lambda: 1)
    router.add_link(RoutingLink("next", NODE_B, lambda raw: None))
    with pytest.raises(TransportError, match="route_next_hop_mismatch"):
        router.send(ipv6_packet("fd00::a", "fd00::c"))


def test_duplicate_cache_expires_after_bounded_window():
    now = [10.0]
    routes = RouteTable()
    routes.add_route("fd00::c/128", "next", NODE_C)
    sent = []
    router = PacketRouter(
        NODE_B,
        routes,
        deliver=lambda packet: None,
        clock=lambda: now[0],
        duplicate_ttl=2.0,
    )
    router.add_link(RoutingLink("from", NODE_A, lambda raw: None))
    router.add_link(RoutingLink("next", NODE_C, sent.append))
    packet = RoutedPacket(b"e" * 16, NODE_A, ipv6_packet("fd00::a", "fd00::c"))
    assert router.receive("from", packet.encode()).disposition is PacketDisposition.FORWARDED
    assert router.receive("from", packet.encode()).disposition is PacketDisposition.DUPLICATE
    now[0] += 3.0
    assert router.receive("from", packet.encode()).disposition is PacketDisposition.FORWARDED
    assert len(sent) == 2


def test_ipv4_header_checksum_is_required_and_repaired():
    packet = ipv4_packet("10.0.0.1", "10.0.0.2", ttl=9)
    damaged = packet[:10] + b"\0\0" + packet[12:]
    with pytest.raises(TransportError, match="invalid_ipv4_checksum"):
        ip_packet_info(damaged)
