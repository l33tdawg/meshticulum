"""Packed beta.1 transport metadata and hardware-entry smoke controls."""

import json
from pathlib import Path
import subprocess
import sys

from meshticulum import __version__


ROOT = Path(__file__).resolve().parents[1]


def test_beta_version_and_transport_spec_are_consistent():
    assert __version__ == "1.0.0b1"
    spec = json.loads((ROOT / "src/meshticulum/transport/SPEC.json").read_text())
    assert spec["schema"] == "meshticulum.transport.mtp1.v1"
    assert spec["message_frame"]["magic"] == "MTP1"
    assert spec["session_plan"]["schema"] == "meshticulum.transport-session.v1"


def test_message_service_example_help_does_not_open_hardware():
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples/message_service.py"), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "approved radio session" in result.stdout
    assert "--content-type" in result.stdout
