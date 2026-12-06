"""Bounded route advertisements and authenticated-link learning."""

from dataclasses import dataclass
import ipaddress
import struct

from meshticulum.transport.errors import require

from .routes import RouteTable, RouteType


MAGIC = b"MRTA"
VERSION = 2
SUPPORTED_VERSIONS = (1, 2)
HEADER = struct.Struct("!4sBB32sQIH")
ENTRY_V1 = struct.Struct("!BBBB16sI")
ENTRY_V2 = struct.Struct("!BBB16sIH")
MAX_ROUTES = 64
MAX_HOLD_MS = 24 * 60 * 60 * 1000
MAX_METRIC = 0xFFFFFFFF
STREAM_PREFIX = struct.Struct("!I")
MAX_ADVERTISEMENT_BYTES = HEADER.size + MAX_ROUTES * max(
    ENTRY_V1.size,
    ENTRY_V2.size,
)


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
    mtu: int = 1500

    def __post_init__(self):
        require(
            type(self.prefix) in (ipaddress.IPv4Network, ipaddress.IPv6Network)
            and 0 < self.prefix.prefixlen <= self.prefix.max_prefixlen
            and not self.prefix.is_multicast
            and not self.prefix.is_unspecified,
            "invalid_advertised_route",
        )
        require(
            type(self.metric) is int and 0 <= self.metric <= 0xFFFFFFFF,
            "invalid_advertised_metric",
        )
        require(
            type(self.mtu) is int and 1280 <= self.mtu <= 1500,
            "invalid_advertised_mtu",
        )


