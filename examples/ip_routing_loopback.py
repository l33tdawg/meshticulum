#!/usr/bin/env python3
"""Route one IPv6 packet A -> B -> C without opening a TUN or radio."""

import ipaddress
import json
import struct

from meshticulum.routing import PacketRouter, RouteTable
from meshticulum.routing.router import RoutingLink


NODE_A = bytes.fromhex("11" * 32)
NODE_B = bytes.fromhex("22" * 32)
NODE_C = bytes.fromhex("33" * 32)


def ipv6_packet(source, destination, payload):
    return (
        struct.pack("!IHBB", 6 << 28, len(payload), 59, 64)
        + ipaddress.IPv6Address(source).packed
        + ipaddress.IPv6Address(destination).packed
        + payload
    )


def main():
    tables = {"a": RouteTable(), "b": RouteTable(), "c": RouteTable()}
    tables["a"].add_local("fd00::a")
    tables["a"].add_route("fd00::c/128", "a-b", NODE_B)
    tables["b"].add_local("fd00::b")
    tables["b"].add_route("fd00::a/128", "b-a", NODE_A)
    tables["b"].add_route("fd00::c/128", "b-c", NODE_C)
    tables["c"].add_local("fd00::c")
    tables["c"].add_route("fd00::a/128", "c-b", NODE_B)

    delivered = {"a": [], "b": [], "c": []}
    routers = {
        "a": PacketRouter(NODE_A, tables["a"], deliver=delivered["a"].append),
        "b": PacketRouter(NODE_B, tables["b"], deliver=delivered["b"].append),
        "c": PacketRouter(NODE_C, tables["c"], deliver=delivered["c"].append),
    }
    send = {}
    routers["a"].add_link(RoutingLink("a-b", NODE_B, lambda raw: send["a-b"](raw)))
    routers["b"].add_link(RoutingLink("b-a", NODE_A, lambda raw: send["b-a"](raw)))
    routers["b"].add_link(RoutingLink("b-c", NODE_C, lambda raw: send["b-c"](raw)))
    routers["c"].add_link(RoutingLink("c-b", NODE_B, lambda raw: send["c-b"](raw)))
    send.update({
        "a-b": lambda raw: routers["b"].receive("b-a", raw),
        "b-a": lambda raw: routers["a"].receive("a-b", raw),
        "b-c": lambda raw: routers["c"].receive("c-b", raw),
        "c-b": lambda raw: routers["b"].receive("b-c", raw),
    })

    packet_id = bytes.fromhex("44" * 16)
    result = routers["a"].send(
        ipv6_packet("fd00::a", "fd00::c", b"three-node route"),
        packet_id=packet_id,
    )
    assert result.disposition.value == "forwarded"
    assert len(delivered["c"]) == 1 and not delivered["b"]
    packet = delivered["c"][0]
    print(json.dumps({
        "source": "fd00::a",
        "destination": "fd00::c",
        "path": ["a", "b", "c"],
        "packet_id": packet.packet_id.hex(),
        "payload": packet.ip_packet[40:].decode("ascii"),
        "delivered_hop_limit": packet.ip_packet[7],
        "counters": {
            unit: router.snapshot()["counters"]
            for unit, router in routers.items()
        },
    }, sort_keys=True))


if __name__ == "__main__":
    main()
