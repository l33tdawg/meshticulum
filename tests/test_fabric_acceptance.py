"""MFP1 hardware-record verifier controls; consumes records only."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.verify_fabric_acceptance import load, verify


ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(value).hexdigest()


def records():
    request = b'{"request":"status"}'
    response = b'{"response":"operational"}'
    channel_id = 42
    common = {
        "schema": "meshticulum.fabric-hardware-run.v1",
        "meshticulum_version": "1.0.0b1",
        "grant_digest": "1" * 64,
        "session_id": "2" * 32,
        "generation": "3" * 32,
        "initiator": {"chain_id": "test", "agent_id": "a" * 64},
        "responder": {"chain_id": "test", "agent_id": "b" * 64},
        "radio_modem": "lora",
        "profile_sha256": "4" * 64,
        "fabric_service": "message-inbox",
        "channel_id": channel_id,
        "request_content_type": "application/json",
        "response_content_type": "application/json",
        "request_bytes": len(request),
        "request_sha256": digest(request),
        "response_bytes": len(response),
        "response_sha256": digest(response),
        "channel": {
            "channel_id": channel_id,
            "service": "message-inbox",
            "state": "closed",
            "reason": None,
        },
        "fabric": {
            "channels": [{
                "channel_id": channel_id,
                "service": "message-inbox",
                "state": "closed",
                "reason": None,
            }],
        },
        "attempt_journal": {"attempts": 6, "fenced": False},
        "transport": {"state": "complete"},
        "cleanup_completed": True,
    }
    client = dict(
        common,
        role="initiator",
        grant_sha256="5" * 64,
        unit="unit-a",
        host_boot_id="00000000-0000-4000-8000-000000000001",
        firmware_identity="mtb1-a",
        interface="usb",
        device_identity_sha256="6" * 64,
        response_output="/private/response.json",
    )
    client["fabric"] = dict(common["fabric"], role="client")
    server = dict(
        common,
        role="responder",
        grant_sha256="7" * 64,
        unit="unit-b",
        host_boot_id="00000000-0000-4000-8000-000000000002",
        firmware_identity="mtb1-b",
        interface="usb",
        device_identity_sha256="8" * 64,
        request_output="/private/request.json",
    )
    server["fabric"] = dict(common["fabric"], role="server")
    return client, server


def test_matching_fabric_records_produce_one_acceptance_receipt():
    client, server = records()
    receipt = verify(client, server)
    assert receipt["status"] == "passed"
    assert receipt["fabric_service"] == "message-inbox"
    assert receipt["endpoints"][0]["firmware_identity"] == "mtb1-a"
    assert receipt["endpoints"][1]["firmware_identity"] == "mtb1-b"


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("channel_id", 43, "endpoint_mismatch_channel_id"),
        ("request_sha256", "a" * 64, "endpoint_mismatch_request_sha256"),
        ("fabric_service", "other", "endpoint_mismatch_fabric_service"),
    ],
)
def test_fabric_endpoint_mismatch_is_refused(field, value, code):
    client, server = records()
    server[field] = value
    with pytest.raises(SystemExit, match=code):
        verify(client, server)


def test_fabric_acceptance_requires_closed_channel(tmp_path):
    client, server = records()
    client["channel"]["state"] = "open"
    path = tmp_path / "client.json"
    path.write_text(json.dumps(client))
    with pytest.raises(SystemExit, match="fabric_channel_not_closed"):
        load(path)


def test_fabric_acceptance_requires_cleanup(tmp_path):
    client, server = records()
    client["cleanup_completed"] = False
    path = tmp_path / "client.json"
    path.write_text(json.dumps(client))
    with pytest.raises(SystemExit, match="cleanup_not_confirmed"):
        load(path)


@pytest.mark.parametrize(
    "role",
    ["initiator", "server", None],
)
def test_fabric_acceptance_requires_the_endpoint_snapshot_role(tmp_path, role):
    client, _ = records()
    client["fabric"]["role"] = role
    path = tmp_path / "client.json"
    path.write_text(json.dumps(client))
    with pytest.raises(SystemExit, match="fabric_snapshot_mismatch"):
        load(path)


def test_fabric_acceptance_cli_writes_create_only_receipt(tmp_path):
    client, server = records()
    initiator = tmp_path / "initiator.json"
    responder = tmp_path / "responder.json"
    output = tmp_path / "acceptance.json"
    initiator.write_text(json.dumps(client))
    responder.write_text(json.dumps(server))
    result = subprocess.run(
        [
            sys.executable,
            "tools/verify_fabric_acceptance.py",
            str(initiator),
            str(responder),
            "--output",
            str(output),
            "--source-commit",
            "a" * 40,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(output.read_text())
    assert receipt["claimed_source_commit"] == "a" * 40
    assert receipt["verification_scope"] == (
        "local_consistency_only_not_signed_device_attestation"
    )
    assert output.stat().st_mode & 0o077 == 0
