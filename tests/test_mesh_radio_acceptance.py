"""Three-record local consistency controls for physical A-B-C acceptance."""

import json
from pathlib import Path

import pytest

from tools.verify_mesh_radio_acceptance import verify


def leaf(unit, node_id, link_id, local, remote, grant, session):
    return {
        "schema": "meshticulum.ip-radio-service-run.v1",
        "meshticulum_version": "1.0.0b3",
        "role": "initiator",
        "unit": unit,
        "link_id": link_id,
        "grant_digest": grant * 64,
        "session_id": session * 32,
        "generation": session * 32,
        "tun_name": "mtc0",
        "tun_mtu": 1500,
        "fabric_service": "mrt1",
        "packets_sent_to_fabric": 8,
        "packets_received_from_fabric": 8,
        "router": {
            "node_id": node_id * 64,
            "routes": [
                *({"prefix": value, "kind": "local"} for value in local),
                *({"prefix": value, "kind": "link"} for value in remote),
            ],
        },
        "channel": {"state": "closed", "reason": None},
        "route_channel_closed": True,
        "route_advertisements": {
            "learned": [{"prefix": value, "mtu": 1280} for value in remote],
        },
        "attempt_journal": {
            "attempts": 20,
            "fenced": False,
            "recovered_unknown": 0,
        },
        "transport": {"state": "complete"},
        "cleanup_completed": True,
        "close_outcome": "complete",
    }


def records():
    left = leaf(
        "unit-a",
        "a",
        "a-b",
        ("10.44.0.1/32", "fd00::a/128"),
        ("10.44.0.3/32", "fd00::c/128"),
        "1",
        "2",
    )
    right = leaf(
        "unit-c",
        "c",
        "c-b",
        ("10.44.0.3/32", "fd00::c/128"),
        ("10.44.0.1/32", "fd00::a/128"),
        "3",
        "4",
    )

    def relay_peer(link, remote, grant, session, received, sent, mtu):
        return {
            "link_id": link,
            "remote_peer": remote * 64,
            "role": "responder",
            "unit": "unit-b",
            "grant_digest": grant * 64,
            "session_id": session * 32,
            "generation": session * 32,
            "packets_sent_to_fabric": sent,
            "packets_received_from_fabric": received,
            "interface": "usb",
            "device_identity_sha256": "6" * 64,
            "link_mtu": mtu,
            "disconnected": False,
            "data_channel": {"state": "closed", "reason": None},
            "route_channel": {"state": "closed", "reason": None},
            "attempt_journal": {"attempts": 25, "fenced": False},
            "transport": {"state": "complete"},
        }

    relay = {
        "schema": "meshticulum.mesh-radio-service-run.v1",
        "meshticulum_version": "1.0.0b3",
        "node_id": "b" * 64,
        "manifest_sha256": "5" * 64,
        "radio_mode": "shared_usb",
        "tun_name": "mtc0",
        "tun_mtu": 1500,
        "fabric_service": "mrt1",
        "route_service": "mrta",
        "dynamic_routes": True,
        "router": {
            "counters": {"forwarded": 16},
            "icmp_error_sources": {
                "10.44.0.1": 1,
                "10.44.0.3": 1,
                "fd00::a": 1,
                "fd00::c": 1,
            },
        },
        "mesh": {
            "learned": [
                {"prefix": "10.44.0.1/32"},
                {"prefix": "10.44.0.3/32"},
                {"prefix": "fd00::a/128"},
                {"prefix": "fd00::c/128"},
            ],
        },
        "kernel_routes": {
            "installed": [
                "10.44.0.1/32",
                "10.44.0.3/32",
                "fd00::a/128",
                "fd00::c/128",
            ],
            "mtus": {
                "10.44.0.1/32": 1280,
                "10.44.0.3/32": 1280,
                "fd00::a/128": 1280,
                "fd00::c/128": 1280,
            },
        },
        "peers": [
            relay_peer("b-a", "a", "1", "2", 8, 8, 1500),
            relay_peer("b-c", "c", "3", "4", 8, 8, 1280),
        ],
        "close_complete": True,
        "cleanup_completed": True,
    }
    return left, relay, right


def write_records(tmp_path, left, relay, right):
    paths = []
    for name, value in (
        ("left.json", left),
        ("relay.json", relay),
        ("right.json", right),
    ):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        paths.append(path)
    return paths


