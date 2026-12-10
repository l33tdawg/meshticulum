"""Multi-peer live service command-line and link coordination controls."""

import sys
from types import SimpleNamespace

import pytest

import ip_radio_multi_service
from meshticulum.bench.wire import WireError
from meshticulum.routing import (
    MeshRouteRuntime,
    PacketRouter,
    PacketStream,
    RouteTable,
    RoutedPacket,
    echo_request,
)


REQUIRED = (
    "--config", "node.json",
    "--peers-manifest", "peers.json",
    "--peers-manifest-sha256", "1" * 64,
)


def parse(monkeypatch, *extra):
    monkeypatch.setattr(
        sys,
        "argv",
        ["ip_radio_multi_service.py", *REQUIRED, *extra],
    )
    return ip_radio_multi_service.parser()


def test_multi_service_defaults_to_safe_multi_peer_runtime(monkeypatch):
    args = parse(monkeypatch)
    assert args.mtu == 1500
    assert args.dynamic_routes is False
    assert args.install_learned_routes is False
    assert args.peer_startup_seconds == 20
    assert args.close_grace_seconds == 20


def test_multi_service_accepts_dynamic_kernel_route_sync(monkeypatch):
    args = parse(
        monkeypatch,
        "--dynamic-routes",
        "--install-learned-routes",
        "--route-advertisement-seconds", "2",
        "--route-hold-seconds", "9",
    )
    assert args.dynamic_routes is True
    assert args.install_learned_routes is True


def test_multi_service_selects_shared_radio_for_one_usb_device():
    same = [
        SimpleNamespace(
            interface="usb",
            device="/dev/serial/by-id/shared",
            usb_serial="shared",
        ),
        SimpleNamespace(
            interface="usb",
            device="/dev/serial/by-id/shared",
            usb_serial="shared",
        ),
    ]
    separate = [
        same[0],
        SimpleNamespace(
            interface="usb",
            device="/dev/serial/by-id/other",
            usb_serial="other",
        ),
    ]
    mixed = [
        same[0],
        SimpleNamespace(interface="hat"),
    ]
    assert ip_radio_multi_service._shared_radio(same) is True
    assert ip_radio_multi_service._shared_radio(separate) is False
    assert ip_radio_multi_service._shared_radio(mixed) is False


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        (("--mtu", "1279"), "invalid_mesh_mtu"),
        (("--peer-startup-seconds", "4"), "invalid_mesh_peer_startup"),
        (("--close-grace-seconds", "4"), "invalid_mesh_close_grace"),
        (("--poll-interval-seconds", "0"), "invalid_mesh_poll_interval"),
        (
            ("--install-learned-routes",),
            "learned_route_installation_requires_dynamic_routes",
        ),
    ],
)
def test_multi_service_refuses_unsafe_runtime_bounds(
    monkeypatch,
    arguments,
    error,
):
    with pytest.raises(WireError, match=error):
        parse(monkeypatch, *arguments)


def test_server_links_wait_for_data_and_route_channels(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")

    class Channel:
        ready = True

        def __init__(self, content_type):
            self.content_type = content_type
            self.pending = bytearray()
            self.sent = []

        @property
        def buffered_receive_bytes(self):
            return len(self.pending)

        def send(self, data):
            self.sent.append(data)

        def recv(self):
            value = bytes(self.pending)
            self.pending.clear()
            return value

        def finish(self):
            pass

        @property
        def closed(self):
            return False

    table = RouteTable()
    table.add_local("fd00::b")
    router = PacketRouter(b"b" * 32, table, deliver=lambda packet: None)
    mesh = MeshRouteRuntime(
        router,
        dynamic_routes=True,
        clock_ms=lambda: 1000,
        clock=lambda: 1.0,
    )
    state = ip_radio_multi_service.PeerState(
        spec=SimpleNamespace(link_id="b-a"),
        args=None,
        runtime=None,
        remote_peer=b"a" * 32,
        fabric=None,
        mesh=mesh,
        data_channel=Channel(ip_radio_multi_service.MESH_CONTENT_TYPE),
    )
    queued = RoutedPacket(
        b"q" * 16,
        b"a" * 32,
        echo_request(
            "fd00::a",
            "fd00::b",
            identifier=1,
            sequence=1,
        ),
    )
    state.pending_data.extend(PacketStream().encode(queued.encode()))
    ip_radio_multi_service._build_links(state, mesh)
    assert state.packet_link is None
    assert state.pending_data

    state.route_channel = Channel(ip_radio_multi_service.ROUTE_CONTENT_TYPE)
    ip_radio_multi_service._build_links(state, mesh)
    assert state.packet_link is not None
    assert state.advertisement_link is not None
    assert router.links["b-a"].peer == b"a" * 32
    assert not state.pending_data
