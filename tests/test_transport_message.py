"""MTP1 message and request/response API controls; no carrier or device."""

import pytest

from meshticulum.transport import (
    MAX_MESSAGE_BYTES,
    Message,
    MessageClient,
    MessageKind,
    MessageServer,
    TransportError,
)
from meshticulum.transport.message import ZERO_ID, decode_message


REQUEST_ID = bytes.fromhex("11" * 16)
RESPONSE_ID = bytes.fromhex("22" * 16)


def test_message_round_trip_preserves_arbitrary_binary_body_and_content_type():
    request = Message.request(
        bytes(range(256)) + b"\x00station-status\xff",
        content_type="application/octet-stream",
        message_id=REQUEST_ID,
    )
    decoded = decode_message(request.encode())
    assert decoded == request
    assert decoded.kind is MessageKind.REQUEST
    assert decoded.correlation_id == ZERO_ID

    response = Message.response(
        request,
        b'{"state":"operational","queued_messages":0}',
        content_type="application/json",
        message_id=RESPONSE_ID,
    )
    assert decode_message(response.encode()) == response
    assert response.correlation_id == request.message_id


def test_request_and_response_require_nonzero_distinct_identity_domains():
    with pytest.raises(TransportError, match="invalid_message_id"):
        Message.request(b"x", message_id=ZERO_ID)
    with pytest.raises(TransportError, match="invalid_correlation_id"):
        Message(
            MessageKind.RESPONSE,
            RESPONSE_ID,
            ZERO_ID,
            "application/octet-stream",
            b"x",
        )
    with pytest.raises(TransportError, match="request_correlation_must_be_zero"):
        Message(
            MessageKind.REQUEST,
            REQUEST_ID,
            RESPONSE_ID,
            "application/octet-stream",
            b"x",
        )


@pytest.mark.parametrize(
    "content_type",
    ["", "a" * 128, "application/json; charset=utf-8", "tëxt/plain", "../message"],
)
def test_content_type_is_bounded_ascii_metadata(content_type):
    with pytest.raises(TransportError, match="invalid_content_type"):
        Message.request(b"x", content_type=content_type)


def test_wire_parser_rejects_trailing_bytes_bad_version_flags_and_lengths():
    raw = Message.request(b"body", message_id=REQUEST_ID).encode()
    for changed, code in (
        (raw + b"x", "message_length_mismatch"),
        (raw[:4] + b"\x02" + raw[5:], "unsupported_message_version"),
        (raw[:6] + b"\x01" + raw[7:], "unsupported_message_flags"),
        (raw[:-1], "message_length_mismatch"),
    ):
        with pytest.raises(TransportError, match=code):
            decode_message(changed)


def test_message_is_bounded_before_exchange():
    with pytest.raises(TransportError, match="message_too_large"):
        Message.request(b"x" * MAX_MESSAGE_BYTES)


def test_client_server_exchange_returns_only_correlated_response():
    clock = [10.0]
    server = MessageServer(clock=lambda: clock[0])

    def exchange(raw, response_limit, deadline):
        assert clock[0] < deadline
        clock[0] += 0.25
        return server.handle(
            raw,
            lambda request: ("application/json", b'{"ok":true}'),
            deadline=deadline,
            response_limit=response_limit,
        )

    clock[0] += 0.5
    response = MessageClient(exchange, clock=lambda: clock[0]).request(
        b'{"station_id":"EHN-DEMO-01"}',
        content_type="application/json",
        deadline=11.0,
        message_id=REQUEST_ID,
    )
    assert response.body == b'{"ok":true}'
    assert response.content_type == "application/json"


def test_client_refuses_wrong_correlation_and_exchange_deadline_overrun():
    request = Message.request(b"x", message_id=REQUEST_ID)
    wrong = Message.response(request, b"y", message_id=RESPONSE_ID)
    wrong = Message(
        wrong.kind,
        wrong.message_id,
        bytes.fromhex("33" * 16),
        wrong.content_type,
        wrong.body,
    )
    with pytest.raises(TransportError, match="response_correlation_mismatch"):
        MessageClient(lambda *_: wrong.encode(), clock=lambda: 0.0).request(
            b"x",
            deadline=1.0,
            message_id=REQUEST_ID,
        )

    clock = [0.0]

    def late_exchange(*_):
        clock[0] = 1.1
        return wrong.encode()

    with pytest.raises(TransportError, match="transport_deadline_expired"):
        MessageClient(late_exchange, clock=lambda: clock[0]).request(
            b"x",
            deadline=1.0,
            message_id=REQUEST_ID,
        )


def test_server_validates_handler_output_and_response_limit():
    raw = Message.request(b"x", message_id=REQUEST_ID).encode()
    server = MessageServer(clock=lambda: 0.0)
    encoded = server.handle(raw, lambda _: b"ok", deadline=1.0)
    response = decode_message(encoded)
    assert response.body == b"ok"
    assert response.correlation_id == REQUEST_ID

    with pytest.raises(TransportError, match="invalid_message_handler_result"):
        server.handle(raw, lambda _: "not-bytes", deadline=1.0)
    with pytest.raises(TransportError, match="response_exceeds_limit"):
        server.handle(raw, lambda _: b"too large", deadline=1.0, response_limit=8)
