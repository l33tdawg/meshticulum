"""Bounded IP forwarding between explicitly authenticated point-to-point links."""

from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
import secrets
import time

from meshticulum.transport.errors import require

from .packet import (
    MAX_IP_PACKET_BYTES,
    MAX_ROUTED_PACKET_BYTES,
    RoutedPacket,
    decode_packet,
    decrement_hop_limit,
    ip_packet_info,
)
from .routes import RouteTable, RouteType


class PacketDisposition(str, Enum):
    LOCAL = "local"
    FORWARDED = "forwarded"
    NO_ROUTE = "no_route"
    HOP_LIMIT = "hop_limit"
    DUPLICATE = "duplicate"
    SAME_LINK_LOOP = "same_link_loop"
    ORIGIN_LOOP = "origin_loop"
    PACKET_TOO_BIG = "packet_too_big"


@dataclass(frozen=True, slots=True)
class RoutingResult:
    disposition: PacketDisposition
    packet_id: str
    route: str | None = None
    link_id: str | None = None
    mtu: int | None = None


@dataclass(frozen=True, slots=True)
class RoutingLink:
    link_id: str
    peer: bytes
    send: object
    mtu: int = MAX_IP_PACKET_BYTES

    def __post_init__(self):
        require(type(self.link_id) is str and self.link_id.isascii(), "invalid_routing_link")
        require(type(self.peer) is bytes and len(self.peer) == 32, "invalid_routing_peer")
        require(callable(self.send), "invalid_routing_send")
        require(type(self.mtu) is int and 1280 <= self.mtu <= MAX_IP_PACKET_BYTES,
                "invalid_routing_link_mtu")


class PacketRouter:
    def __init__(
        self,
        node_id,
        routes,
        *,
        deliver,
        max_packet_bytes=MAX_ROUTED_PACKET_BYTES,
        duplicate_window=4096,
        duplicate_ttl=60.0,
        clock=time.monotonic,
    ):
        require(type(node_id) is bytes and len(node_id) == 32, "invalid_route_node_id")
        require(type(routes) is RouteTable, "invalid_route_table")
        require(callable(deliver), "invalid_local_delivery")
        require(
            type(max_packet_bytes) is int
            and 58 < max_packet_bytes <= MAX_ROUTED_PACKET_BYTES,
            "invalid_routed_packet_limit",
        )
        require(
            type(duplicate_window) is int and 8 <= duplicate_window <= 65536,
            "invalid_duplicate_window",
        )
        require(
            type(duplicate_ttl) in (int, float) and 0 < duplicate_ttl <= 600,
            "invalid_duplicate_ttl",
        )
        require(callable(clock), "invalid_route_clock")
        self.node_id = node_id
        self.routes = routes
        self.deliver = deliver
        self.max_packet_bytes = max_packet_bytes
        self.duplicate_window = duplicate_window
        self.duplicate_ttl = duplicate_ttl
        self.clock = clock
        self.links = {}
        self._duplicates = OrderedDict()
        self.counters = {kind.value: 0 for kind in PacketDisposition}

    def add_link(self, link):
        require(type(link) is RoutingLink, "invalid_routing_link")
        require(link.link_id not in self.links, "duplicate_routing_link")
        self.links[link.link_id] = link

    def remove_link(self, link_id):
        require(link_id in self.links, "unknown_routing_link")
        del self.links[link_id]

    def send(self, ip_packet, *, packet_id=None):
        info = ip_packet_info(ip_packet)
        require(len(ip_packet) + 58 <= self.max_packet_bytes, "routed_ip_packet_too_large")
        packet = RoutedPacket(
            secrets.token_bytes(16) if packet_id is None else packet_id,
            self.node_id,
            ip_packet,
        )
        route = self.routes.resolve(info.destination)
        if route is None:
            return self._result(PacketDisposition.NO_ROUTE, packet)
        if len(ip_packet) > route.mtu:
            return self._result(PacketDisposition.PACKET_TOO_BIG, packet, route)
        if route.kind is RouteType.LOCAL:
            self.deliver(packet)
            return self._result(PacketDisposition.LOCAL, packet, route)
        link = self.links.get(route.link_id)
        require(link is not None, "route_link_missing")
        require(link.peer == route.next_hop, "route_next_hop_mismatch")
        require(route.mtu <= link.mtu, "route_mtu_exceeds_link_mtu")
        link.send(packet.encode())
        return self._result(PacketDisposition.FORWARDED, packet, route)

    def receive(self, link_id, raw):
        link = self.links.get(link_id)
        require(link is not None, "unknown_routing_link")
        require(len(raw) + 0 <= self.max_packet_bytes, "routed_ip_packet_too_large")
        packet = decode_packet(raw)
        if packet.origin == self.node_id:
            return self._result(PacketDisposition.ORIGIN_LOOP, packet)
        if self._duplicate(packet):
            return self._result(PacketDisposition.DUPLICATE, packet)
        info = ip_packet_info(packet.ip_packet)
        route = self.routes.resolve(info.destination)
        if route is None:
            return self._result(PacketDisposition.NO_ROUTE, packet)
        if route.kind is RouteType.LOCAL:
            if len(packet.ip_packet) > route.mtu:
                return self._result(PacketDisposition.PACKET_TOO_BIG, packet, route)
            self.deliver(packet)
            return self._result(PacketDisposition.LOCAL, packet, route)
        if route.link_id == link_id:
            return self._result(PacketDisposition.SAME_LINK_LOOP, packet, route)
        if len(packet.ip_packet) > route.mtu:
            return self._result(PacketDisposition.PACKET_TOO_BIG, packet, route)
        forwarded_ip = decrement_hop_limit(packet.ip_packet)
        if forwarded_ip is None:
            return self._result(PacketDisposition.HOP_LIMIT, packet, route)
        forwarded = RoutedPacket(packet.packet_id, packet.origin, forwarded_ip)
        link = self.links.get(route.link_id)
        require(link is not None, "route_link_missing")
        require(link.peer == route.next_hop, "route_next_hop_mismatch")
        require(route.mtu <= link.mtu, "route_mtu_exceeds_link_mtu")
        link.send(forwarded.encode())
        return self._result(PacketDisposition.FORWARDED, forwarded, route)

    def _duplicate(self, packet):
        now = self.clock()
        require(type(now) in (int, float) and now >= 0, "invalid_route_clock_value")
        expired = [
            key for key, expiry in self._duplicates.items()
            if expiry <= now
        ]
        for key in expired:
            del self._duplicates[key]
        key = (packet.origin, packet.packet_id)
        if key in self._duplicates:
            return True
        self._duplicates[key] = now + self.duplicate_ttl
        while len(self._duplicates) > self.duplicate_window:
            self._duplicates.popitem(last=False)
        return False

    def _result(self, disposition, packet, route=None):
        self.counters[disposition.value] += 1
        return RoutingResult(
            disposition,
            packet.packet_id.hex(),
            None if route is None else str(route.prefix),
            None if route is None else route.link_id,
            None if route is None else route.mtu,
        )

    def snapshot(self):
        return {
            "node_id": self.node_id.hex(),
            "links": sorted(self.links),
            "routes": self.routes.snapshot(),
            "duplicates": len(self._duplicates),
            "counters": dict(self.counters),
        }
