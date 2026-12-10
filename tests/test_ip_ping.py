"""Address/route configuration and ICMP ping controls; no radio or TUN."""

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from meshticulum.routing import (
    FabricPacketLink,
    LinuxLearnedRouteManager,
    LocalTopology,
    PacketStream,
    OverlayConfig,
    PingTracker,
    RoutedPacket,
    configure_linux_tun,
    echo_reply,
    echo_request,
    parse_echo,
)
from meshticulum.routing.packet import RoutedPacket as RoutedPacketClass
from meshticulum.routing.router import PacketRouter, RouteTable, RoutingLink
from meshticulum.routing.icmp import MAX_ECHO_PAYLOAD_BYTES
from meshticulum.routing.ping import system_ping
from meshticulum.transport import TransportError


ROOT = Path(__file__).resolve().parents[1]
NODE_A = "61" * 32
NODE_B = "62" * 32
NODE_C = "63" * 32
NODE_A_BYTES = bytes.fromhex(NODE_A)
NODE_B_BYTES = bytes.fromhex(NODE_B)


def topology():
    return {
        "schema": "meshticulum.routing-topology.v1",
        "nodes": [
            {
                "node_id": NODE_A,
                "addresses": ["fd00::a", "10.42.0.1"],
                "routes": [{
                    "prefix": "fd00::c/128",
                    "kind": "link",
                    "link_id": "a-b",
                    "next_hop": NODE_B,
                    "metric": 0,
                }, {
                    "prefix": "10.42.0.3/32",
                    "kind": "link",
                    "link_id": "a-b",
                    "next_hop": NODE_B,
                    "metric": 0,
                }],
            },
            {
                "node_id": NODE_B,
                "addresses": ["fd00::b", "10.42.0.2"],
                "routes": [{
                    "prefix": "fd00::a/128",
                    "kind": "link",
                    "link_id": "b-a",
                    "next_hop": NODE_A,
                    "metric": 0,
                }, {
                    "prefix": "fd00::c/128",
                    "kind": "link",
                    "link_id": "b-c",
                    "next_hop": NODE_C,
                    "metric": 0,
                }, {
                    "prefix": "10.42.0.1/32",
                    "kind": "link",
                    "link_id": "b-a",
                    "next_hop": NODE_A,
                    "metric": 0,
                }, {
                    "prefix": "10.42.0.3/32",
                    "kind": "link",
                    "link_id": "b-c",
                    "next_hop": NODE_C,
                    "metric": 0,
                }],
            },
            {
                "node_id": NODE_C,
                "addresses": ["fd00::c", "10.42.0.3"],
                "routes": [{
                    "prefix": "fd00::a/128",
                    "kind": "link",
                    "link_id": "c-b",
                    "next_hop": NODE_B,
                    "metric": 0,
                }, {
                    "prefix": "10.42.0.1/32",
                    "kind": "link",
                    "link_id": "c-b",
                    "next_hop": NODE_B,
                    "metric": 0,
                }],
            },
        ],
        "links": [
            {
                "from_node": NODE_A,
                "to_node": NODE_B,
                "from_link_id": "a-b",
                "to_link_id": "b-a",
            },
            {
                "from_node": NODE_B,
                "to_node": NODE_C,
                "from_link_id": "b-c",
                "to_link_id": "c-b",
            },
        ],
    }


@pytest.mark.parametrize(
    ("source", "destination", "version"),
    [
        ("10.42.0.1", "10.42.0.3", 4),
        ("fd00::a", "fd00::c", 6),
    ],
)
def test_icmp_echo_request_and_reply_validate(source, destination, version):
    request = echo_request(
        source,
        destination,
        identifier=7,
        sequence=9,
        payload=b"ping-data",
    )
    parsed = parse_echo(request)
    assert parsed.version == version
    assert parsed.request and str(parsed.source) == source
    assert parsed.payload == b"ping-data"
    reply = echo_reply(request)
    parsed_reply = parse_echo(reply)
    assert not parsed_reply.request
    assert str(parsed_reply.source) == destination
    assert str(parsed_reply.destination) == source


