"""Paired transport-session provisioning controls; no device or RF."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from meshticulum.bench.authority import RunAuthority
from meshticulum.contracts.identity import PeerID
from meshticulum.transport.provision import inspect, provision, revoke
from tests.radio_profiles import SOURCE_ADMISSION, profile_for
from tests.test_meshticulum_bench_runtime import BOOT


ROOT = Path(__file__).resolve().parents[1]


class Clock:
    value = 1_800_000_000_000_000

    def __call__(self):
        return self.value, 100_000_000


def peers():
    return (
        PeerID("ehn-test", "a" * 64),
        PeerID("ehn-test", "b" * 64),
    )


def make(tmp_path, **changes):
    initiator, responder = peers()
    args = dict(
        output=tmp_path / "fleet-session",
        initiator_unit="unit-a",
        responder_unit="unit-b",
        initiator_peer=initiator,
        responder_peer=responder,
        initiator_boot_id=BOOT,
        responder_boot_id=BOOT,
        profile=asdict(profile_for("sf7-500")),
        country="MY",
        antenna_confirmed=True,
        issued_epoch_us=Clock.value,
        duration_seconds=600,
        max_message_bytes=4096,
        max_messages=8,
        max_total_bytes=32768,
        max_frames=512,
        session_id=bytes.fromhex("12" * 16),
        generation=bytes.fromhex("34" * 16),
    )
    args.update(changes)
    return provision(**args)


def test_provisioner_creates_paired_private_grants_without_exposing_secret(tmp_path):
    metadata = make(tmp_path)
    output = tmp_path / "fleet-session"
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert metadata["secret_written"] is True
    assert metadata["schema"] == "meshticulum.transport-provisioning.v1"

    plans, secrets = {}, {}
    for role in ("initiator", "responder"):
        directory = output / role
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        for name in ("grant.json", "secret.bin", "active"):
            assert stat.S_IMODE((directory / name).stat().st_mode) == 0o600
        plans[role] = json.loads((directory / "grant.json").read_text())
        secrets[role] = (directory / "secret.bin").read_bytes()
    assert secrets["initiator"] == secrets["responder"]
    assert len(secrets["initiator"]) == 32
    assert secrets["initiator"] not in (bytes(32), b"K" * 32)
    assert plans["initiator"]["unit"] == "unit-a"
    assert plans["responder"]["unit"] == "unit-b"
    assert plans["initiator"]["local_peer"] == plans["initiator"]["initiator"]
    assert plans["responder"]["local_peer"] == plans["responder"]["responder"]
    for field in ("initiator", "responder", "session_id", "generation", "issued_epoch_us",
                  "expires_epoch_us", "profile", "country", "max_frames", "transport"):
        assert plans["initiator"][field] == plans["responder"][field]
    metadata_text = (output / "PROVISIONING.json").read_text()
    assert secrets["initiator"].hex() not in metadata_text


@pytest.mark.parametrize("role", ["initiator", "responder"])
def test_provisioned_plan_is_accepted_by_authority(tmp_path, role):
    metadata = make(tmp_path)
    plan = json.loads((tmp_path / "fleet-session" / role / "grant.json").read_text())
    authority = RunAuthority(
        tmp_path / "fleet-session" / role,
        expected_unit=plan["unit"],
        host_boot_id=BOOT,
        clock=Clock(),
        owner_probe=lambda: True,
        radio_admission=SOURCE_ADMISSION,
    )
    try:
        assert authority.transport == plan["transport"]
        assert authority.service_kind.value == "application"
    finally:
        authority.close()


def test_provisioner_is_create_only_and_refuses_invalid_budget(tmp_path):
    make(tmp_path)
    with pytest.raises(ValueError, match="provisioning_output_exists"):
        make(tmp_path)
    with pytest.raises(ValueError, match="invalid_frame_budget"):
        make(tmp_path, output=tmp_path / "other", max_messages=8, max_frames=10)


def test_provisioner_requires_private_parent(tmp_path):
    parent = tmp_path / "public"
    parent.mkdir(mode=0o755)
    os.chmod(parent, 0o755)
    with pytest.raises(ValueError, match="unsafe_provisioning_parent"):
        make(parent)


def test_provisioning_cli_help_does_not_touch_filesystem():
    result = subprocess.run(
        [sys.executable, "-m", "meshticulum.transport.provision", "create", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "--initiator-boot-id" in result.stdout
    assert "--responder-boot-id" in result.stdout


def test_provisioned_endpoint_can_be_revoked_durably(tmp_path):
    make(tmp_path)
    directory = tmp_path / "fleet-session" / "initiator"
    result = revoke(directory)
    assert result["status"] == "retired"
    assert (directory / "active").read_bytes() == b"retired\n"


def test_inspect_reads_private_grant_without_consuming_it(tmp_path):
    make(tmp_path)
    directory = tmp_path / "fleet-session" / "initiator"
    before = (directory / "grant.json").read_bytes()
    result = inspect(directory)
    assert result["status"] == "active"
    assert result["session_id"] == "12" * 16
    assert result["secret_present"] is True
    assert (directory / "grant.json").read_bytes() == before
    assert not (directory / "started").exists()


def test_provisioning_cli_creates_a_verified_pair(tmp_path):
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(asdict(profile_for("sf7-500"))))
    os.chmod(profile, 0o600)
    output = tmp_path / "cli-pair"
    result = subprocess.run(
        [
            sys.executable, "-m", "meshticulum.transport.provision", "create",
            "--output", str(output),
            "--initiator-unit", "cli-a",
            "--responder-unit", "cli-b",
            "--initiator-chain", "cli-test",
            "--initiator-agent", "a" * 64,
            "--responder-chain", "cli-test",
            "--responder-agent", "b" * 64,
            "--initiator-boot-id", BOOT,
            "--responder-boot-id", BOOT,
            "--profile-json", str(profile),
            "--country", "MY",
            "--antenna-confirmed",
            "--issued-epoch-us", str(Clock.value),
            "--duration-seconds", "600",
            "--max-message-bytes", "4096",
            "--max-messages", "8",
            "--max-total-bytes", "32768",
            "--max-frames", "512",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert Path(receipt["output"]) == output
    assert (output / "initiator" / "grant.json").is_file()
    assert (output / "responder" / "grant.json").is_file()
