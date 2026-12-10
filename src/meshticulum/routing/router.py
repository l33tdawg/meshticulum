"""Bounded IP forwarding between explicitly authenticated point-to-point links."""

from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
import secrets
import time

from meshticulum.transport.errors import require

from .icmp import fragmentation_needed, packet_too_big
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
        icmp_error_interval=0.1,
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
        require(
            type(icmp_error_interval) in (int, float)
            and 0 <= icmp_error_interval <= 60,
            "invalid_icmp_error_interval",
        )
        require(callable(clock), "invalid_route_clock")
        self.node_id = node_id
        self.routes = routes
        self.deliver = deliver
        self.max_packet_bytes = max_packet_bytes
        self.duplicate_window = duplicate_window
        self.duplicate_ttl = duplicate_ttl
        self.icmp_error_interval = float(icmp_error_interval)
        self.clock = clock
        self.links = {}
        self._duplicates = OrderedDict()
        self._last_icmp_error = OrderedDict()
        self._icmp_error_counts = OrderedDict()
        self.icmp_errors_sent = 0
        self.icmp_errors_suppressed = 0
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
        if len(packet.ip_packet) > link.mtu:
            route = self.routes.resolve(info.destination)
            self._emit_mtu_error(packet, link, link.mtu)
            return self._result(
                PacketDisposition.PACKET_TOO_BIG,
                packet,
                route,
                mtu=link.mtu,
            )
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
            self._emit_mtu_error(packet, link, route.mtu)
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

    def _emit_mtu_error(self, packet, ingress_link, mtu):
        info = ip_packet_info(packet.ip_packet)
        if not self._mtu_error_allowed(info, packet.ip_packet):
            self.icmp_errors_suppressed += 1
            return False
        source_route = self.routes.resolve(info.source)
        if source_route is None or source_route.kind is not RouteType.LINK:
            self.icmp_errors_suppressed += 1
            return False
        local_addresses = self.routes.local_addresses(info.version)
        if not local_addresses:
            self.icmp_errors_suppressed += 1
            return False
        now = self.clock()
        key = str(info.source)
        previous = self._last_icmp_error.get(key)
        if previous is not None and now - previous < self.icmp_error_interval:
            self.icmp_errors_suppressed += 1
            return False
        limit = min(ingress_link.mtu, source_route.mtu)
        source = local_addresses[0]
        if info.version == 4:
            error_packet = fragmentation_needed(
                source,
                info.source,
                mtu=mtu,
                invoking_packet=packet.ip_packet,
                max_packet_bytes=limit,
            )
        else:
            error_packet = packet_too_big(
                source,
                info.source,
                mtu=mtu,
                invoking_packet=packet.ip_packet,
                max_packet_bytes=limit,
            )
        result = self.send(error_packet)
        if result.disposition in (
            PacketDisposition.FORWARDED,
            PacketDisposition.LOCAL,
        ):
            self._last_icmp_error[key] = now
            self._last_icmp_error.move_to_end(key)
            self._icmp_error_counts[key] = self._icmp_error_counts.get(key, 0) + 1
            self._icmp_error_counts.move_to_end(key)
            while len(self._last_icmp_error) > self.duplicate_window:
                self._last_icmp_error.popitem(last=False)
            while len(self._icmp_error_counts) > self.duplicate_window:
                self._icmp_error_counts.popitem(last=False)
            self.icmp_errors_sent += 1
            return True
        self.icmp_errors_suppressed += 1
        return False

    @staticmethod
    def _mtu_error_allowed(info, ip_packet):
        if (
            info.source.is_multicast
            or info.source.is_unspecified
            or info.destination.is_multicast
        ):
            return False
        if info.version == 4:
            if str(info.source) == "255.255.255.255":
                return False
            if ip_packet[9] == 1:
                offset = (ip_packet[0] & 0x0F) * 4
                if len(ip_packet) <= offset:
                    return False
                if ip_packet[offset] in {3, 4, 5, 11, 12}:
                    return False
        elif ip_packet[6] == 58:
            if len(ip_packet) <= 40:
                return False
            if ip_packet[40] in {1, 2, 3, 4}:
                return False
        return True

    def _result(self, disposition, packet, route=None, *, mtu=None):
        self.counters[disposition.value] += 1
        return RoutingResult(
            disposition,
            packet.packet_id.hex(),
            None if route is None else str(route.prefix),
            None if route is None else route.link_id,
            mtu if mtu is not None else (None if route is None else route.mtu),
        )

    def snapshot(self):
        return {
            "node_id": self.node_id.hex(),
            "links": sorted(self.links),
            "routes": self.routes.snapshot(),
            "duplicates": len(self._duplicates),
            "icmp_errors_sent": self.icmp_errors_sent,
            "icmp_errors_suppressed": self.icmp_errors_suppressed,
            "icmp_error_sources": dict(self._icmp_error_counts),
            "counters": dict(self.counters),
        }
