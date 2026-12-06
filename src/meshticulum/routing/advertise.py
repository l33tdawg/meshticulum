"""Bounded route advertisements and authenticated-link learning."""

from dataclasses import dataclass
import ipaddress
import struct

from meshticulum.transport.errors import require

from .routes import RouteTable


MAGIC = b"MRTA"
VERSION = 1
HEADER = struct.Struct("!4sBB32sQIH")
ENTRY = struct.Struct("!BBBB16sI")
MAX_ROUTES = 64
MAX_HOLD_MS = 24 * 60 * 60 * 1000


def _node_id(value):
    require(
        type(value) is bytes and len(value) == 32 and value != bytes(32),
        "invalid_route_origin",
    )
    return value


@dataclass(frozen=True, slots=True)
class AdvertisedRoute:
    prefix: ipaddress.IPv4Network | ipaddress.IPv6Network
    metric: int = 0

    def __post_init__(self):
        require(
            type(self.prefix) in (ipaddress.IPv4Network, ipaddress.IPv6Network)
            and not self.prefix.is_multicast
            and not self.prefix.is_unspecified,
            "invalid_advertised_route",
        )
        require(
            type(self.metric) is int and 0 <= self.metric <= 0xFFFFFFFF,
            "invalid_advertised_metric",
        )


@dataclass(frozen=True, slots=True)
class RouteAdvertisement:
    origin: bytes
    sequence: int
    hold_ms: int
    routes: tuple[AdvertisedRoute, ...]

    def __post_init__(self):
        _node_id(self.origin)
        require(
            type(self.sequence) is int and 1 <= self.sequence <= 0xFFFFFFFFFFFFFFFF,
            "invalid_route_advertisement_sequence",
        )
        require(
            type(self.hold_ms) is int and 1000 <= self.hold_ms <= MAX_HOLD_MS,
            "invalid_route_advertisement_hold",
        )
        require(
            type(self.routes) is tuple and len(self.routes) <= MAX_ROUTES
            and all(type(route) is AdvertisedRoute for route in self.routes),
            "invalid_route_advertisement_routes",
        )
        require(
            len({route.prefix for route in self.routes}) == len(self.routes),
            "duplicate_advertised_route",
        )

    def encode(self):
        body = bytearray(HEADER.pack(
            MAGIC,
            VERSION,
            0,
            self.origin,
            self.sequence,
            self.hold_ms,
            len(self.routes),
        ))
        for route in self.routes:
            packed = route.prefix.network_address.packed
            body.extend(ENTRY.pack(
                route.prefix.version,
                route.prefix.prefixlen,
                0,
                0,
                packed,
                route.metric,
            ))
        return bytes(body)

    @classmethod
    def decode(cls, raw):
        require(
            type(raw) is bytes and len(raw) >= HEADER.size,
            "invalid_route_advertisement",
        )
        magic, version, flags, origin, sequence, hold_ms, count = HEADER.unpack_from(raw)
        require(
            magic == MAGIC and version == VERSION and flags == 0
            and count <= MAX_ROUTES
            and len(raw) == HEADER.size + count * ENTRY.size,
            "invalid_route_advertisement",
        )
        routes = []
        for index in range(count):
            version, prefixlen, flags, reserved, address, metric = ENTRY.unpack_from(
                raw, HEADER.size + index * ENTRY.size
            )
            require(flags == 0 and reserved == 0, "invalid_route_advertisement")
            width = 4 if version == 4 else 16 if version == 6 else 0
            require(width and prefixlen <= width * 8
                    and address[width:] == bytes(16 - width),
                    "invalid_route_advertisement")
            prefix = ipaddress.ip_network(
                (ipaddress.ip_address(address[:width]), prefixlen),
                strict=True,
            )
            routes.append(AdvertisedRoute(prefix, metric))
        value = cls(origin, sequence, hold_ms, tuple(routes))
        require(value.encode() == raw, "noncanonical_route_advertisement")
        return value


@dataclass(slots=True)
class _Learned:
    origin: bytes
    link_id: str
    next_hop: bytes
    prefix: ipaddress.IPv4Network | ipaddress.IPv6Network
    expires_ms: int


class RouteLearner:
    """Install advertisements only from one explicit authenticated neighbor."""

    def __init__(self, table, *, clock_ms):
        require(type(table) is RouteTable, "invalid_route_learner_table")
        require(callable(clock_ms), "invalid_route_learner_clock")
        self.table = table
        self.clock_ms = clock_ms
        self._last_sequence = {}
        self._learned = {}

    def accept(self, advertisement, *, link_id, next_hop):
        require(type(advertisement) is RouteAdvertisement,
                "invalid_route_advertisement")
        require(
            type(link_id) is str and link_id.isascii()
            and type(next_hop) is bytes and next_hop == advertisement.origin,
            "route_advertisement_peer_mismatch",
        )
        now = self.clock_ms()
        require(type(now) is int and now >= 0, "invalid_route_learner_clock")
        key = (link_id, next_hop)
        previous = self._last_sequence.get(key)
        require(previous is None or advertisement.sequence > previous,
                "stale_route_advertisement")
        self._remove_origin(key, advertisement.origin)
        self._last_sequence[key] = advertisement.sequence
        expires = now + advertisement.hold_ms
        for route in advertisement.routes:
            self.table.replace_route(
                route.prefix,
                link_id,
                next_hop,
                metric=route.metric,
            )
            self._learned[(key, advertisement.origin, route.prefix)] = _Learned(
                advertisement.origin,
                link_id,
                next_hop,
                route.prefix,
                expires,
            )
        return len(advertisement.routes)

    def expire(self, now=None):
        now = self.clock_ms() if now is None else now
        require(type(now) is int and now >= 0, "invalid_route_learner_clock")
        removed = 0
        for key, learned in tuple(self._learned.items()):
            if learned.expires_ms <= now:
                if self.table.remove_route(
                    learned.prefix,
                    link_id=learned.link_id,
                    next_hop=learned.next_hop,
                ):
                    removed += 1
                del self._learned[key]
        return removed

    def withdraw(self, *, link_id, next_hop):
        key = (link_id, next_hop)
        return self._remove_origin(key, next_hop)

    def _remove_origin(self, key, origin):
        removed = 0
        for learned_key, learned in tuple(self._learned.items()):
            if learned_key[0] == key and learned.origin == origin:
                if self.table.remove_route(
                    learned.prefix,
                    link_id=learned.link_id,
                    next_hop=learned.next_hop,
                ):
                    removed += 1
                del self._learned[learned_key]
        return removed

    def snapshot(self):
        return [
            {
                "origin": learned.origin.hex(),
                "link_id": learned.link_id,
                "next_hop": learned.next_hop.hex(),
                "prefix": str(learned.prefix),
                "expires_ms": learned.expires_ms,
            }
            for learned in sorted(
                self._learned.values(),
                key=lambda value: (
                    value.prefix.version,
                    int(value.prefix.network_address),
                    value.prefix.prefixlen,
                    value.link_id,
                    value.next_hop,
                ),
            )
        ]
