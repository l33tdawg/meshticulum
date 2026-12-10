"""Shared radio endpoint lifecycle order; no device or RF access."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshticulum.transport import TransportError
import radio_endpoint


class Resource:
    def __init__(self, events, name):
        self.events = events
        self.name = name

    def close(self):
        self.events.append("close:" + self.name)


class Profile:
    def encode(self, *, board_id):
        assert board_id == 1
        return b"profile"


def args(tmp_path):
    return SimpleNamespace(
        grant_directory=tmp_path / "grant",
        grant_sha256="1" * 64,
        admission=tmp_path / "admission.json",
        admission_sha256="2" * 64,
        firmware_source=tmp_path / "identity.json",
        firmware_source_sha256="3" * 64,
        interface="usb",
        device=Path("/dev/serial/by-id/device-if00"),
        usb_serial="serial",
        event_complete_inventory=False,
        unit="unit-a",
        hat_spi_hz=None,
    )


def install_fakes(monkeypatch, events, *, arm_error=None):
    class Transport(Resource):
        def __init__(self, *_args, **_kwargs):
            super().__init__(events, "transport")

    class Worker:
        def __init__(self, _transport):
            self.channel = SimpleNamespace(monotonic=lambda: 1.0)
            self.identity = "identity"
            self.fenced = False
            self.journal = None
            self.profile = None
            self.authorize = None
            self.deadline = None

        def discover(self, **_kwargs):
            return SimpleNamespace(boot=b"b" * 16)

        def arm(self, **_kwargs):
            events.append("arm")
            self.journal = _kwargs["journal"]
            self.profile = _kwargs["profile"]
            self.authorize = _kwargs["authorize"]
            self.deadline = _kwargs["authority_deadline"]
            if arm_error is not None:
                raise arm_error

        def disarm(self):
            events.append("disarm")

        def receive(self, _timeout):
            return None

        def transmit(self, _packet):
            return None

    class Journal(Resource):
        def __init__(self, *_args, **_kwargs):
            super().__init__(events, "journal")

    class Store(Resource):
        def __init__(self, *_args, **_kwargs):
            super().__init__(events, "store")

    class Session(Resource):
        def __init__(self, *_args, **_kwargs):
            super().__init__(events, "session")

    class Owner(Resource):
        def __init__(self, _transport, **_kwargs):
            super().__init__(events, "owner")
            self.current = lambda: True

    class Authority(Resource):
        def __init__(self, *_args, **_kwargs):
            super().__init__(events, "authority")
            self.plan_bytes = json.dumps({
                "schema": "meshticulum.transport-session.v1",
            }).encode()
            self.profile = Profile()
            self.grant = SimpleNamespace(
                digest=b"g" * 32,
                session=SimpleNamespace(
                    session_id=hashlib.sha256(
                        str(_args[0]).encode()
                    ).digest()[:16],
                ),
            )
            self.local_peer = object()
            self.data_burst_policy = None
            self.operation_limits = SimpleNamespace(
                attempts=4,
                estimated_airtime_us=4000,
            )
            self.deadlines = SimpleNamespace(
                application_deadline_monotonic=100.0,
            )

        def application_live(self):
            return True

    class Admission:
        def __init__(self, **_kwargs):
            pass

    monkeypatch.setattr(radio_endpoint, "ExclusiveSerial", Transport)
    monkeypatch.setattr(radio_endpoint, "LinuxHAT", Transport)
    monkeypatch.setattr(radio_endpoint, "AttemptJournal", Journal)
    monkeypatch.setattr(radio_endpoint, "SessionStore", Store)
    monkeypatch.setattr(radio_endpoint, "MessageSession", Session)
    monkeypatch.setattr(radio_endpoint, "SessionCipher", lambda *_args: object())
    monkeypatch.setattr(radio_endpoint, "RunAuthority", Authority)
    monkeypatch.setattr(radio_endpoint.base, "HeldHardware", Owner)
    monkeypatch.setattr(radio_endpoint, "admission", lambda *_args: object())
    monkeypatch.setattr(radio_endpoint, "journal_binding", lambda *_args: b"j" * 32)
    monkeypatch.setattr(
        radio_endpoint.base,
        "read_file",
        lambda *_args, **_kwargs: json.dumps({
            "schema": "meshticulum.transport-session.v1",
        }).encode(),
    )
    monkeypatch.setattr(radio_endpoint.base, "plan_modem", lambda _plan: "lora")
    monkeypatch.setattr(
        radio_endpoint.base,
        "firmware_identity",
        lambda *_args: "mtb1-test",
    )
    monkeypatch.setattr(
        radio_endpoint.base,
        "modem_classes",
        lambda _modem: (Profile, Worker, Worker, Admission),
    )
    monkeypatch.setattr(radio_endpoint.base, "host_boot", lambda: "boot")
    monkeypatch.setattr(radio_endpoint.base, "clock", lambda: (1, 1))


def test_session_cleanup_disarms_before_closing_journal(tmp_path, monkeypatch):
    events = []
    install_fakes(monkeypatch, events)
    with radio_endpoint.open_session(args(tmp_path)):
        events.append("body")
    assert events == [
        "arm",
        "body",
        "close:session",
        "disarm",
        "close:store",
        "close:journal",
        "close:authority",
        "close:owner",
        "close:transport",
    ]


def test_partial_arm_still_disarms_before_journal_close(tmp_path, monkeypatch):
    events = []
    install_fakes(monkeypatch, events, arm_error=TransportError("arm_failed"))
    with pytest.raises(TransportError, match="arm_failed"):
        with radio_endpoint.open_session(args(tmp_path)):
            pytest.fail("body must not run")
    assert events == [
        "arm",
        "disarm",
        "close:store",
        "close:journal",
        "close:authority",
        "close:owner",
        "close:transport",
    ]


def test_shared_sessions_open_one_worker_and_close_once(tmp_path, monkeypatch):
    events = []
    install_fakes(monkeypatch, events)
    first = args(tmp_path / "a")
    second = args(tmp_path / "b")
    first.grant_directory = tmp_path / "a" / "grant"
    second.grant_directory = tmp_path / "b" / "grant"

    with radio_endpoint.open_shared_sessions([first, second]) as runtimes:
        assert len(runtimes) == 2
        assert runtimes[0].shared_medium is runtimes[1].shared_medium
        assert events == ["arm"]
        events.append("body")

    assert events == [
        "arm",
        "body",
        "close:session",
        "close:session",
        "disarm",
        "close:store",
        "close:journal",
        "close:store",
        "close:journal",
        "close:authority",
        "close:authority",
        "close:owner",
        "close:transport",
    ]
