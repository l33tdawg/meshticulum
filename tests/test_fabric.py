"""Connection fabric controls and multiplexed streams; no hardware or sockets."""

import json
from types import SimpleNamespace

import pytest

from meshticulum.fabric import (
    FABRIC_CONTENT_TYPE,
    ChannelState,
    FabricClient,
    FabricFrame,
    FabricServer,
    FabricService,
    FrameKind,
    decode_frame,
)
from meshticulum.fabric.frame import open_body
from meshticulum.transport import TransportError
from tests.test_transport_session import close, session


class MalformedResponseSession:
    initiator = True
    state = "idle"
    authority = SimpleNamespace(transport={"max_message_bytes": 4096})
    result = None

    def clock(self):
        return 1, 1

    def request(self, body, *, content_type):
        self.state = "waiting"

    def serve(self, handler):
        raise AssertionError("client did not serve")

    def step(self):
        self.state = "complete"
        self.result = SimpleNamespace(message=SimpleNamespace(body=b"not-mfp1"))
        return True

    def snapshot(self):
        return {"state": self.state}


def drive(clock, client, server, predicate, *, cycles=20_000):
    for _ in range(cycles):
        client.step()
        server.step()
        clock.advance(50_000)
        if predicate():
            return
    raise AssertionError({
        "client": client.session.snapshot(),
        "server": server.session.snapshot(),
        "channels": [channel.snapshot() for channel in client._channels.values()],
    })


def fabric_session(tmp_path, *, max_messages=64, max_frame_bytes=512):
    clock, (client_transport, server_transport), _, opened = session(
        tmp_path,
        max_message_bytes=4096,
        max_total_bytes=65_536,
        max_messages=max_messages,
    )
    client = FabricClient(client_transport, max_frame_bytes=max_frame_bytes)
    server = FabricServer(server_transport, max_frame_bytes=max_frame_bytes)
    return clock, client, server, opened


def test_fabric_frame_round_trip_and_strict_refusals():
    frame = FabricFrame(
        FrameKind.OPEN,
        7,
        0,
        0,
        4096,
        open_body("http/1.1", "message/http"),
    )
    raw = frame.encode(maximum=4096)
    assert decode_frame(raw, maximum=4096) == frame
    assert decode_frame(raw, maximum=4096).body == (
        b"http/1.1\0message/http"
    )

    with pytest.raises(TransportError, match="fabric_length_mismatch"):
        decode_frame(raw[:-1], maximum=4096)
    with pytest.raises(TransportError, match="unsupported_fabric_frame"):
        decode_frame(raw[:4] + b"\x02" + raw[5:], maximum=4096)
    with pytest.raises(TransportError, match="invalid_fabric_service"):
        FabricFrame(
            FrameKind.OPEN,
            1,
            0,
            0,
            4096,
            open_body("Not A Service", "message/http"),
        )
    with pytest.raises(TransportError, match="empty_fabric_data"):
        FabricFrame(FrameKind.DATA, 1, 0, 0, 4096)
    more = FabricFrame(
        FrameKind.DATA,
        1,
        0,
        0,
        4096,
        b"next",
        flags=1,
    )
    assert decode_frame(more.encode(maximum=4096), maximum=4096).more is True
    with pytest.raises(TransportError, match="invalid_fabric_flags"):
        FabricFrame(FrameKind.DATA, 1, 0, 0, 4096, b"x", flags=2)


def test_malformed_response_fails_and_clears_active_exchange():
    client = FabricClient(MalformedResponseSession(), max_frame_bytes=256)
    channel = client.connect("echo")
    with pytest.raises(TransportError):
        client.step()
    assert client._active is None
    assert channel.state is ChannelState.FAILED
    assert channel.failure_reason == "invalid_response"


def test_fabric_multiplexes_two_ordered_channels(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path, max_messages=128)
    server.listen(
        "echo",
        FabricService(
            on_data=lambda channel, data: channel.send(data),
            on_fin=lambda channel: channel.finish(),
        ),
    )
    first = client.connect("echo", content_type="application/octet-stream")
    second = client.connect("echo", content_type="application/octet-stream")
    try:
        drive(clock, client, server, lambda: first.ready and second.ready)
        assert first.ready and second.ready
        assert first.channel_id != second.channel_id

        first.send(b"first")
        second.send(b"second")
        drive(
            clock,
            client,
            server,
            lambda: first.buffered_receive_bytes == 5
            and second.buffered_receive_bytes == 6,
        )
        assert first.recv() == b"first"
        assert second.recv() == b"second"

        first.finish()
        second.finish()
        drive(clock, client, server, lambda: first.closed and second.closed)
        assert first.state is ChannelState.CLOSED
        assert second.state is ChannelState.CLOSED
    finally:
        close(opened)


