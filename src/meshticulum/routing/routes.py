"""Longest-prefix IPv4/IPv6 route table for the routed overlay."""

from dataclasses import dataclass
from enum import Enum
import ipaddress

from meshticulum.transport.errors import require

from .packet import MAX_IP_PACKET_BYTES


class RouteType(str, Enum):
    LOCAL = "local"
    LINK = "link"


@dataclass(frozen=True, slots=True)
class RoutingEntry:
    prefix: ipaddress.IPv4Network | ipaddress.IPv6Network
    kind: RouteType
    link_id: str | None = None
    next_hop: bytes | None = None
    metric: int = 0
    mtu: int = MAX_IP_PACKET_BYTES

    def __post_init__(self):
        require(
            type(self.prefix) in (ipaddress.IPv4Network, ipaddress.IPv6Network),
            "invalid_route_prefix",
        )
        require(
            0 < self.prefix.prefixlen <= self.prefix.max_prefixlen,
            "invalid_route_prefix",
        )
        require(type(self.kind) is RouteType, "invalid_route_type")
        require(type(self.metric) is int and 0 <= self.metric <= 0xFFFFFFFF, "invalid_route_metric")
        require(
            type(self.mtu) is int
            and 1280 <= self.mtu <= MAX_IP_PACKET_BYTES,
            "invalid_route_mtu",
        )
        if self.kind is RouteType.LOCAL:
            require(
                self.link_id is None and self.next_hop is None and self.metric == 0,
                "invalid_local_route",
            )
        else:
            require(
                type(self.link_id) is str
                and 1 <= len(self.link_id) <= 64
                and self.link_id.isascii(),
                "invalid_route_link",
            )
            require(
                type(self.next_hop) is bytes
                and len(self.next_hop) == 32
                and self.next_hop != bytes(32),
                "invalid_route_next_hop",
            )

    def snapshot(self):
        return {
            "prefix": str(self.prefix),
            "kind": self.kind.value,
            "link_id": self.link_id,
            "next_hop": None if self.next_hop is None else self.next_hop.hex(),
            "metric": self.metric,
            "mtu": self.mtu,
        }


class RouteTable:
    def __init__(self):
        self._entries = {}

    def entries(self):
        """Return an immutable snapshot of the configured routing entries."""
        return tuple(self._entries.values())

    def link_entries(self, prefix):
        """Return all link routes for one exact prefix."""
        prefix = ipaddress.ip_network(prefix, strict=False)
        return tuple(
            entry
            for entry in self._entries.values()
            if entry.prefix == prefix and entry.kind is RouteType.LINK
        )

    def local_addresses(self, version):
        """Return configured local host addresses for one IP family."""
        require(version in (4, 6), "invalid_local_address_version")
        return tuple(
            entry.prefix.network_address
            for entry in sorted(
                (
                    entry
                    for entry in self._entries.values()
                    if entry.kind is RouteType.LOCAL
                    and entry.prefix.version == version
                ),
                key=lambda entry: int(entry.prefix.network_address),
            )
        )

    def add_local(self, address):
        address = ipaddress.ip_address(address)
        entry = RoutingEntry(
            ipaddress.ip_network(f"{address}/{address.max_prefixlen}"),
            RouteType.LOCAL,
        )
        self._add(entry)
        return entry

    def add_route(self, prefix, link_id, next_hop, *, metric=0, mtu=MAX_IP_PACKET_BYTES):
        prefix = ipaddress.ip_network(prefix, strict=False)
        entry = RoutingEntry(prefix, RouteType.LINK, link_id, next_hop, metric, mtu)
        self._add(entry)
        return entry

    def replace_route(
        self,
        prefix,
        link_id,
        next_hop,
        *,
        metric=0,
        mtu=MAX_IP_PACKET_BYTES,
    ):
        """Replace the learned link route for one exact prefix."""
        prefix = ipaddress.ip_network(prefix, strict=False)
        for key, entry in tuple(self._entries.items()):
            if entry.prefix == prefix and entry.kind is RouteType.LINK:
                del self._entries[key]
        entry = RoutingEntry(prefix, RouteType.LINK, link_id, next_hop, metric, mtu)
        self._add(entry)
        return entry

    def remove_route(self, prefix, *, link_id, next_hop):
        """Remove one exact learned link route if it is still current."""
        prefix = ipaddress.ip_network(prefix, strict=False)
        for key, entry in tuple(self._entries.items()):
            if (
                entry.prefix == prefix
                and entry.kind is RouteType.LINK
                and entry.link_id == link_id
                and entry.next_hop == next_hop
            ):
                del self._entries[key]
                return True
        return False

    def _add(self, entry):
        key = (
            entry.prefix,
            entry.kind,
            entry.link_id,
            entry.next_hop,
            entry.metric,
            entry.mtu,
        )
        require(key not in self._entries, "duplicate_route")
        self._entries[key] = entry

    def remove(
        self,
        prefix,
        *,
        kind=RouteType.LINK,
        link_id=None,
        next_hop=None,
        metric=None,
    ):
        prefix = ipaddress.ip_network(prefix, strict=False)
        matches = [
            key for key, entry in self._entries.items()
            if entry.prefix == prefix
            and entry.kind is kind
            and (link_id is None or entry.link_id == link_id)
            and (next_hop is None or entry.next_hop == next_hop)
            and (metric is None or entry.metric == metric)
        ]
        require(len(matches) == 1, "ambiguous_route_removal")
        del self._entries[matches[0]]

    def resolve(self, address):
        address = ipaddress.ip_address(address)
        matches = [
            entry for entry in self._entries.values()
            if address.version == entry.prefix.version and address in entry.prefix
        ]
        if not matches:
            return None
        best_length = max(entry.prefix.prefixlen for entry in matches)
        matches = [entry for entry in matches if entry.prefix.prefixlen == best_length]
        local = [entry for entry in matches if entry.kind is RouteType.LOCAL]
        if local:
            return local[0]
        best_metric = min(entry.metric for entry in matches)
        matches = [entry for entry in matches if entry.metric == best_metric]
        require(len(matches) == 1, "ambiguous_route")
        return matches[0]

    def snapshot(self):
        return [
            entry.snapshot()
            for entry in sorted(
                self._entries.values(),
                key=lambda value: (
                    value.prefix.version,
                    int(value.prefix.network_address),
                    value.prefix.prefixlen,
                    value.metric,
                    value.mtu,
                    value.link_id or "",
                    "" if value.next_hop is None else value.next_hop.hex(),
                ),
            )
        ]
