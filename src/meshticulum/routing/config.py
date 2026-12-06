"""Validated local addresses and static routes for a routed mesh node."""

from dataclasses import dataclass, replace
import ipaddress
import json
import os
from pathlib import Path
import stat
import tempfile

from meshticulum.transport.errors import require

from .packet import MAX_IP_PACKET_BYTES
from .routes import RouteTable, RoutingEntry, RouteType


SCHEMA = "meshticulum.routing-config.v1"
MAX_CONFIG_BYTES = 65536


def _node_id(value):
    require(
        type(value) is bytes and len(value) == 32 and value != bytes(32),
        "invalid_route_node_id",
    )
    return value


def _host_address(value):
    try:
        if isinstance(value, str) and "/" in value:
            interface = ipaddress.ip_interface(value)
            address = interface.ip
            require(
                interface.network.prefixlen == address.max_prefixlen,
                "routed_mesh_address_requires_host_prefix",
            )
        else:
            address = ipaddress.ip_address(value)
    except ValueError as error:
        raise ValueError("invalid_routed_mesh_address") from error
    require(not address.is_multicast and not address.is_unspecified,
            "invalid_routed_mesh_address")
    return str(address)


def _entry(value):
    fields = {"prefix", "kind", "link_id", "next_hop", "metric"}
    require(
        type(value) is dict
        and set(value) in (fields, fields | {"mtu"}),
        "invalid_routed_mesh_route",
    )
    require(value["kind"] == RouteType.LINK.value, "invalid_routed_mesh_route")
    require(
        type(value["next_hop"]) is str
        and len(value["next_hop"]) == 64
        and value["next_hop"] != "0" * 64,
        "invalid_routed_mesh_next_hop",
    )
    try:
        next_hop = bytes.fromhex(value["next_hop"])
        prefix = ipaddress.ip_network(value["prefix"], strict=False)
    except (TypeError, ValueError) as error:
        raise ValueError("invalid_routed_mesh_route") from error
    require(not prefix.is_multicast and not prefix.is_unspecified,
            "invalid_routed_mesh_route")
    return RoutingEntry(
        prefix,
        RouteType.LINK,
        value["link_id"],
        next_hop,
        value["metric"],
        value.get("mtu", MAX_IP_PACKET_BYTES),
    )