def test_fabric_carries_http_like_request_and_fragmented_response(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path, max_frame_bytes=256)
    request_state = {"data": bytearray(), "complete": False}

    def on_data(channel, data):
        request_state["data"].extend(data)
        raw = bytes(request_state["data"])
        marker = raw.find(b"\r\n\r\n")
        if marker < 0:
            return
        headers = raw[:marker].decode("ascii")
        content_length = 0
        for line in headers.split("\r\n")[1:]:
            name, value = line.split(":", 1)
            if name.lower() == "content-length":
                content_length = int(value.strip())
        if len(raw) != marker + 4 + content_length:
            return
        request_state["complete"] = True
        response = json.dumps({
            "method": headers.split(" ", 1)[0],
            "received_bytes": len(raw),
            "state": "operational",
        }, sort_keys=True).encode("utf-8")
        channel.send(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + str(len(response)).encode("ascii")
            + b"\r\n\r\n"
            + response
        )
        channel.finish()

    server.listen(
        "http-gateway",
        FabricService(on_data=on_data, on_fin=lambda channel: channel.finish()),
    )
    channel = client.connect("http-gateway", content_type="message/http")
    request_body = b'{"route":"/v1/status","padding":"' + b"x" * 700 + b'"}'
    request = (
        b"POST /v1/status HTTP/1.1\r\nHost: radio\r\nContent-Type: application/json\r\n"
        + b"Content-Length: "
        + str(len(request_body)).encode("ascii")
        + b"\r\n\r\n"
        + request_body
    )
    try:
        drive(clock, client, server, lambda: channel.ready)
        channel.send(request)
        channel.finish()
        drive(
            clock,
            client,
            server,
            lambda: request_state["complete"] and channel.closed,
        )
        response = channel.recv()
        assert response.startswith(b"HTTP/1.1 200 OK\r\n")
        body = response.split(b"\r\n\r\n", 1)[1]
        assert json.loads(body) == {
            "method": "POST",
            "received_bytes": len(request),
            "state": "operational",
        }
    finally:
        close(opened)


def test_fabric_refuses_unknown_service_without_failing_session(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)
    channel = client.connect("missing")
    try:
        drive(clock, client, server, lambda: channel.closed)
        assert channel.state is ChannelState.REFUSED
        assert channel.failure_reason == "service_unavailable"
        assert channel.peer_window == 0
        assert client.session.state == "complete"
    finally:
        close(opened)


def test_fabric_uses_peer_window_for_each_data_frame(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)
    received = bytearray()
    server.listen(
        "sink",
        FabricService(on_data=lambda channel, data: received.extend(data)),
    )
    channel = client.connect("sink")
    try:
        drive(clock, client, server, lambda: channel.ready)
        channel._set_peer_window(7)
        channel.send(b"abcdefghijkl")
        drive(clock, client, server, lambda: len(received) == 12)
        assert bytes(received) == b"abcdefghijkl"
    finally:
        close(opened)


def test_fabric_reset_reaches_service_and_ends_channel(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)
    resets = []
    server.listen(
        "resettable",
        FabricService(on_reset=lambda channel: resets.append(channel.failure_reason)),
    )
    channel = client.connect("resettable")
    try:
        drive(clock, client, server, lambda: channel.ready)
        channel.send(b"partial")
        channel.reset("operator_cancel")
        drive(clock, client, server, lambda: bool(resets))
        assert resets == ["operator_cancel"]
        assert channel.state is ChannelState.FAILED
        assert channel.failure_reason == "operator_cancel"
    finally:
        close(opened)


def test_idle_fabric_polls_at_a_bounded_interval_not_every_step(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)
    server.listen("idle", FabricService())
    channel = client.connect("idle")
    try:
        drive(clock, client, server, lambda: channel.ready)
        sequence = client.session.sequence
        for _ in range(10):
            assert client.step() is False
        assert client.session.sequence == sequence
        clock.advance(1_000_000)
        client.step()
        assert client._active is not None
    finally:
        close(opened)


def test_service_callback_failure_resets_both_channel_views(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)

    def fail(_channel, _data):
        raise RuntimeError("application failure details stay local")

    server.listen("broken", FabricService(on_data=fail))
    channel = client.connect("broken")
    try:
        drive(clock, client, server, lambda: channel.ready)
        channel.send(b"request")
        drive(clock, client, server, lambda: channel.closed)
        assert channel.state is ChannelState.FAILED
        assert channel.failure_reason == "service_error"
        server_channel = next(iter(server._channels.values()))
        assert server_channel.state is ChannelState.FAILED
        assert server_channel.failure_reason == "service_error"
    finally:
        close(opened)


def test_service_without_data_callback_retains_bytes_for_receive(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)
    accepted = []
    server.listen(
        "buffered",
        FabricService(on_open=accepted.append),
    )
    channel = client.connect("buffered")
    try:
        drive(clock, client, server, lambda: channel.ready)
        channel.send(b"retained")
        drive(
            clock,
            client,
            server,
            lambda: accepted[0].buffered_receive_bytes == 8,
        )
        assert accepted[0].recv() == b"retained"
    finally:
        close(opened)


def test_service_open_callback_can_refuse_and_suppress_errors(tmp_path):
    clock, client, server, opened = fabric_session(tmp_path)
    server.listen("private", FabricService(on_open=lambda _channel: False))
    server.listen(
        "broken-open",
        FabricService(on_open=lambda _channel: (_ for _ in ()).throw(RuntimeError())),
    )
    refused = client.connect("private")
    failed = client.connect("broken-open")
    try:
        drive(clock, client, server, lambda: refused.closed and failed.closed)
        assert refused.state is ChannelState.REFUSED
        assert refused.failure_reason == "service_refused"
        assert failed.state is ChannelState.REFUSED
        assert failed.failure_reason == "service_error"
        assert not server._channels
    finally:
        close(opened)


def test_fabric_carries_four_thousand_byte_body_in_both_directions(tmp_path):
    clock, client, server, opened = fabric_session(
        tmp_path,
        max_messages=96,
        max_frame_bytes=256,
    )
    server.listen(
        "echo-4k",
        FabricService(
            on_data=lambda channel, data: channel.send(data),
            on_fin=lambda channel: channel.finish(),
        ),
    )
    channel = client.connect("echo-4k", content_type="application/octet-stream")
    request = (bytes(range(250)) * 16)[:4000]
    try:
        drive(clock, client, server, lambda: channel.ready)
        channel.send(request)
        channel.finish()
        drive(clock, client, server, lambda: channel.closed)
        assert channel.recv() == request
    finally:
        close(opened)
