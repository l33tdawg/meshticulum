"""Coordinate packet and route-advertisement links for a multi-peer node."""

from dataclasses import dataclass
import time

from meshticulum.transport.errors import require

from .advertise import RouteAdvertiser, RouteLearner
from .link import FabricPacketLink, RouteAdvertisementLink
from .router import PacketRouter


@dataclass(slots=True)
class _Peer:
    packet_link: FabricPacketLink
    advertisement_link: RouteAdvertisementLink | None
    next_advertisement: float


class MeshRouteRuntime:
    """Drive forwarding and bounded route control across multiple direct peers."""

    def __init__(
        self,
        router,
        *,
        dynamic_routes,
        advertisement_seconds=3,
        hold_seconds=12,
        clock_ms,
        clock=time.monotonic,
        on_routes_changed=None,
    ):
        require(type(router) is PacketRouter, "invalid_mesh_runtime_router")
        require(type(dynamic_routes) is bool, "invalid_mesh_runtime_route_mode")
        require(
            type(advertisement_seconds) in (int, float)
            and 1 <= advertisement_seconds <= 60,
            "invalid_mesh_runtime_advertisement_interval",
        )
        require(
            type(hold_seconds) in (int, float)
            and hold_seconds >= 3 * advertisement_seconds
            and hold_seconds <= 3600,
            "invalid_mesh_runtime_route_hold",
        )
        require(callable(clock_ms), "invalid_mesh_runtime_clock")
        require(callable(clock), "invalid_mesh_runtime_clock")
        require(
            on_routes_changed is None or callable(on_routes_changed),
            "invalid_mesh_runtime_route_callback",
        )
        self.router = router
        self.dynamic_routes = dynamic_routes
        self.advertisement_seconds = float(advertisement_seconds)
        self.hold_ms = int(hold_seconds * 1000)
        self.clock_ms = clock_ms
        self.clock = clock
        self.on_routes_changed = on_routes_changed
        self.learner = RouteLearner(router.routes, clock_ms=clock_ms)
        self.advertiser = (
            RouteAdvertiser(router.node_id, router.routes, self.learner)
            if dynamic_routes
            else None
        )
        self.peers = {}
        self.retired_peers = []
        self._last_route_state = self._route_state()

    def _route_state(self):
        return tuple(
            (
                row["prefix"],
                row["link_id"],
                row["next_hop"],
                row["metric"],
            )
            for row in self.learner.snapshot()
        )

    def _routes_changed(self):
        current = self._route_state()
        if current == self._last_route_state:
            return None
        self._last_route_state = current
        if self.on_routes_changed is not None:
            return self.on_routes_changed(self.learner.snapshot())
        return None

    def add_peer(self, packet_link, advertisement_link=None):
        require(type(packet_link) is FabricPacketLink, "invalid_mesh_packet_link")
        require(packet_link.router is self.router, "mesh_packet_link_router_mismatch")
        require(
            advertisement_link is None
            or type(advertisement_link) is RouteAdvertisementLink,
            "invalid_mesh_advertisement_link",
        )
        require(
            not self.dynamic_routes or advertisement_link is not None,
            "mesh_dynamic_routes_require_advertisement_link",
        )
        if advertisement_link is not None:
            require(
                advertisement_link.learner is self.learner
                and advertisement_link.link_id == packet_link.link_id
                and advertisement_link.peer == packet_link.peer
                and advertisement_link.mtu == packet_link.mtu,
                "mesh_advertisement_link_binding_mismatch",
            )
        require(
            packet_link.link_id not in self.peers,
            "duplicate_mesh_runtime_link",
        )
        self.peers[packet_link.link_id] = _Peer(
            packet_link,
            advertisement_link,
            self.clock(),
        )

    def remove_peer(self, link_id):
        require(link_id in self.peers, "unknown_mesh_runtime_link")
        peer = self.peers.pop(link_id)
        self.retired_peers.append(peer)
        self.router.remove_link(link_id)
        self.learner.withdraw(link_id=link_id, next_hop=peer.packet_link.peer)
        return self._routes_changed()

    def tick(self, *, deliver_packets=True, advertisements=True):
        now = self.clock()
        require(type(now) in (int, float) and now >= 0, "invalid_mesh_runtime_time")
        require(type(advertisements) is bool, "invalid_mesh_runtime_advertisements")
        if deliver_packets:
            for peer in tuple(self.peers.values()):
                peer.packet_link.drain()
        for peer in tuple(self.peers.values()):
            if peer.advertisement_link is not None:
                peer.advertisement_link.drain()
        expired = self.learner.expire(self.clock_ms())
        route_change = self._routes_changed()
        advertisements_sent = 0
        if self.advertiser is not None and advertisements:
            for peer in tuple(self.peers.values()):
                advertisement_link = peer.advertisement_link
                if advertisement_link is None or now < peer.next_advertisement:
                    continue
                advertisement_link.send(self.advertiser.advertisement(
                    link_id=peer.packet_link.link_id,
                    peer=peer.packet_link.peer,
                    hold_ms=self.hold_ms,
                ))
                peer.next_advertisement = now + self.advertisement_seconds
                advertisements_sent += 1
        return {
            "expired_routes": expired,
            "routes_changed": route_change is not None,
            "route_change": route_change,
            "advertisements_sent": advertisements_sent,
        }

    def withdraw(self):
        if self.advertiser is None:
            return 0
        sent = 0
        advertisement = self.advertiser.withdrawal(hold_ms=self.hold_ms)
        for peer in tuple(self.peers.values()):
            if peer.advertisement_link is not None:
                peer.advertisement_link.send(advertisement)
                sent += 1
        return sent

    def assert_closed(self):
        for peer in (*self.peers.values(), *self.retired_peers):
            peer.packet_link.assert_closed()
            if peer.advertisement_link is not None:
                peer.advertisement_link.assert_closed()

    def snapshot(self):
        return {
            "dynamic_routes": self.dynamic_routes,
            "advertisement_seconds": self.advertisement_seconds,
            "hold_ms": self.hold_ms,
            "peers": [
                {
                    "link_id": link_id,
                    "peer": peer.packet_link.peer.hex(),
                    "packets_sent": peer.packet_link.sent_packets,
                    "packets_received": peer.packet_link.received_packets,
                    "advertisements": (
                        None
                        if peer.advertisement_link is None
                        else peer.advertisement_link.snapshot()
                    ),
                }
                for link_id, peer in sorted(self.peers.items())
            ],
            "retired_peer_count": len(self.retired_peers),
            "advertiser": (
                None if self.advertiser is None else self.advertiser.snapshot()
            ),
            "learned": self.learner.snapshot(),
        }
