"""Address/route configuration and ICMP ping controls; no radio or TUN."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from meshticulum.routing import (
    LocalTopology,
    OverlayConfig,
    PingTracker,
    RoutedPacket,
    echo_reply,
    echo_request,
    parse_echo,
)
from meshticulum.routing.icmp import MAX_ECHO_PAYLOAD_BYTES
from meshticulum.transport import TransportError


ROOT = Path(__file__).resolve().parents[1]
NODE_A = "61" * 32
NODE_B = "62" * 32
NODE_C = "63" * 32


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