def test_icmp_rejects_malformed_checksum_and_oversize_payload():
    request = bytearray(echo_request(
        "fd00::a", "fd00::c", identifier=1, sequence=1, payload=b"x"
    ))
    request[-1] ^= 1
    with pytest.raises(TransportError, match="invalid_icmp_echo"):
        parse_echo(bytes(request))
    with pytest.raises(TransportError, match="invalid_icmp_payload"):
        echo_request(
            "fd00::a",
            "fd00::c",
            identifier=1,
            sequence=1,
            payload=b"x" * (MAX_ECHO_PAYLOAD_BYTES + 1),
        )


def test_packet_stream_preserves_frames_across_arbitrary_fragmentation():
    stream = PacketStream()
    first = b"a" * 80
    second = b"b" * 120
    encoded = stream.encode(first) + stream.encode(second)
    decoded = []
    for byte in encoded:
        decoded.extend(stream.feed(bytes([byte])))
    assert decoded == [first, second]
    assert stream.buffered_bytes == 0


def test_packet_stream_refuses_invalid_lengths():
    stream = PacketStream()
    with pytest.raises(TransportError, match="invalid_packet_stream_data"):
        stream.feed(b"")
    with pytest.raises(TransportError, match="invalid_packet_stream_length"):
        stream.feed(b"\0\0")


@pytest.mark.parametrize(
    ("source", "destination"),
    [
        ("10.42.0.1", "10.42.0.3"),
        ("fd00::a", "fd00::c"),
    ],
)
def test_local_topology_pings_three_nodes(source, destination):
    routed = LocalTopology(topology())
    reply = routed.ping(source, destination, payload=b"mesh")
    assert reply.payload == b"mesh"
    assert reply.source == destination
    assert reply.destination == source
    assert [row["link_id"] for row in routed.trace] == [
        "a-b", "b-c", "c-b", "b-a",
    ]


def test_ping_tracker_refuses_unsolicited_reply():
    from meshticulum.routing.router import PacketRouter, RouteTable

    router = PacketRouter(b"a" * 32, RouteTable(), deliver=lambda _packet: None)
    tracker = PingTracker(router, "fd00::a", "fd00::b")
    request = echo_request("fd00::b", "fd00::a", identifier=1, sequence=1)
    with pytest.raises(TransportError, match="unexpected_ping_reply"):
        tracker.accept(RoutedPacket(b"r" * 16, b"b" * 32, echo_reply(request)))


