"""Hardware MTP1 result verifier controls; consumes records only."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.verify_transport_acceptance import verify


ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(value).hexdigest()


def records():
    request = b'{"query":"status"}'
    response = b'{"state":"operational"}'
    common = {
        "schema": "meshticulum.transport-hardware-run.v1",
        "meshticulum_version": "1.0.0b1",
        "grant_digest": "1" * 64,
        "session_id": "2" * 32,
        "generation": "3" * 32,
        "initiator": {"chain_id": "test", "agent_id": "a" * 64},
        "responder": {"chain_id": "test", "agent_id": "b" * 64},
        "radio_modem": "lora",
        "profile_sha256": "4" * 64,
        "firmware_identity": "mtb1-test",
        "request_message_id": "5" * 32,
        "response_message_id": "6" * 32,
        "correlation_id": "5" * 32,
        "request_flow_id": 1,
        "response_flow_id": 2,
        "request_bytes": len(request),
        "request_content_type": "application/json",
        "request_sha256": digest(request),
        "response_bytes": len(response),
        "response_content_type": "application/json",
        "response_sha256": digest(response),
        "attempt_journal": {"attempts": 3, "fenced": False},
        "transport": {"state": "complete"},
        "cleanup_completed": True,
    }
    client = dict(
        common,
        role="initiator",
        grant_sha256="7" * 64,
        unit="unit-a",
        host_boot_id="00000000-0000-4000-8000-000000000001",
        interface="usb",
        device_identity_sha256="8" * 64,
        response_output="/private/response.json",
    )
    server = dict(
        common,
        role="responder",
        grant_sha256="9" * 64,
        unit="unit-b",
        host_boot_id="00000000-0000-4000-8000-000000000002",
        interface="hat",
        device_identity_sha256=None,
        request_output="/private/request.json",
    )
    return client, server


def test_matching_endpoint_results_produce_one_acceptance_record():
    client, server = records()
    receipt = verify(client, server)
    assert receipt["status"] == "passed"
    assert receipt["flow_pair"] == [1, 2]
    assert receipt["request"]["sha256"] == client["request_sha256"]
    assert receipt["cleanup_completed"] is True


def test_endpoint_firmware_identities_are_independently_bound():
    client, server = records()
    server["firmware_identity"] = "mtb1-different"
    receipt = verify(client, server)
    assert receipt["endpoints"][0]["firmware_identity"] == "mtb1-test"
    assert receipt["endpoints"][1]["firmware_identity"] == "mtb1-different"


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("response_sha256", "a" * 64, "endpoint_mismatch_response_sha256"),
        ("request_flow_id", 3, "endpoint_mismatch_request_flow_id"),
        ("grant_digest", "b" * 64, "endpoint_mismatch_grant_digest"),
    ],
)
def test_endpoint_mismatch_is_refused(field, value, code):
    client, server = records()
    server[field] = value
    with pytest.raises(SystemExit, match=code):
        verify(client, server)


def test_acceptance_cli_writes_create_only_receipt(tmp_path):
    client, server = records()
    initiator = tmp_path / "initiator.json"
    responder = tmp_path / "responder.json"
    output = tmp_path / "acceptance.json"
    initiator.write_text(json.dumps(client))
    responder.write_text(json.dumps(server))
    result = subprocess.run(
        [sys.executable, "tools/verify_transport_acceptance.py", str(initiator),
         str(responder), "--output", str(output), "--source-commit", "a" * 40],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "passed"
    receipt = json.loads(output.read_text())
    assert receipt["claimed_source_commit"] == "a" * 40
    assert receipt["verification_scope"] == (
        "local_consistency_only_not_signed_device_attestation"
    )
    assert output.stat().st_mode & 0o077 == 0
