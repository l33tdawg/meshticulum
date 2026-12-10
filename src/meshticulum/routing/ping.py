"""Bounded ICMP echo requests over the local routed-mesh topology."""

import argparse
from dataclasses import dataclass
import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time

from meshticulum.transport.errors import require

from .config import OverlayConfig
from .icmp import echo_reply, echo_request, parse_echo
from .packet import RoutedPacket
from .router import PacketRouter, RoutingLink


TOPOLOGY_SCHEMA = "meshticulum.routing-topology.v1"


@dataclass(frozen=True, slots=True)
class PingReply:
    sequence: int
    source: str
    destination: str
    payload: bytes
    rtt_ns: int


@dataclass(frozen=True, slots=True)
class TopologyNode:
    config: OverlayConfig

    @classmethod
    def from_dict(cls, value):
        require(type(value) is dict and set(value) == {"node_id", "addresses", "routes"},
                "invalid_routing_topology_node")
        return cls(OverlayConfig.from_dict({
            "schema": "meshticulum.routing-config.v1",
            **value,
        }))


class PingTracker:
    """Track echo requests while an external link pump delivers replies."""

    def __init__(self, router, source, destination, *, clock_ns=time.monotonic_ns):
        require(type(router) is PacketRouter, "invalid_ping_router")
        source = ipaddress.ip_address(source)
        destination = ipaddress.ip_address(destination)
        require(source.version == destination.version, "ping_address_family_mismatch")
        require(callable(clock_ns), "invalid_ping_clock")
        self.router = router
        self.source = source
        self.destination = destination
        self.clock_ns = clock_ns
        self.identifier = secrets.randbelow(0xFFFF) + 1
        self.sequence = 0
        self.pending = {}

    def send(self, payload=b""):
        require(self.sequence < 0xFFFF, "ping_sequence_exhausted")
        packet = echo_request(
            self.source,
            self.destination,
            identifier=self.identifier,
            sequence=self.sequence,
            payload=payload,
        )
        started = self.clock_ns()
        self.pending[(self.identifier, self.sequence)] = (payload, started)
        sequence = self.sequence
        self.sequence += 1
        self.router.send(packet)
        return sequence

    def accept(self, packet):
        require(type(packet) is RoutedPacket, "invalid_ping_packet")
        value = parse_echo(packet.ip_packet)
        if value.request:
            return None
        key = (value.identifier, value.sequence)
        require(key in self.pending, "unexpected_ping_reply")
        payload, started = self.pending.pop(key)
        require(value.payload == payload, "ping_payload_mismatch")
        return PingReply(
            value.sequence,
            str(value.source),
            str(value.destination),
            value.payload,
            self.clock_ns() - started,
        )

    def expire(self):
        now = self.clock_ns()
        return [
            (identifier, sequence, payload, now - started)
            for (identifier, sequence), (payload, started) in tuple(self.pending.items())
        ]


class LocalTopology:
    """Resolve an in-process topology; it opens no TUN, socket or radio."""

    def __init__(self, document):
        require(
            type(document) is dict
            and set(document) == {"schema", "nodes", "links"}
            and document["schema"] == TOPOLOGY_SCHEMA,
            "invalid_routing_topology",
        )
        nodes = [TopologyNode.from_dict(value) for value in document["nodes"]]
        require(2 <= len(nodes) <= 64, "invalid_routing_topology_nodes")
        require(type(document["links"]) is list, "invalid_routing_topology_links")
        self.nodes = {node.config.node_id: node for node in nodes}
        require(len(self.nodes) == len(nodes), "duplicate_routing_topology_node")
        self.routers = {}
        self.trace = []
        for node_id, node in self.nodes.items():
            self.routers[node_id] = PacketRouter(
                node_id,
                node.config.table(),
                deliver=lambda packet, node_id=node_id: self._deliver(node_id, packet),
            )
        for link in document["links"]:
            self._add_link(link)

    def _add_link(self, value):
        require(
            type(value) is dict
            and set(value) == {"from_node", "to_node", "from_link_id", "to_link_id"},
            "invalid_routing_topology_link",
        )
        try:
            source = bytes.fromhex(value["from_node"])
            destination = bytes.fromhex(value["to_node"])
        except (TypeError, ValueError) as error:
            raise ValueError("invalid_routing_topology_link") from error
        require(source in self.routers and destination in self.routers and source != destination,
                "invalid_routing_topology_link")
        forward = value["from_link_id"]
        reverse = value["to_link_id"]
        self.routers[source].add_link(RoutingLink(
            forward,
            destination,
            lambda raw: self._dispatch(source, destination, value["from_link_id"],
                                       value["to_link_id"], raw),
        ))
        self.routers[destination].add_link(RoutingLink(
            reverse,
            source,
            lambda raw: self._dispatch(destination, source, value["to_link_id"],
                                       value["from_link_id"], raw),
        ))

    def _dispatch(self, source, destination, from_link_id, to_link_id, raw):
        self.trace.append({
            "from": source.hex(),
            "to": destination.hex(),
            "link_id": from_link_id,
        })
        return self.routers[destination].receive(to_link_id, raw)

    def _deliver(self, node_id, packet):
        value = parse_echo(packet.ip_packet)
        if value.request:
            reply = echo_reply(packet.ip_packet)
            self.routers[node_id].send(reply)

    def ping(self, source_address, destination_address, *, payload=b"", host_node=None):
        source_address = ipaddress.ip_address(source_address)
        destination_address = ipaddress.ip_address(destination_address)
        if host_node is None:
            hosts = [
                node.config.node_id for node in self.nodes.values()
                if str(source_address) in node.config.addresses
            ]
            require(len(hosts) == 1, "ping_source_address_must_belong_to_one_node")
            host_node = hosts[0]
        require(host_node in self.routers, "unknown_ping_host_node")
        replies = []
        tracker = PingTracker(self.routers[host_node], source_address, destination_address)
        original_deliver = self.routers[host_node].deliver
        self.routers[host_node].deliver = lambda packet: replies.append(tracker.accept(packet))
        try:
            tracker.send(payload)
        finally:
            self.routers[host_node].deliver = original_deliver
        require(len(replies) == 1 and replies[0] is not None, "ping_reply_not_received")
        return replies[0]

    def snapshot(self):
        return {
            "schema": TOPOLOGY_SCHEMA,
            "nodes": [node.config.snapshot() for node in self.nodes.values()],
            "links": [router.snapshot()["links"] for router in self.routers.values()],
        }