def test_overlay_config_and_cli_manage_addresses_and_routes(tmp_path):
    config = tmp_path / "node.json"
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    commands = [
        ["init", "--config", str(config), "--node-id", NODE_A],
        ["address", "add", "--config", str(config), "fd00::a"],
        ["address", "add", "--config", str(config), "10.42.0.1"],
        [
            "route", "add", "--config", str(config),
            "fd00::c/128", "--link", "a-b", "--next-hop", NODE_B,
            "--mtu", "1280",
        ],
    ]
    for command in commands:
        result = subprocess.run(
            [sys.executable, "-m", "meshticulum.routing.cli", *command],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
    value = OverlayConfig.from_dict(json.loads(config.read_text()))
    assert value.addresses == ("10.42.0.1", "fd00::a")
    assert value.routes[0].link_id == "a-b"
    assert value.routes[0].mtu == 1280
    shown = subprocess.run(
        [sys.executable, "-m", "meshticulum.routing.cli", "show", "--config", str(config)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert shown.returncode == 0
    assert any(
        route["prefix"] == "fd00::c/128"
        for route in json.loads(shown.stdout)["resolved_routes"]
    )


def test_ping_cli_reports_link_trace(tmp_path):
    path = tmp_path / "topology.json"
    path.write_text(json.dumps(topology()))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "meshticulum.routing.ping",
            "--topology",
            str(path),
            "--source",
            "fd00::a",
            "--destination",
            "fd00::c",
            "--payload",
            "hello mesh",
            "--json",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["status"] == "reply"
    assert value["bytes"] == 10
    assert value["link_trace"] == [
        {"from": NODE_A, "to": NODE_B, "link_id": "a-b"},
        {"from": NODE_B, "to": NODE_C, "link_id": "b-c"},
        {"from": NODE_C, "to": NODE_B, "link_id": "c-b"},
        {"from": NODE_B, "to": NODE_A, "link_id": "b-a"},
    ]


def test_system_ping_uses_live_kernel_route_with_bounded_arguments():
    commands = []

    class Completed:
        returncode = 0
        stdout = "64 bytes from fd44::b: icmp_seq=1 ttl=64 time=4 ms\n"
        stderr = ""

    def runner(command, **kwargs):
        commands.append(command)
        assert kwargs["timeout"] == 11
        return Completed()

    value = system_ping(
        SimpleNamespace(
            destination="fd44::b",
            source="fd44::a",
            count=1,
        ),
        runner=runner,
        platform="linux",
    )
    assert value["status"] == "passed"
    assert commands == [
        ["ping", "-6", "-c", "1", "-I", "fd44::a", "fd44::b"],
    ]


@pytest.mark.parametrize(
    ("destination", "expected"),
    [
        ("10.44.0.2", ["ping", "-c", "2", "-S", "10.44.0.1", "10.44.0.2"]),
        ("fd44::b", ["ping6", "-c", "2", "-S", "fd44::a", "fd44::b"]),
    ],
)
def test_system_ping_uses_darwin_source_option(destination, expected):
    commands = []

    class Completed:
        returncode = 0
        stdout = "reply\n"
        stderr = ""

    def runner(command, **kwargs):
        commands.append(command)
        return Completed()

    source = "10.44.0.1" if "." in destination else "fd44::a"
    value = system_ping(
        SimpleNamespace(
            destination=destination,
            source=source,
            count=2,
        ),
        runner=runner,
        platform="darwin",
    )

    assert value["status"] == "passed"
    assert commands == [expected]


def test_fabric_packet_link_carries_framed_mrt1_packets():
    class Channel:
        ready = True

        def __init__(self):
            self.sent = []
            self.input = bytearray()

        @property
        def buffered_receive_bytes(self):
            return len(self.input)

        def send(self, value):
            self.sent.append(value)

        def recv(self):
            assert self.input
            value = bytes(self.input)
            self.input.clear()
            return value

    channel = Channel()
    delivered = []
    table = RouteTable()
    table.add_local("fd00::a")
    router = PacketRouter(NODE_A_BYTES, table, deliver=delivered.append)
    link = FabricPacketLink(
        router,
        channel,
        link_id="a-b",
        peer=NODE_B_BYTES,
    )
    outgoing = RoutedPacketClass(
        b"o" * 16,
        NODE_A_BYTES,
        echo_request("fd00::a", "fd00::b", identifier=1, sequence=1),
    )
    table.add_route("fd00::b/128", "a-b", NODE_B_BYTES)
    router.send(outgoing.ip_packet, packet_id=b"x" * 16)
    assert len(channel.sent) == 1
    assert PacketStream().feed(channel.sent[0]) == [outgoing.__class__(
        bytes.fromhex("78" * 16),
        NODE_A_BYTES,
        outgoing.ip_packet,
    ).encode()]
    incoming = RoutedPacketClass(
        b"i" * 16,
        NODE_B_BYTES,
        echo_request("fd00::b", "fd00::a", identifier=1, sequence=2),
    )
    channel.input.extend(link.stream.encode(incoming.encode()))
    assert link.drain() == len(incoming.encode()) + 2
    assert delivered == [incoming]
    assert link.drain() == 0


def test_linux_tun_configuration_builds_bounded_address_and_route_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    config = OverlayConfig(
        NODE_A_BYTES,
        ("fd00::a", "10.42.0.1"),
    ).add_route("fd00::b/128", "a-b", NODE_B_BYTES, metric=3)
    commands = []

    class Completed:
        returncode = 0

    def runner(command, **kwargs):
        commands.append(command)
        assert kwargs["timeout"] == 10
        return Completed()

    result = configure_linux_tun(
        "mtc0",
        config,
        ip_command="/usr/bin/ip",
        runner=runner,
    )
    assert result[-1][0] == "-6"
    assert commands == [
        ["/usr/bin/ip", "link", "set", "dev", "mtc0", "mtu", "1500", "up"],
        ["/usr/bin/ip", "-4", "address", "add", "10.42.0.1/32", "dev", "mtc0"],
        ["/usr/bin/ip", "-6", "address", "add", "fd00::a/128", "dev", "mtc0"],
        ["/usr/bin/ip", "-6", "route", "add", "fd00::b/128", "dev", "mtc0", "mtu", "1500", "metric", "3"],
    ]


def test_linux_tun_configuration_refuses_unsafe_mtu(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    config = OverlayConfig(NODE_A_BYTES, ("fd00::a",))
    with pytest.raises(TransportError, match="invalid_linux_tun_mtu"):
        configure_linux_tun(
            "mtc0",
            config,
            mtu=1501,
            ip_command="/usr/bin/ip",
            runner=lambda *args, **kwargs: None,
        )


def test_learned_route_manager_mirrors_and_withdraws_prefixes(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    commands = []

    class Completed:
        returncode = 0

    def runner(command, **kwargs):
        commands.append(command)
        assert kwargs["timeout"] == 10
        return Completed()

    manager = LinuxLearnedRouteManager(
        "mtc0",
        ip_command="/usr/bin/ip",
        runner=runner,
    )
    assert manager.sync(["fd00::a/128", "10.42.0.1/32"]) == {
        "added": ["10.42.0.1/32", "fd00::a/128"],
        "removed": [],
    }
    assert manager.sync([]) == {
        "added": [],
        "removed": ["10.42.0.1/32", "fd00::a/128"],
    }
    assert commands == [
        ["/usr/bin/ip", "-4", "route", "replace", "10.42.0.1/32", "dev", "mtc0", "mtu", "1500", "metric", "10"],
        ["/usr/bin/ip", "-6", "route", "replace", "fd00::a/128", "dev", "mtc0", "mtu", "1500", "metric", "10"],
        ["/usr/bin/ip", "-4", "route", "del", "10.42.0.1/32", "dev", "mtc0", "mtu", "1500", "metric", "10"],
        ["/usr/bin/ip", "-6", "route", "del", "fd00::a/128", "dev", "mtc0", "mtu", "1500", "metric", "10"],
    ]


def test_learned_route_manager_refuses_default_route(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    manager = LinuxLearnedRouteManager(
        "mtc0",
        ip_command="/usr/bin/ip",
        runner=lambda *args, **kwargs: SimpleNamespace(returncode=0),
    )
    with pytest.raises(TransportError, match="invalid_learned_route"):
        manager.sync(["0.0.0.0/0"])


def test_learned_route_manager_replaces_mtu_and_reports_kernel_mtus(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    commands = []

    class Completed:
        returncode = 0

    def runner(command, **kwargs):
        commands.append(command)
        return Completed()

    manager = LinuxLearnedRouteManager(
        "mtc0",
        ip_command="/usr/bin/ip",
        runner=runner,
    )
    manager.sync([{"prefix": "fd00::c/128", "mtu": 1280}])
    manager.sync([{"prefix": "fd00::c/128", "mtu": 1400}])
    assert commands == [
        ["/usr/bin/ip", "-6", "route", "replace", "fd00::c/128", "dev", "mtc0", "mtu", "1280", "metric", "10"],
        ["/usr/bin/ip", "-6", "route", "replace", "fd00::c/128", "dev", "mtc0", "mtu", "1400", "metric", "10"],
    ]
    assert manager.snapshot()["mtus"] == {"fd00::c/128": 1400}


def test_learned_route_manager_clamps_path_mtu_to_tun(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    commands = []

    class Completed:
        returncode = 0

    manager = LinuxLearnedRouteManager(
        "mtc0",
        interface_mtu=1280,
        ip_command="/usr/bin/ip",
        runner=lambda command, **kwargs: (
            commands.append(command),
            Completed(),
        )[1],
    )
    manager.sync([{"prefix": "fd00::c/128", "mtu": 1500}])
    assert commands == [
        ["/usr/bin/ip", "-6", "route", "replace", "fd00::c/128", "dev", "mtc0", "mtu", "1280", "metric", "10"],
    ]
