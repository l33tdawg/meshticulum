# SPDX-License-Identifier: Apache-2.0
"""The published beta.1 deployment examples must match the checked contracts."""
import json
from pathlib import Path

from meshticulum.bench.admission import RadioAdmission
from meshticulum.bench.serial_protocol import RadioProfile
from meshticulum.contracts.identity import PeerID
from meshticulum.transport.provision import provision


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "beta1"


def load(name):
    return json.loads((EXAMPLES / name).read_text())


def test_sf5_profile_and_admission_examples_are_consistent():
    profile_value = load("radio-profile-sf5-bw500.json")
    admission_value = load("admission-sf5-bw500-my.json")
    profile = RadioProfile(**profile_value)
    admission = RadioAdmission(
        country=admission_value["country"],
        waveforms=tuple(tuple(row) for row in admission_value["waveforms"]),
        min_lease_ms=admission_value["min_lease_ms"],
        max_lease_ms=admission_value["max_lease_ms"],
        max_boot_attempts=admission_value["max_boot_attempts"],
        max_boot_estimated_airtime_us=admission_value["max_boot_estimated_airtime_us"],
    )
    admission.check("MY", True, profile)


def test_deployment_examples_create_a_paired_transport_grant(tmp_path):
    profile = load("radio-profile-sf5-bw500.json")
    output = tmp_path / "pair"
    result = provision(
        output,
        initiator_unit="beta-node-a",
        responder_unit="beta-node-b",
        initiator_peer=PeerID("beta-test", "a" * 64),
        responder_peer=PeerID("beta-test", "b" * 64),
        initiator_boot_id="00000000-0000-4000-8000-000000000001",
        responder_boot_id="00000000-0000-4000-8000-000000000002",
        profile=profile,
        country="MY",
        antenna_confirmed=True,
        issued_epoch_us=1_000_000,
        duration_seconds=600,
        max_message_bytes=4096,
        max_messages=128,
        max_total_bytes=1_048_576,
        max_frames=2048,
    )
    assert result["transport"] == {
        "protocol": "MTP1",
        "max_message_bytes": 4096,
        "max_messages": 128,
        "max_total_bytes": 1_048_576,
    }
    assert (output / "initiator" / "grant.json").is_file()
    assert (output / "responder" / "grant.json").is_file()
    assert (output / "initiator" / "secret.bin").read_bytes() == (
        output / "responder" / "secret.bin"
    ).read_bytes()
