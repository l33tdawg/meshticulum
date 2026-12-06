# SPDX-License-Identifier: Apache-2.0
"""Verify two hardware message-service results as one accepted MTP1 exchange."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import time


SHA = re.compile(r"[0-9a-f]{64}")
REQUIRED = {
    "schema", "meshticulum_version", "role", "grant_sha256", "grant_digest",
    "session_id", "generation", "unit", "host_boot_id", "initiator",
    "responder", "radio_modem", "profile_sha256", "firmware_identity",
    "interface", "device_identity_sha256", "request_message_id",
    "response_message_id", "correlation_id", "request_flow_id",
    "response_flow_id", "request_bytes", "request_content_type",
    "request_sha256", "response_bytes", "response_content_type",
    "response_sha256", "attempt_journal", "transport", "cleanup_completed",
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
        "invalid_acceptance_record",
    )
    require(value["schema"] == "meshticulum.transport-hardware-run.v1", "invalid_acceptance_schema")
    require(value["meshticulum_version"] == "1.0.0b1", "wrong_candidate_version")
    require(type(value["firmware_identity"]) is str and bool(value["firmware_identity"]),
            "invalid_firmware_identity")
    require(value["cleanup_completed"] is True, "cleanup_not_confirmed")
    require(sha(value["grant_sha256"]) and sha(value["grant_digest"])
            and sha(value["profile_sha256"]) and sha(value["request_sha256"])
            and sha(value["response_sha256"]), "invalid_acceptance_digest")
    require(value["device_identity_sha256"] is None or sha(value["device_identity_sha256"]),
            "invalid_device_identity")
    require(type(value["request_bytes"]) is int and value["request_bytes"] >= 0
            and type(value["response_bytes"]) is int and value["response_bytes"] >= 0,
            "invalid_message_size")
    request_flow, response_flow = value["request_flow_id"], value["response_flow_id"]
    require(type(request_flow) is int and request_flow > 0 and request_flow % 2 == 1
            and response_flow == request_flow + 1, "invalid_flow_pair")
    journal = value["attempt_journal"]
    require(type(journal) is dict and journal.get("fenced") is False
            and type(journal.get("attempts")) is int and journal["attempts"] > 0,
            "invalid_attempt_journal")
    transport = value["transport"]
    require(type(transport) is dict and transport.get("state") == "complete",
            "transport_not_complete")
    return value


def verify(client, server):
    require(client["role"] == "initiator" and server["role"] == "responder",
            "wrong_endpoint_roles")
    require(client["unit"] != server["unit"], "duplicate_endpoint_units")
    for field in (
        "meshticulum_version", "grant_digest", "session_id",
        "generation", "initiator", "responder", "radio_modem", "profile_sha256",
        "request_flow_id", "response_flow_id",
        "request_message_id", "response_message_id", "correlation_id",
        "request_bytes", "request_content_type", "request_sha256",
        "response_bytes", "response_content_type", "response_sha256",
    ):
        require(client[field] == server[field], "endpoint_mismatch_" + field)
    require(client["correlation_id"] == client["request_message_id"],
            "correlation_not_bound_to_request")
    require(client["response_message_id"] != client["request_message_id"],
            "response_reused_request_message_id")
    if client["device_identity_sha256"] is not None and server["device_identity_sha256"] is not None:
        require(client["device_identity_sha256"] != server["device_identity_sha256"],
                "duplicate_usb_device_identity")
    return {
        "schema": "meshticulum.transport-hardware-acceptance.v1",
        "status": "passed",
        "verification_scope": "local_consistency_only_not_signed_device_attestation",
        "verified_at_epoch": int(time.time()),
        "claimed_source_commit": None,
        "package_version": client["meshticulum_version"],
        "grant_sha256": client["grant_sha256"],
        "grant_digest": client["grant_digest"],
        "session_id": client["session_id"],
        "generation": client["generation"],
        "initiator": client["initiator"],
        "responder": client["responder"],
        "endpoints": [
            {
                "unit": client["unit"],
                "interface": client["interface"],
                "firmware_identity": client["firmware_identity"],
                "device_identity_sha256": client["device_identity_sha256"],
                "attempt_journal": client["attempt_journal"],
            },
            {
                "unit": server["unit"],
                "interface": server["interface"],
                "firmware_identity": server["firmware_identity"],
                "device_identity_sha256": server["device_identity_sha256"],
                "attempt_journal": server["attempt_journal"],
            },
        ],
        "flow_pair": [client["request_flow_id"], client["response_flow_id"]],
        "request": {
            "message_id": client["request_message_id"],
            "bytes": client["request_bytes"],
            "content_type": client["request_content_type"],
            "sha256": client["request_sha256"],
        },
        "response": {
            "message_id": client["response_message_id"],
            "correlation_id": client["correlation_id"],
            "bytes": client["response_bytes"],
            "content_type": client["response_content_type"],
            "sha256": client["response_sha256"],
        },
        "input_record_sha256": {
            "initiator": hashlib.sha256(
                json.dumps(client, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "responder": hashlib.sha256(
                json.dumps(server, sort_keys=True, separators=(",", ":")).encode()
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
        require(re.fullmatch(r"[0-9a-f]{40}", args.source_commit), "invalid_source_commit")
        receipt["claimed_source_commit"] = args.source_commit
    encoded = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode("ascii")
    if args.output is not None:
        output = args.output.absolute()
        require(not output.exists() and not output.is_symlink(), "acceptance_output_exists")
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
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
