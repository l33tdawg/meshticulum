"""Bounded live TUN service command-line controls."""

import sys

import pytest

import ip_radio_service
from meshticulum.bench.wire import WireError


REQUIRED = (
    "--config", "node.json",
    "--grant-directory", "grant",
    "--grant-sha256", "1" * 64,
    "--admission", "admission.json",
    "--admission-sha256", "2" * 64,
    "--firmware-source", "firmware.bin",
    "--firmware-source-sha256", "3" * 64,
    "--unit", "a",
    "--interface", "usb",
    "--device", "/dev/ttyACM0",
    "--usb-serial", "ABC123",
)


def parse(monkeypatch, *extra):
    monkeypatch.setattr(sys, "argv", ["ip_radio_service.py", *REQUIRED, *extra])
    return ip_radio_service.parser()


def test_service_defaults_to_safe_kernel_mtu_without_dynamic_routes(monkeypatch):
    args = parse(monkeypatch)
    assert args.mtu == 1500
    assert args.link_id is None
    assert args.dynamic_routes is False
    assert args.poll_interval_seconds == 1.0


def test_service_accepts_explicit_dynamic_route_link(monkeypatch):
    args = parse(
        monkeypatch,
        "--mtu", "1280",
        "--link-id", "a-b",
        "--dynamic-routes",
        "--install-learned-routes",
        "--route-advertisement-seconds", "2",
        "--route-hold-seconds", "9",
    )
    assert args.mtu == 1280
    assert args.link_id == "a-b"
    assert args.dynamic_routes is True
    assert args.install_learned_routes is True


def test_service_refuses_route_hold_shorter_than_three_intervals(monkeypatch):
    with pytest.raises(WireError, match="invalid_route_advertisement_hold"):
        parse(
            monkeypatch,
            "--dynamic-routes",
            "--route-advertisement-seconds", "4",
            "--route-hold-seconds", "11",
        )