@dataclass(frozen=True, slots=True)
class RouteAdvertisement:
    origin: bytes
    sequence: int
    hold_ms: int
    routes: tuple[AdvertisedRoute, ...]
    version: int = VERSION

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
        require(
            self.version in SUPPORTED_VERSIONS,
            "invalid_route_advertisement_version",
        )
        if self.version == 1:
            require(
                all(route.mtu == 1500 for route in self.routes),
                "route_advertisement_v1_mtu",
            )

    def encode(self):
        body = bytearray(HEADER.pack(
            MAGIC,
            self.version,
            0,
            self.origin,
            self.sequence,
            self.hold_ms,
            len(self.routes),
        ))
        for route in self.routes:
            packed = route.prefix.network_address.packed
            if self.version == 1:
                body.extend(ENTRY_V1.pack(
                    route.prefix.version,
                    route.prefix.prefixlen,
                    0,
                    0,
                    packed,
                    route.metric,
                ))
            else:
                body.extend(ENTRY_V2.pack(
                    route.prefix.version,
                    route.prefix.prefixlen,
                    0,
                    packed,
                    route.metric,
                    route.mtu,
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
            magic == MAGIC and version in SUPPORTED_VERSIONS and flags == 0
            and count <= MAX_ROUTES
            and len(raw) == HEADER.size + count * (
                ENTRY_V1.size if version == 1 else ENTRY_V2.size
            ),
            "invalid_route_advertisement",
        )
        routes = []
        entry = ENTRY_V1 if version == 1 else ENTRY_V2
        for index in range(count):
            if version == 1:
                address_version, prefixlen, flags, reserved, address, metric = entry.unpack_from(
                    raw, HEADER.size + index * entry.size
                )
                require(flags == 0 and reserved == 0, "invalid_route_advertisement")
                mtu = 1500
            else:
                address_version, prefixlen, flags, address, metric, mtu = entry.unpack_from(
                    raw, HEADER.size + index * entry.size
                )
                require(flags == 0, "invalid_route_advertisement")
            require(1280 <= mtu <= 1500, "invalid_route_advertisement")
            width = 4 if address_version == 4 else 16 if address_version == 6 else 0
            require(width and prefixlen <= width * 8
                    and address[width:] == bytes(16 - width),
                    "invalid_route_advertisement")
            prefix = ipaddress.ip_network(
                (ipaddress.ip_address(address[:width]), prefixlen),
                strict=True,
            )
            routes.append(AdvertisedRoute(prefix, metric, mtu))
        value = cls(origin, sequence, hold_ms, tuple(routes), version)
        require(value.encode() == raw, "noncanonical_route_advertisement")
        return value


class RouteAdvertisementStream:
    """Length-prefix MRTA records carried as ordered fabric-channel bytes."""

    def __init__(self):
        self._buffer = bytearray()

    @property
    def buffered_bytes(self):
        return len(self._buffer)

    def encode(self, advertisement):
        require(
            type(advertisement) is RouteAdvertisement,
            "invalid_route_advertisement",
        )
        raw = advertisement.encode()
        return STREAM_PREFIX.pack(len(raw)) + raw

    def feed(self, data):
        require(type(data) is bytes and data, "invalid_route_advertisement_data")
        require(
            len(self._buffer) + len(data) <= MAX_ADVERTISEMENT_BYTES * 2,
            "route_advertisement_stream_overflow",
        )
        self._buffer.extend(data)
        records = []
        while len(self._buffer) >= STREAM_PREFIX.size:
            size = STREAM_PREFIX.unpack_from(self._buffer)[0]
            require(
                1 <= size <= MAX_ADVERTISEMENT_BYTES,
                "invalid_route_advertisement_stream_length",
            )
            end = STREAM_PREFIX.size + size
            if len(self._buffer) < end:
                break
            raw = bytes(self._buffer[STREAM_PREFIX.size:end])
            del self._buffer[:end]
            records.append(RouteAdvertisement.decode(raw))
        return tuple(records)

    def assert_closed(self):
        require(not self._buffer, "route_advertisement_partial_frame")


@dataclass(slots=True)
class _Learned:
    origin: bytes
    link_id: str
    next_hop: bytes
    prefix: ipaddress.IPv4Network | ipaddress.IPv6Network
    metric: int
    mtu: int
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

    def is_learned_from(self, prefix, *, link_id, next_hop=None):
        prefix = ipaddress.ip_network(prefix, strict=False)
        return any(
            learned.prefix == prefix
            and learned.link_id == link_id
            and (next_hop is None or learned.next_hop == next_hop)
            for learned in self._learned.values()
        )

    def _owned(self, entry):
        return any(
            learned.prefix == entry.prefix
            and learned.link_id == entry.link_id
            and learned.next_hop == entry.next_hop
            and learned.metric == entry.metric
            and learned.mtu == entry.mtu
            for learned in self._learned.values()
        )

    def accept(self, advertisement, *, link_id, next_hop, link_mtu=1500):
        require(type(advertisement) is RouteAdvertisement,
                "invalid_route_advertisement")
        require(
            type(link_id) is str and link_id.isascii()
            and type(next_hop) is bytes and next_hop == advertisement.origin,
            "route_advertisement_peer_mismatch",
        )
        require(type(link_mtu) is int and 1280 <= link_mtu <= 1500,
                "invalid_route_advertisement_link_mtu")
        now = self.clock_ms()
        require(type(now) is int and now >= 0, "invalid_route_learner_clock")
        key = (link_id, next_hop)
        previous = self._last_sequence.get(key)
        require(previous is None or advertisement.sequence > previous,
                "stale_route_advertisement")
        self._remove_origin(key, advertisement.origin)
        self._last_sequence[key] = advertisement.sequence
        expires = now + advertisement.hold_ms
        installed = 0
        for route in advertisement.routes:
            existing = self.table.link_entries(route.prefix)
            # Explicitly configured routes always win over learned state. This
            # prevents a neighbour from replacing an operator-pinned route.
            if any(not self._owned(entry) for entry in existing):
                continue
            if any(
                entry.link_id == link_id
                and entry.next_hop == next_hop
                and entry.metric == route.metric
                and entry.mtu == min(route.mtu, link_mtu)
                for entry in existing
            ):
                continue
            installed_mtu = min(route.mtu, link_mtu)
            self.table.add_route(
                route.prefix,
                link_id,
                next_hop,
                metric=route.metric,
                mtu=installed_mtu,
            )
            self._learned[(key, advertisement.origin, route.prefix)] = _Learned(
                advertisement.origin,
                link_id,
                next_hop,
                route.prefix,
                route.metric,
                installed_mtu,
                expires,
            )
            installed += 1
        return installed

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
                "metric": learned.metric,
                "mtu": learned.mtu,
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


class RouteAdvertiser:
    """Publish local and selected learned routes to one direct neighbour."""

    def __init__(self, node_id, table, learner, *, max_routes=MAX_ROUTES):
        _node_id(node_id)
        require(type(table) is RouteTable, "invalid_route_advertiser_table")
        require(type(learner) is RouteLearner, "invalid_route_advertiser_learner")
        require(learner.table is table, "route_advertiser_table_mismatch")
        require(
            type(max_routes) is int and 1 <= max_routes <= MAX_ROUTES,
            "invalid_route_advertiser_limit",
        )
        self.node_id = node_id
        self.table = table
        self.learner = learner
        self.max_routes = max_routes
        self._sequence = 0

    def advertisement(self, *, link_id, peer, hold_ms):
        require(type(link_id) is str and link_id.isascii(), "invalid_route_link")
        _node_id(peer)
        self._sequence += 1
        routes = []
        for entry in self.table.entries():
            if entry.kind is RouteType.LOCAL:
                routes.append(AdvertisedRoute(entry.prefix, 0, entry.mtu))
                continue
            if (
                entry.link_id == link_id
                or entry.next_hop == peer
                or self.learner.is_learned_from(
                    entry.prefix,
                    link_id=link_id,
                    next_hop=entry.next_hop,
                )
                or entry.metric >= MAX_METRIC
            ):
                continue
            routes.append(AdvertisedRoute(
                entry.prefix,
                entry.metric + 1,
                entry.mtu,
            ))
        selected = {}
        for route in routes:
            current = selected.get(route.prefix)
            if current is None or route.metric < current.metric:
                selected[route.prefix] = route
        values = tuple(sorted(
            selected.values(),
            key=lambda route: (
                route.prefix.version,
                int(route.prefix.network_address),
                route.prefix.prefixlen,
                route.metric,
            ),
        )[:self.max_routes])
        return RouteAdvertisement(
            self.node_id,
            self._sequence,
            hold_ms,
            values,
            1 if all(route.mtu == 1500 for route in values) else 2,
        )

    def withdrawal(self, *, hold_ms):
        self._sequence += 1
        return RouteAdvertisement(self.node_id, self._sequence, hold_ms, (), version=1)

    def snapshot(self):
        return {
            "node_id": self.node_id.hex(),
            "sequence": self._sequence,
            "max_routes": self.max_routes,
        }
