"""Packed beta.1 transport metadata and hardware-entry smoke controls."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

from meshticulum import __version__
import radio_endpoint


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "message_service_example", ROOT / "examples/message_service.py"
)
MESSAGE_SERVICE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MESSAGE_SERVICE)


def test_beta_version_and_transport_spec_are_consistent():
    assert __version__ == "1.0.0b3"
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


def test_fabric_service_example_help_does_not_open_hardware():
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples/fabric_service.py"), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "MFP1 connection" in result.stdout
    assert "--fabric-service" in result.stdout


def test_fabric_loopback_example_opens_multiple_channels():
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples/fabric_loopback.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["service"] == "echo"
    assert len(value["channels"]) == 2
    assert value["channels"][0]["channel_id"] != value["channels"][1]["channel_id"]


def test_message_service_forwards_host_pump_timeout(monkeypatch):
    calls = []

    class Worker:
        def wait_for_activity(self, timeout):
            calls.append(("wait", timeout))
            return None

    monkeypatch.setattr(
        radio_endpoint.time,
        "sleep",
        lambda timeout: calls.append(("sleep", timeout)),
    )
    radio_endpoint.wait_for_work(Worker(), 0.005)
    assert calls == [("wait", 0.005), ("sleep", 0.005)]
