"""Actual IPv4/IPv6 loopback controls for the routed application probe."""

import socket
import subprocess

from meshticulum.routing.application_probe import ApplicationServers, run_probe


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as value:
        value.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        value.bind(("127.0.0.1", 0))
        return value.getsockname()[1]


def ports():
    values = set()
    while len(values) < 3:
        values.add(free_port())
    return tuple(values)


def ping_runner(returncode=0):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            returncode,
            "2 packets transmitted, 2 received\n" if returncode == 0 else "",
            "" if returncode == 0 else "unreachable\n",
        )

    return run


def test_probe_exercises_ipv4_and_ipv6_tcp_http_and_messaging():
    tcp_port, http_port, message_port = ports()
    servers = ApplicationServers(
        ("127.0.0.1", "::1"),
        unit="unit-c",
        tcp_port=tcp_port,
        http_port=http_port,
        message_port=message_port,
    )
    try:
        value = run_probe(
            unit="unit-a",
            peer_unit="unit-c",
            source_ipv4="127.0.0.1",
            source_ipv6="::1",
            destination_ipv4="127.0.0.1",
            destination_ipv6="::1",
            tcp_port=tcp_port,
            http_port=http_port,
            message_port=message_port,
            timeout=5,
            ping_runner=ping_runner(),
        )
        snapshot = servers.snapshot()
    finally:
        servers.close()

    assert value["status"] == "passed"
    assert len(value["tests"]) == 8
    assert {
        (row["family"], row["operation"])
        for row in value["tests"]
    } == {
        (family, operation)
        for family in ("ipv4", "ipv6")
        for operation in ("ping", "tcp_echo", "http", "messaging")
    }
    assert all(row["status"] == "passed" for row in value["tests"])
    assert snapshot["requests"] == {"successes": 6, "failures": 0}


def test_probe_fails_when_kernel_ping_fails():
    tcp_port, http_port, message_port = ports()
    servers = ApplicationServers(
        ("127.0.0.1", "::1"),
        unit="unit-c",
        tcp_port=tcp_port,
        http_port=http_port,
        message_port=message_port,
    )
    try:
        value = run_probe(
            unit="unit-a",
            peer_unit="unit-c",
            source_ipv4="127.0.0.1",
            source_ipv6="::1",
            destination_ipv4="127.0.0.1",
            destination_ipv6="::1",
            tcp_port=tcp_port,
            http_port=http_port,
            message_port=message_port,
            timeout=5,
            ping_runner=ping_runner(returncode=1),
        )
    finally:
        servers.close()

    assert value["status"] == "failed"
    assert {
        row["family"]
        for row in value["tests"]
        if row["operation"] == "ping" and row["status"] == "failed"
    } == {"ipv4", "ipv6"}
