# SPDX-License-Identifier: Apache-2.0
"""Verify two hardware records as one accepted MFP1 fabric connection."""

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
    "channel_id",
    "request_content_type",
    "response_content_type",
    "request_bytes",
    "request_sha256",
    "response_bytes",
    "response_sha256",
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
        and set(value) - REQUIRED <= {"request_output", "response_output"},
        "invalid_fabric_acceptance_record",
    )
    require(
        value["schema"] == "meshticulum.fabric-hardware-run.v1",
        "invalid_fabric_acceptance_schema",
    )
    require(value["meshticulum_version"] == "1.0.0b1", "wrong_candidate_version")
    require(value["cleanup_completed"] is True, "cleanup_not_confirmed")
    require(
        sha(value["grant_sha256"])
        and sha(value["grant_digest"])
        and sha(value["profile_sha256"])
        and sha(value["request_sha256"])
        and sha(value["response_sha256"]),
        "invalid_fabric_acceptance_digest",
    )
    require(
        value["device_identity_sha256"] is None
        or sha(value["device_identity_sha256"]),
        "invalid_device_identity",
    )
    require(
        type(value["firmware_identity"]) is str
        and bool(value["firmware_identity"]),
        "invalid_firmware_identity",
    )
    require(
        type(value["channel_id"]) is int
        and 0 < value["channel_id"] <= 0xFFFFFFFF,
        "invalid_fabric_channel",
    )
    require(
        type(value["request_bytes"]) is int
        and value["request_bytes"] > 0
        and type(value["response_bytes"]) is int
        and value["response_bytes"] > 0,
        "invalid_fabric_message_size",
    )
    channel = value["channel"]
    require(
        type(channel) is dict
        and channel.get("channel_id") == value["channel_id"]
        and channel.get("service") == value["fabric_service"]
        and channel.get("state") == "closed"
        and channel.get("reason") is None,
        "fabric_channel_not_closed",
    )
    fabric = value["fabric"]
    expected_fabric_role = {
        "initiator": "client",
        "responder": "server",
    }.get(value["role"])
    require(
        type(fabric) is dict
        and expected_fabric_role is not None
        and fabric.get("role") == expected_fabric_role
        and type(fabric.get("channels")) is list
        and any(
            row.get("channel_id") == value["channel_id"]
            and row.get("state") == "closed"
            for row in fabric["channels"]
            if type(row) is dict
        ),
        "fabric_snapshot_mismatch",
    )
    journal = value["attempt_journal"]
    require(
        type(journal) is dict
        and journal.get("fenced") is False
        and type(journal.get("attempts")) is int
        and journal["attempts"] > 0,
        "invalid_attempt_journal",
    )
    transport = value["transport"]
    require(
        type(transport) is dict and transport.get("state") == "complete",
        "transport_not_complete",
    )
    return value


def verify(client, server):
    require(
        client["role"] == "initiator" and server["role"] == "responder",
        "wrong_endpoint_roles",
    )
    require(client["unit"] != server["unit"], "duplicate_endpoint_units")
    require(
        client["host_boot_id"] != server["host_boot_id"],
        "duplicate_host_boot_identity",
    )
    for field in (
        "meshticulum_version",
        "grant_digest",
        "session_id",
        "generation",
        "initiator",
        "responder",
        "radio_modem",
        "profile_sha256",
        "fabric_service",
        "channel_id",
        "request_content_type",
        "response_content_type",
        "request_bytes",
        "request_sha256",
        "response_bytes",
        "response_sha256",
    ):
        require(client[field] == server[field], "endpoint_mismatch_" + field)
    if (
        client["device_identity_sha256"] is not None
        and server["device_identity_sha256"] is not None
    ):
        require(
            client["device_identity_sha256"] != server["device_identity_sha256"],
            "duplicate_usb_device_identity",
        )
    return {
        "schema": "meshticulum.fabric-hardware-acceptance.v1",
        "status": "passed",
        "verification_scope": "local_consistency_only_not_signed_device_attestation",
        "verified_at_epoch": int(time.time()),
        "claimed_source_commit": None,
        "package_version": client["meshticulum_version"],
        "grant_digest": client["grant_digest"],
        "session_id": client["session_id"],
        "generation": client["generation"],
        "initiator": client["initiator"],
        "responder": client["responder"],
        "fabric_service": client["fabric_service"],
        "channel_id": client["channel_id"],
        "endpoints": [
            {
                "unit": client["unit"],
                "host_boot_id": client["host_boot_id"],
                "interface": client["interface"],
                "firmware_identity": client["firmware_identity"],
                "device_identity_sha256": client["device_identity_sha256"],
                "attempt_journal": client["attempt_journal"],
            },
            {
                "unit": server["unit"],
                "host_boot_id": server["host_boot_id"],
                "interface": server["interface"],
                "firmware_identity": server["firmware_identity"],
                "device_identity_sha256": server["device_identity_sha256"],
                "attempt_journal": server["attempt_journal"],
            },
        ],
        "request": {
            "bytes": client["request_bytes"],
            "content_type": client["request_content_type"],
            "sha256": client["request_sha256"],
        },
        "response": {
            "bytes": client["response_bytes"],
            "content_type": client["response_content_type"],
            "sha256": client["response_sha256"],
        },
        "input_record_sha256": {
            "initiator": hashlib.sha256(
                json.dumps(
                    client,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
            "responder": hashlib.sha256(
                json.dumps(
                    server,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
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
        require(
            re.fullmatch(r"[0-9a-f]{40}", args.source_commit) is not None,
            "invalid_source_commit",
        )
        receipt["claimed_source_commit"] = args.source_commit
    encoded = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode("ascii")
    if args.output is not None:
        output = args.output.absolute()
        require(
            not output.exists() and not output.is_symlink(),
            "acceptance_output_exists",
        )
        descriptor = os.open(
            output,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                require(written > 0, "acceptance_write_failed")
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    print(json.dumps({
        "status": "passed",
        "acceptance_sha256": hashlib.sha256(encoded).hexdigest(),
        "output": None if args.output is None else str(args.output.absolute()),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