def load_topology(path):
    path = Path(path).absolute()
    require(path.is_file() and not path.is_symlink(), "invalid_routing_topology_file")
    raw = path.read_bytes()
    require(0 < len(raw) <= 1024 * 1024, "invalid_routing_topology_file")
    try:
        return LocalTopology(json.loads(raw))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid_routing_topology") from error


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--topology", type=Path)
    value.add_argument("--system-ping", action="store_true",
                       help="ping a live kernel route/TUN instead of an in-process topology")
    value.add_argument("--source")
    value.add_argument("--destination", required=True)
    value.add_argument("--payload", default="meshticulum-ping")
    value.add_argument("--count", type=int, default=1)
    value.add_argument("--json", action="store_true")
    args = value.parse_args()
    require((args.topology is not None) != args.system_ping,
            "select_one_ping_mode")
    require(args.topology is None or args.source is not None,
            "topology_ping_source_required")
    require(1 <= args.count <= 20, "invalid_ping_count")
    return args


def system_ping(args, *, runner=subprocess.run, platform=sys.platform):
    try:
        destination = ipaddress.ip_address(args.destination)
    except ValueError as error:
        raise ValueError("invalid_ping_destination") from error
    if args.source is not None:
        try:
            source = ipaddress.ip_address(args.source)
        except ValueError as error:
            raise ValueError("invalid_ping_source") from error
        require(source.version == destination.version, "ping_address_family_mismatch")
    if platform.startswith("linux"):
        command = [
            "ping",
            "-6" if destination.version == 6 else "-4",
            "-c",
            str(args.count),
        ]
        source_option = "-I"
    elif platform.startswith(("darwin", "freebsd", "openbsd", "netbsd")):
        command = [
            "ping6" if destination.version == 6 else "ping",
            "-c",
            str(args.count),
        ]
        source_option = "-S"
    else:
        command = [
            "ping",
            "-6" if destination.version == 6 else "-4",
            "-c",
            str(args.count),
        ]
        source_option = "-I"
    if args.source is not None:
        command.extend((source_option, str(source)))
    command.append(str(destination))
    timeout = getattr(args, "timeout_seconds", args.count * 6 + 5)
    require(type(timeout) in (int, float) and 1 <= timeout <= 300,
            "invalid_ping_timeout")
    result = runner(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return {
        "schema": "meshticulum.kernel-ping.v1",
        "status": "passed" if result.returncode == 0 else "failed",
        "destination": str(destination),
        "source": args.source,
        "count": args.count,
        "command": command,
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "scope": "live_kernel_route_tun_or_other_system_path",
    }


def main():
    args = parser()
    if args.system_ping:
        value = system_ping(args)
        if args.json:
            print(json.dumps(value, sort_keys=True))
        else:
            print(value["stdout"], end="")
            if value["stderr"]:
                print(value["stderr"], end="")
        if value["returncode"] != 0:
            raise SystemExit(value["returncode"])
        return
    topology = load_topology(args.topology)
    reply = topology.ping(
        args.source,
        args.destination,
        payload=args.payload.encode("utf-8"),
    )
    value = {
        "status": "reply",
        "source": reply.source,
        "destination": reply.destination,
        "sequence": reply.sequence,
        "bytes": len(reply.payload),
        "rtt_us": reply.rtt_ns // 1000,
        "link_trace": topology.trace,
        "scope": "in_process_routing_not_radio_or_tun_evidence",
    }
    if args.json:
        print(json.dumps(value, sort_keys=True))
    else:
        print(
            f"reply from {reply.source}: sequence={reply.sequence} "
            f"bytes={len(reply.payload)} time={reply.rtt_ns / 1_000_000:.3f} ms "
            f"hops={len(topology.trace)}"
        )


if __name__ == "__main__":
    main()
