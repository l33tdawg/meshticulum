"""Direct TUN-over-radio endpoint receipt controls."""

import copy
import json

import pytest

from tools.verify_ip_radio_acceptance import load, verify


def records():
    channel = {"channel_id": 7, "state": "closed", "reason": None}
    common = {
        "schema": "meshticulum.ip-radio-service-run.v1",
        "meshticulum_version": "1.0.0b1",
        "grant_digest": "1" * 64,
        "session_id": "2" * 32,
        "generation": "3" * 32,
        "initiator": {"chain_id": "mesh", "agent_id": "a" * 64},
        "responder": {"chain_id": "mesh", "agent_id": "b" * 64},
        "radio_modem": "lora",
        "profile_sha256": "4" * 64,
        "fabric_service": "mrt1",
        "tun_name": "mtc0",
        "link_id": "radio",
        "router": {"counters": {"forwarded": 1, "local": 1}},
        "channel": channel,
        "attempt_journal": {"attempts": 10, "fenced": False},
        "transport": {"state": "complete"},
        "cleanup_completed": True,
    }
    initiator = dict(
        common,
        role="initiator",
        grant_sha256="5" * 64,
        unit="a",
        host_boot_id="00000000-0000-4000-8000-000000000001",
        firmware_identity="mtb1-a",
        interface="usb",
        device_identity_sha256="6" * 64,
        packets_written_to_tun=9,
        bytes_written_to_tun=700,
        packets_sent_to_fabric=8,
        packets_received_from_fabric=9,
        fabric={"role": "client", "channels": [channel]},
    )
    responder = dict(
        common,
        role="responder",
        grant_sha256="7" * 64,
        unit="b",
        host_boot_id="00000000-0000-4000-8000-000000000002",
        firmware_identity="mtb1-b",
        interface="usb",
        device_identity_sha256="8" * 64,
        packets_written_to_tun=8,
        bytes_written_to_tun=800,
        packets_sent_to_fabric=9,
        packets_received_from_fabric=8,
        fabric={"role": "server", "channels": [channel]},
    )
    return initiator, responder


def test_direct_tun_endpoint_pair_passes(tmp_path):
    initiator, responder = records()
    paths = []
    for name, value in (("i.json", initiator), ("r.json", responder)):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        paths.append(path)
    receipt = verify(load(paths[0]), load(paths[1]))
    assert receipt["status"] == "passed"
    assert receipt["packet_counts"]["initiator_to_responder"] == 8
    assert receipt["packet_counts"]["responder_to_initiator"] == 9


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("transport", {"state": "waiting_request"}, "ip_radio_transport_not_complete"),
        ("cleanup_completed", False, "ip_radio_cleanup_not_confirmed"),
        ("packets_sent_to_fabric", 0, "invalid_ip_radio_counter"),
    ],
)
def test_direct_tun_record_rejects_incomplete_endpoint(tmp_path, field, value, error):
    initiator, _ = records()
    initiator[field] = value
    path = tmp_path / "i.json"
    path.write_text(json.dumps(initiator))
    with pytest.raises(SystemExit, match=error):
        load(path)


def test_direct_tun_pair_rejects_packet_accounting_mismatch():
    initiator, responder = records()
    responder["packets_received_from_fabric"] += 1
    with pytest.raises(SystemExit, match="ip_radio_packet_exchange_mismatch"):
        verify(initiator, responder)


def test_dynamic_route_pair_records_safe_mtu_and_message_counts(tmp_path):
    initiator, responder = records()
    for record, sent, received in (
        (initiator, 3, 2),
        (responder, 2, 3),
    ):
        record["tun_mtu"] = 1280
        record["route_channel_closed"] = True
        record["route_advertisements"] = {
            "content_type": "application/vnd.meshticulum.mrta",
            "service": "mrta",
            "sent": sent,
            "link": {"received_advertisements": received},
            "learned": [{"prefix": "fd00::a/128"}],
        }
    paths = []
    for name, value in (("i.json", initiator), ("r.json", responder)):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        paths.append(path)
    receipt = verify(load(paths[0]), load(paths[1]))
    assert receipt["tun_mtu"] == 1280
    assert receipt["dynamic_routes"] is True
    assert receipt["route_advertisements"]["initiator"]["sent"] == 3