def applications():
    def application(unit, peer_unit, source_ipv4, source_ipv6, destination_ipv4, destination_ipv6):
        return {
            "schema": "meshticulum.mesh-application-probe.v1",
            "status": "passed",
            "unit": unit,
            "peer_unit": peer_unit,
            "source": {"ipv4": source_ipv4, "ipv6": source_ipv6},
            "destination": {
                "ipv4": destination_ipv4,
                "ipv6": destination_ipv6,
            },
            "ports": {"tcp": 9471, "http": 9472, "messaging": 9473},
            "tests": [
                {
                    "operation": operation,
                    "family": family,
                    "status": "passed",
                }
                for family in ("ipv4", "ipv6")
                for operation in ("ping", "tcp_echo", "http", "messaging")
            ],
            "scope": "application traffic over an already routed IP path; not radio evidence",
        }

    return (
        application("unit-a", "unit-c", "10.44.0.1", "fd00::a", "10.44.0.3", "fd00::c"),
        application("unit-c", "unit-a", "10.44.0.3", "fd00::c", "10.44.0.1", "fd00::a"),
    )


def write_applications(tmp_path, left, right):
    paths = []
    for name, value in (
        ("application-left.json", left),
        ("application-right.json", right),
    ):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        paths.append(path)
    return paths


def verify_records(tmp_path, left, relay, right, left_application=None, right_application=None):
    default_left, default_right = applications()
    paths = write_records(tmp_path, left, relay, right)
    applications_paths = write_applications(
        tmp_path,
        default_left if left_application is None else left_application,
        default_right if right_application is None else right_application,
    )
    return verify(*paths, *applications_paths)


def test_three_record_mesh_acceptance_passes(tmp_path):
    receipt = verify_records(tmp_path, *records())
    assert receipt["schema"] == "meshticulum.mesh-radio-acceptance.v5"
    assert receipt["status"] == "passed"
    assert receipt["topology"]["left_unit"] == "unit-a"
    assert receipt["relay_forwarded_packets"] == 16
    assert receipt["relay_radio_mode"] == "shared_usb"


def test_three_record_mesh_acceptance_rejects_packet_mismatch(tmp_path):
    left, relay, right = records()
    relay["peers"][0]["packets_received_from_fabric"] = 7
    with pytest.raises(SystemExit, match="mesh_relay_leaf_packet_mismatch"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_rejects_missing_kernel_route(tmp_path):
    left, relay, right = records()
    relay["kernel_routes"]["installed"] = ["fd00::a/128"]
    with pytest.raises(SystemExit, match="mesh_relay_kernel_routes_missing"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_rejects_wrong_path_mtu(tmp_path):
    left, relay, right = records()
    left["route_advertisements"]["learned"][0]["mtu"] = 1400
    with pytest.raises(SystemExit, match="mesh_path_mtu_mismatch"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_requires_ipv4_and_ipv6(tmp_path):
    left, relay, right = records()
    left["router"]["routes"] = [
        row for row in left["router"]["routes"]
        if not row["prefix"].startswith("10.")
    ]
    with pytest.raises(SystemExit, match="mesh_ipv4_and_ipv6_local_addresses_required"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_requires_pmtu_errors_both_directions(tmp_path):
    left, relay, right = records()
    del relay["router"]["icmp_error_sources"]["fd00::c"]
    with pytest.raises(SystemExit, match="mesh_right_icmp_pmtu_error_missing"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_requires_kernel_path_mtu(tmp_path):
    left, relay, right = records()
    relay["kernel_routes"]["mtus"]["fd00::c/128"] = 1500
    with pytest.raises(SystemExit, match="mesh_relay_kernel_path_mtu_mismatch"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_requires_all_application_tests(tmp_path):
    left, relay, right = records()
    left_application, right_application = applications()
    left_application["tests"] = [
        row for row in left_application["tests"]
        if row["operation"] != "http"
    ]
    with pytest.raises(SystemExit, match="mesh_application_acceptance_incomplete"):
        verify_records(
            tmp_path,
            left,
            relay,
            right,
            left_application,
            right_application,
        )


def test_three_record_mesh_acceptance_requires_correct_application_units(tmp_path):
    left, relay, right = records()
    left_application, right_application = applications()
    left_application["peer_unit"] = "unit-b"
    with pytest.raises(SystemExit, match="mesh_left_to_right_application_unit_mismatch"):
        verify_records(
            tmp_path,
            left,
            relay,
            right,
            left_application,
            right_application,
        )


def test_three_record_mesh_acceptance_requires_one_shared_radio_identity(tmp_path):
    left, relay, right = records()
    relay["peers"][1]["device_identity_sha256"] = "7" * 64
    with pytest.raises(SystemExit, match="mesh_relay_shared_radio_identity_mismatch"):
        verify_records(tmp_path, left, relay, right)


def test_three_record_mesh_acceptance_requires_distinct_independent_radios(tmp_path):
    left, relay, right = records()
    relay["radio_mode"] = "independent_usb"
    with pytest.raises(SystemExit, match="mesh_relay_independent_radio_identity_mismatch"):
        verify_records(tmp_path, left, relay, right)