@dataclass(frozen=True, slots=True)
class OverlayConfig:
    node_id: bytes
    addresses: tuple[str, ...] = ()
    routes: tuple[RoutingEntry, ...] = ()

    def __post_init__(self):
        _node_id(self.node_id)
        require(type(self.addresses) is tuple, "invalid_routed_mesh_addresses")
        addresses = tuple(_host_address(value) for value in self.addresses)
        require(len(addresses) == len(set(addresses)), "duplicate_routed_address")
        object.__setattr__(
            self,
            "addresses",
            tuple(sorted(addresses, key=_address_sort_key)),
        )
        require(type(self.routes) is tuple, "invalid_routed_mesh_routes")
        require(all(type(value) is RoutingEntry and value.kind is RouteType.LINK
                    for value in self.routes), "invalid_routed_mesh_route")
        require(len(self.routes) == len(set(self.routes)), "duplicate_route")
        object.__setattr__(
            self,
            "routes",
            tuple(sorted(self.routes, key=_route_sort_key)),
        )
        self.table()

    def table(self):
        table = RouteTable()
        for address in self.addresses:
            table.add_local(address)
        for route in self.routes:
            table.add_route(route.prefix, route.link_id, route.next_hop,
                            metric=route.metric, mtu=route.mtu)
        return table

    def add_address(self, address):
        value = _host_address(address)
        require(value not in self.addresses, "duplicate_routed_address")
        return replace(
            self,
            addresses=tuple(sorted((*self.addresses, value), key=_address_sort_key)),
        )

    def remove_address(self, address):
        value = _host_address(address)
        require(value in self.addresses, "missing_routed_address")
        return replace(
            self,
            addresses=tuple(item for item in self.addresses if item != value),
        )

    def add_route(
        self,
        prefix,
        link_id,
        next_hop,
        *,
        metric=0,
        mtu=MAX_IP_PACKET_BYTES,
    ):
        network = ipaddress.ip_network(prefix, strict=False)
        route = RoutingEntry(network, RouteType.LINK, link_id, next_hop, metric, mtu)
        require(route not in self.routes, "duplicate_route")
        return replace(self, routes=tuple(sorted(
            (*self.routes, route),
            key=_route_sort_key,
        )))

    def remove_route(self, prefix, *, link_id=None, next_hop=None, metric=None):
        network = ipaddress.ip_network(prefix, strict=False)
        matches = [
            route for route in self.routes
            if route.prefix == network
            and (link_id is None or route.link_id == link_id)
            and (next_hop is None or route.next_hop == next_hop)
            and (metric is None or route.metric == metric)
        ]
        require(len(matches) == 1, "ambiguous_route_removal")
        return replace(
            self,
            routes=tuple(route for route in self.routes if route != matches[0]),
        )

    @classmethod
    def from_dict(cls, value):
        require(
            type(value) is dict and set(value) == {"schema", "node_id", "addresses", "routes"}
            and value["schema"] == SCHEMA,
            "invalid_routed_mesh_config",
        )
        require(type(value["node_id"]) is str, "invalid_route_node_id")
        try:
            node_id = bytes.fromhex(value["node_id"])
        except ValueError as error:
            raise ValueError("invalid_route_node_id") from error
        require(type(value["addresses"]) is list, "invalid_routed_mesh_addresses")
        require(type(value["routes"]) is list, "invalid_routed_mesh_routes")
        return cls(
            node_id,
            tuple(_host_address(item) for item in value["addresses"]),
            tuple(sorted((_entry(item) for item in value["routes"]), key=_route_sort_key)),
        )

    def __getitem__(self, name):
        return self.snapshot()[name]

    def snapshot(self):
        return {
            "schema": SCHEMA,
            "node_id": self.node_id.hex(),
            "addresses": list(self.addresses),
            "routes": [
                {
                    **route.snapshot(),
                }
                for route in sorted(self.routes, key=_route_sort_key)
            ],
        }


def _route_sort_key(route):
    return (
        route.prefix.version,
        int(route.prefix.network_address),
        route.prefix.prefixlen,
        route.metric,
        route.mtu,
        route.link_id or "",
        "" if route.next_hop is None else route.next_hop.hex(),
    )


def _address_sort_key(value):
    address = ipaddress.ip_address(value)
    return address.version, int(address)


def load(path):
    path = Path(path).absolute()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and 0 < info.st_size <= MAX_CONFIG_BYTES,
            "invalid_routed_mesh_config_file",
        )
        raw = os.read(descriptor, MAX_CONFIG_BYTES + 1)
    finally:
        os.close(descriptor)
    require(len(raw) == info.st_size, "routed_mesh_config_changed")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid_routed_mesh_config") from error
    return OverlayConfig.from_dict(value)


def write(path, config, *, replace_existing=False):
    require(type(config) is OverlayConfig, "invalid_routed_mesh_config")
    path = Path(path).absolute()
    parent = path.parent
    info = parent.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid(),
            "unsafe_routed_mesh_config_parent")
    temporary = None
    if replace_existing:
        current = path.lstat()
        require(
            stat.S_ISREG(current.st_mode) and current.st_nlink == 1
            and current.st_uid == os.geteuid(),
            "unsafe_routed_mesh_config_file",
        )
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{path.name}.",
            dir=parent,
        )
        os.fchmod(descriptor, 0o600)
    else:
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    try:
        raw = (json.dumps(config.snapshot(), sort_keys=True, indent=2) + "\n").encode("ascii")
        view = memoryview(raw)
        while view:
            count = os.write(descriptor, view)
            require(count > 0, "routed_mesh_config_write_failed")
            view = view[count:]
        os.fsync(descriptor)
    except BaseException:
        if replace_existing and temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
        raise
    finally:
        os.close(descriptor)
    if replace_existing:
        os.replace(temporary, path)
    os.chmod(path, 0o600)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
