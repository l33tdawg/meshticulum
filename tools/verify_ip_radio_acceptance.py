"""Verify two direct TUN-over-fabric endpoint records as one receipt."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import time


SHA = re.compile(r"[0-9a-f]{64}")
REQUIRED = {
    "schema",
    "meshticulum_version",
    "role",
    "grant_sha256",
    "grant_digest",
    "session_id",
    "generation",
    "unit",
    "host_boot_id",
    "initiator",
    "responder",
    "radio_modem",
    "profile_sha256",
    "firmware_identity",
    "interface",
    "device_identity_sha256",
    "fabric_service",
    "tun_name",
    "link_id",
    "packets_written_to_tun",
    "bytes_written_to_tun",
    "packets_sent_to_fabric",
    "packets_received_from_fabric",
    "router",
    "channel",
    "fabric",
    "attempt_journal",
    "transport",
    "cleanup_completed",
}


def require(value, reason):
    if not value:
        raise SystemExit(reason)


def sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def load(path):
    value = json.loads(Path(path).read_bytes())
    require(
        type(value) is dict
        and REQUIRED <= set(value)
        and set(value) - REQUIRED <= {"routed_packets", "close_requested",
                                      "channel_closed", "transport_complete",
                                      "close_outcome", "tun_mtu",
                                      "route_channel_closed",
                                      "route_advertisements"},
        "invalid_ip_radio_acceptance_record",
    )
    require(
        value["schema"] == "meshticulum.ip-radio-service-run.v1",
        "invalid_ip_radio_acceptance_schema",
    )
    require(value["role"] in ("initiator", "responder"), "invalid_ip_radio_role")
    require(value["cleanup_completed"] is True, "ip_radio_cleanup_not_confirmed")
    require(
        sha(value["grant_sha256"])
        and sha(value["grant_digest"])
        and sha(value["profile_sha256"]),
        "invalid_ip_radio_digest",
    )
    require(
        value["device_identity_sha256"] is None
        or sha(value["device_identity_sha256"]),
        "invalid_ip_radio_device_identity",
    )
    for name in (
        "packets_written_to_tun",
        "bytes_written_to_tun",
        "packets_sent_to_fabric",
        "packets_received_from_fabric",
    ):
        require(type(value[name]) is int and value[name] > 0,
                "invalid_ip_radio_counter")
    journal = value["attempt_journal"]
    require(
        type(journal) is dict
        and journal.get("fenced") is False
        and type(journal.get("attempts")) is int
        and journal["attempts"] > 0,
        "invalid_ip_radio_attempt_journal",
    )
    channel = value["channel"]
    require(
        type(channel) is dict
        and channel.get("state") == "closed"
        and channel.get("reason") is None,
        "ip_radio_channel_not_closed",
    )
    fabric = value["fabric"]
    expected_role = {"initiator": "client", "responder": "server"}[value["role"]]
    require(
        type(fabric) is dict
        and fabric.get("role") == expected_role
        and any(
            row.get("channel_id") == channel.get("channel_id")
            and row.get("state") == "closed"
            for row in fabric.get("channels", [])
            if type(row) is dict
        ),
        "ip_radio_fabric_snapshot_mismatch",
    )
    require(
        type(value["transport"]) is dict
        and value["transport"].get("state") == "complete",
        "ip_radio_transport_not_complete",
    )
    require(
        type(value["tun_name"]) is str
        and type(value["link_id"]) is str
        and type(value["fabric_service"]) is str,
        "invalid_ip_radio_names",
    )
    if "tun_mtu" in value:
        require(
            type(value["tun_mtu"]) is int
            and 1280 <= value["tun_mtu"] <= 1500,
            "invalid_ip_radio_mtu",
        )
    advertisements = value.get("route_advertisements")
    if advertisements is not None:
        require(
            type(advertisements) is dict
            and advertisements.get("content_type")
            == "application/vnd.meshticulum.mrta"
            and type(advertisements.get("service")) is str
            and type(advertisements.get("sent")) is int
            and advertisements["sent"] > 0
            and type(advertisements.get("link")) is dict
            and type(advertisements.get("learned")) is list
            and value.get("route_channel_closed") is True,
            "invalid_ip_radio_route_advertisements",
        )
    return value


def verify(initiator, responder):
    require(
        initiator["role"] == "initiator" and responder["role"] == "responder",
        "wrong_ip_radio_endpoint_roles",
    )
    require(initiator["unit"] != responder["unit"], "duplicate_ip_radio_unit")
    require(
        initiator["host_boot_id"] != responder["host_boot_id"],
        "duplicate_ip_radio_host_boot",
    )
    for name in (
        "meshticulum_version",
        "grant_digest",
        "session_id",
        "generation",
        "initiator",
        "responder",
        "radio_modem",
        "profile_sha256",
        "fabric_service",
        "tun_name",
        "link_id",
    ):
        require(initiator[name] == responder[name],
                "ip_radio_endpoint_mismatch_" + name)
    require(
        initiator.get("tun_mtu") == responder.get("tun_mtu"),
        "ip_radio_endpoint_mismatch_tun_mtu",
    )
    initiator_routes = initiator.get("route_advertisements")
    responder_routes = responder.get("route_advertisements")
    require(
        (initiator_routes is None) == (responder_routes is None),
        "ip_radio_route_mode_mismatch",
    )
    if initiator_routes is not None:
        require(
            initiator_routes["service"] == responder_routes["service"]
            and initiator_routes["content_type"] == responder_routes["content_type"],
            "ip_radio_route_service_mismatch",
        )
    require(
        initiator["packets_sent_to_fabric"] == responder["packets_received_from_fabric"]
        and responder["packets_sent_to_fabric"] == initiator["packets_received_from_fabric"],
        "ip_radio_packet_exchange_mismatch",
    )
    require(
        initiator["packets_written_to_tun"] == responder["packets_sent_to_fabric"]
        and responder["packets_written_to_tun"] == initiator["packets_sent_to_fabric"],
        "ip_radio_tun_delivery_mismatch",
    )
    if (
        initiator["device_identity_sha256"] is not None
        and responder["device_identity_sha256"] is not None
    ):
        require(
            initiator["device_identity_sha256"]
            != responder["device_identity_sha256"],
            "duplicate_ip_radio_usb_identity",
        )
    return {
        "schema": "meshticulum.ip-radio-acceptance.v1",
        "status": "passed",
        "verification_scope": "direct_two_node_local_consistency_only",
        "verified_at_epoch": int(time.time()),
        "claimed_source_commit": None,
        "package_version": initiator["meshticulum_version"],
        "grant_digest": initiator["grant_digest"],
        "session_id": initiator["session_id"],
        "generation": initiator["generation"],
        "tun_name": initiator["tun_name"],
        "tun_mtu": initiator.get("tun_mtu"),
        "link_id": initiator["link_id"],
        "dynamic_routes": initiator_routes is not None,
        "route_advertisements": (
            None
            if initiator_routes is None
            else {
                "initiator": {
                    "sent": initiator_routes["sent"],
                    "received": initiator_routes["link"]["received_advertisements"],
                    "learned_routes": len(initiator_routes["learned"]),
                },
                "responder": {
                    "sent": responder_routes["sent"],
                    "received": responder_routes["link"]["received_advertisements"],
                    "learned_routes": len(responder_routes["learned"]),
                },
            }
        ),
        "packet_counts": {
            "initiator_to_responder": initiator["packets_sent_to_fabric"],
            "responder_to_initiator": responder["packets_sent_to_fabric"],
            "initiator_tun_deliveries": initiator["packets_written_to_tun"],
            "responder_tun_deliveries": responder["packets_written_to_tun"],
        },
        "endpoints": [
            {
                "role": initiator["role"],
                "unit": initiator["unit"],
                "host_boot_id": initiator["host_boot_id"],
                "firmware_identity": initiator["firmware_identity"],
                "device_identity_sha256": initiator["device_identity_sha256"],
                "attempt_journal": initiator["attempt_journal"],
            },
            {
                "role": responder["role"],
                "unit": responder["unit"],
                "host_boot_id": responder["host_boot_id"],
                "firmware_identity": responder["firmware_identity"],
                "device_identity_sha256": responder["device_identity_sha256"],
                "attempt_journal": responder["attempt_journal"],
            },
        ],
        "input_record_sha256": {
            "initiator": hashlib.sha256(json.dumps(
                initiator, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            "responder": hashlib.sha256(json.dumps(
                responder, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
        },
        "cleanup_completed": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("initiator", type=Path)
    parser.add_argument("responder", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    receipt = verify(load(args.initiator), load(args.responder))
    if args.source_commit is not None:
        require(re.fullmatch(r"[0-9a-f]{40}", args.source_commit) is not None,
                "invalid_source_commit")
        receipt["claimed_source_commit"] = args.source_commit
    encoded = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode("ascii")
    if args.output is not None:
        output = args.output.absolute()
        require(not output.exists() and not output.is_symlink(),
                "ip_radio_acceptance_output_exists")
        descriptor = os.open(
            output,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            os.write(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        print(json.dumps({
            "acceptance_sha256": hashlib.sha256(encoded).hexdigest(),
            "output": str(output),
            "status": "passed",
        }, sort_keys=True))
    else:
        print(encoded.decode(), end="")


if __name__ == "__main__":
    main()
