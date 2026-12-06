"""MTP1 sequential request/reply over the real source flow and model workers."""

from dataclasses import asdict
import hashlib
import json
import os

import pytest

from meshticulum.bench.attempts import AttemptJournal
from meshticulum.bench.authority import RunAuthority
from meshticulum.bench.state import SessionStore
from meshticulum.bench.wire import SessionCipher
from meshticulum.contracts.identity import ServiceKind
from meshticulum.transport import MessageSession, TransportError
from tests.radio_profiles import SOURCE_ADMISSION, profile_for
from tests.test_meshticulum_bench_runtime import BOOT, Clock, ModelWorker


def provision(path, unit, local_peer, peers, clock, *, max_message_bytes=4096,
              max_total_bytes=8192, max_messages=2):
    path.mkdir(mode=0o700)
    plan = {
        "schema": "meshticulum.transport-session.v1",
        "unit": unit,
        "host_boot_id": BOOT,
        "local_peer": local_peer,
        "initiator": peers[0],
        "responder": peers[1],
        "session_id": bytes.fromhex("31" * 16).hex(),
        "generation": bytes.fromhex("42" * 16).hex(),
        "issued_epoch_us": clock()[0] - 1_000_000,
        "expires_epoch_us": clock()[0] + 180_000_000,
        "profile": asdict(profile_for("sf7-500")),
        "country": "MY",
        "antenna_confirmed": True,
        "max_frames": 512,
        "transport": {
            "protocol": "MTP1",
            "max_message_bytes": max_message_bytes,
            "max_messages": max_messages,
            "max_total_bytes": max_total_bytes,
        },
    }
    for name, data in (
        ("grant.json", json.dumps(plan, sort_keys=True).encode()),
        ("secret.bin", bytes.fromhex("77" * 32)),
        ("active", b"active\n"),
    ):
        fd = os.open(path / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)


def session(tmp_path, *, max_message_bytes=4096, max_total_bytes=8192, max_messages=2):
    clock = Clock()
    peers = [
        {"chain_id": "transport-test", "agent_id": "a" * 64},
        {"chain_id": "transport-test", "agent_id": "b" * 64},
    ]
    opened, sessions, workers = [], [], []
    for index, unit in enumerate(("unit-a", "unit-b")):
        directory = tmp_path / unit
        provision(
            directory,
            unit,
            peers[index],
            peers,
            clock,
            max_message_bytes=max_message_bytes,
            max_total_bytes=max_total_bytes,
            max_messages=max_messages,
        )
        journal = AttemptJournal(
            directory / "attempts.db",
            binding=hashlib.sha256(unit.encode()).digest(),
            max_attempts=256,
            max_airtime_us=60_000_000,
            create=True,
            request_clock=lambda: clock()[0],
        )
        worker = ModelWorker(journal, clock)
        authority = RunAuthority(
            directory,
            radio_admission=SOURCE_ADMISSION,
            expected_unit=unit,
            host_boot_id=BOOT,
            clock=clock,
            owner_probe=lambda worker=worker: worker.owned,
        )
        store = SessionStore(
            directory / "wire.db",
            authority.grant,
            authority.local_peer,
            boot_id=BOOT,
            clock=clock,
            create=True,
        )
        cipher = SessionCipher(authority.grant, authority.local_peer, store)
        transport = MessageSession(authority, worker, cipher, journal, clock=clock)
        opened.append((transport, store, authority, journal))
        sessions.append(transport)
        workers.append(worker)
    workers[0].peer, workers[1].peer = workers[1], workers[0]
    return clock, sessions, workers, opened


def run_exchange(clock, client, server):
    for _ in range(5000):
        client.step()
        server.step()
        clock.advance(50_000)
        if client.complete and server.complete:
            return
    raise AssertionError((client.snapshot(), server.snapshot()))


def close(opened):
    for transport, store, authority, journal in opened:
        transport.close()
        store.close()
        authority.close()
        journal.close()


def test_transport_session_exchanges_arbitrary_application_messages_twice(tmp_path):
    clock, (client, server), _, opened = session(tmp_path)
    try:
        assert client.initiator and not server.initiator
        assert client.authority.service_kind is ServiceKind.APPLICATION
        assert client.authority.transport["protocol"] == "MTP1"

        client.request(b'{"station_id":"EHN-DEMO-01"}', content_type="application/json")
        server.serve(lambda request: ("application/json", b'{"state":"operational"}'))
        run_exchange(clock, client, server)
        assert client.result.message.body == b'{"state":"operational"}'
        assert client.result.request_flow_id == 1
        assert client.result.response_flow_id == 2

        client.request(bytes(range(256)) * 3)
        server.serve(lambda request: request.body[::-1])
        run_exchange(clock, client, server)
        assert client.result.message.body == (bytes(range(256)) * 3)[::-1]
        assert client.result.request_flow_id == 3
        assert client.result.response_flow_id == 4
        assert client.sent_messages == server.received_messages == 2
        assert client.received_messages == server.sent_messages == 2
    finally:
        close(opened)


def test_transport_session_refuses_an_unadmitted_fourth_message(tmp_path):
    clock, (client, server), _, opened = session(tmp_path)
    try:
        client.request(b"one")
        server.serve(lambda _: b"one")
        run_exchange(clock, client, server)
        client.request(b"two")
        server.serve(lambda _: b"two")
        run_exchange(clock, client, server)
        with pytest.raises(TransportError, match="transport_message_budget_exhausted"):
            client.request(b"three")
    finally:
        close(opened)


def test_transport_session_rejects_oversized_message_and_wrong_role(tmp_path):
    clock, (client, server), _, opened = session(tmp_path)
    try:
        with pytest.raises(TransportError, match="transport_message_too_large"):
            client.request(b"x" * 4096)
        with pytest.raises(TransportError, match="initiating_endpoint_cannot_serve"):
            client.serve(lambda _: b"x")
        with pytest.raises(TransportError, match="response_endpoint_cannot_initiate"):
            server.request(b"x")
    finally:
        close(opened)


def test_transport_authority_admits_only_even_pair_flow_ids(tmp_path):
    _, _, _, opened = session(tmp_path)
    authority = opened[0][2]
    try:
        assert authority.flow_key_for(1).initiator == authority.grant.session.initiator
        assert authority.flow_key_for(2).initiator == authority.grant.session.responder
        with pytest.raises(ValueError, match="flow_not_admitted"):
            authority.flow_key_for(5)
    finally:
        close(opened)


def test_transport_session_enforces_total_application_byte_budget(tmp_path):
    clock, (client, server), _, opened = session(tmp_path)
    try:
        client.request(b"x" * 3500, content_type="a")
        server.serve(lambda _: ("a", b"y" * 3500))
        run_exchange(clock, client, server)
        assert client.total_bytes == server.total_bytes
        with pytest.raises(TransportError, match="transport_byte_budget_exhausted"):
            client.request(b"z" * 3500, content_type="a")
    finally:
        close(opened)
