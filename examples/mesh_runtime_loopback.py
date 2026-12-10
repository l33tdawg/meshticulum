#!/usr/bin/env python3
"""Exercise dynamic A-B-C IPv4/IPv6 routing, withdrawal and reconnect."""

import json

from meshticulum.routing import (
    FabricPacketLink,
    MeshRouteRuntime,
    PacketRouter,
    RouteAdvertisementLink,
    RouteTable,
    echo_reply,
    echo_request,
    ip_packet_info,
    parse_echo,
)


NODE_A = b"a" * 32
NODE_B = b"b" * 32
NODE_C = b"c" * 32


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


class Node:
    def __init__(self, node_id, addresses, now, on_delivery):
        table = RouteTable()
        for address in addresses:
            table.add_local(address)
        self.received = []
        self.router = PacketRouter(
            node_id,
            table,
            deliver=lambda packet: (
                self.received.append(packet),
                on_delivery(packet),
            ),
            clock=lambda: now[0],
        )
        self.runtime = MeshRouteRuntime(
            self.router,
            dynamic_routes=True,
            advertisement_seconds=1,
            hold_seconds=4,
            clock_ms=lambda: int(now[0] * 1000),
            clock=lambda: now[0],
        )


def pair():
    left, right = Channel(), Channel()
    left.peer, right.peer = right, left
    return left, right


def connect(left, right, left_id, right_id, *, left_mtu=1500, right_mtu=1500):
    data_left, data_right = pair()
    route_left, route_right = pair()
    packet_left = FabricPacketLink(
        left.router,
        data_left,
        link_id=left_id,
        peer=right.router.node_id,
        mtu=left_mtu,
    )
    packet_right = FabricPacketLink(
        right.router,
        data_right,
        link_id=right_id,
        peer=left.router.node_id,
        mtu=right_mtu,
    )
    advertisement_left = RouteAdvertisementLink(
        route_left,
        left.runtime.learner,
        link_id=left_id,
        peer=right.router.node_id,
        mtu=left_mtu,
    )
    advertisement_right = RouteAdvertisementLink(
        route_right,
        right.runtime.learner,
        link_id=right_id,
        peer=left.router.node_id,
        mtu=right_mtu,
    )
    left.runtime.add_peer(packet_left, advertisement_left)
    right.runtime.add_peer(packet_right, advertisement_right)


def converge(now, nodes, ticks):
    for _ in range(ticks):
        now[0] += 1
        for node in nodes:
            node.runtime.tick()


def family_result(now, a, b, c, source, destination, identifier, packet_id):
    before = a.router.routes.resolve(destination)
    c.received.clear()
    a.received.clear()
    a.router.send(
        echo_request(
            source,
            destination,
            identifier=identifier,
            sequence=1,
            payload=b"mesh-runtime",
        ),
        packet_id=packet_id,
    )
    b.runtime.tick()
    c.runtime.tick()
    request_hop_limit = ip_packet_info(c.received[0].ip_packet).hop_limit
    b.runtime.tick()
    a.runtime.tick()
    reply = parse_echo(a.received[0].ip_packet)
    return {
        "route_prefix": str(before.prefix),
        "next_hop": before.next_hop.hex(),
        "path_mtu": before.mtu,
        "request_hop_limit_at_c": request_hop_limit,
        "reply": not reply.request,
        "reply_hop_limit_at_a": ip_packet_info(a.received[0].ip_packet).hop_limit,
        "payload": reply.payload.decode("ascii"),
    }


def main():
    now = [1.0]

    def ignore(packet):
        return None

    a = Node(NODE_A, ("fd00::a", "10.44.0.1"), now, ignore)

    def reply(packet):
        c.router.send(echo_reply(packet.ip_packet))

    b = Node(NODE_B, ("fd00::b", "10.44.0.2"), now, ignore)
    c = Node(NODE_C, ("fd00::c", "10.44.0.3"), now, reply)
    connect(a, b, "a-b", "b-a")
    connect(b, c, "b-c", "c-b", left_mtu=1280, right_mtu=1280)
    nodes = (a, b, c)
    converge(now, nodes, 6)

    ipv4 = family_result(
        now,
        a,
        b,
        c,
        "10.44.0.1",
        "10.44.0.3",
        11,
        b"4" * 16,
    )
    ipv6 = family_result(
        now,
        a,
        b,
        c,
        "fd00::a",
        "fd00::c",
        12,
        b"6" * 16,
    )

    b.runtime.remove_peer("b-c")
    c.runtime.remove_peer("c-b")
    converge(now, nodes, 2)
    withdrawn = a.router.routes.resolve("fd00::c") is None

    connect(b, c, "b-c-2", "c-b-2", left_mtu=1280, right_mtu=1280)
    converge(now, nodes, 6)
    restored = (
        b.router.routes.resolve("fd00::c").link_id == "b-c-2"
        and c.router.routes.resolve("fd00::a").link_id == "c-b-2"
    )
    print(json.dumps({
        "schema": "meshticulum.mesh-runtime-loopback.v1",
        "path": ["a", "b", "c"],
        "ipv4": ipv4,
        "ipv6": ipv6,
        "withdrawn": withdrawn,
        "reconnect_restored": restored,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
