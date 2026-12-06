"""Request/response API over a caller-owned authenticated exchange."""

import math
import time

from .errors import TransportStateError, require
from .message import MAX_MESSAGE_BYTES, Message, MessageKind, decode_message


class MessageClient:
    """Create correlated requests over one bounded exchange callable.

    The exchange must preserve the caller's absolute monotonic deadline and
    enforce carrier authentication. This class adds no grant, consent or device
    permission.
    """

    def __init__(self, exchange, *, clock=time.monotonic):
        require(callable(exchange) and callable(clock), "invalid_message_client")
        self.exchange, self.clock = exchange, clock

    def request(
        self,
        body,
        *,
        content_type="application/octet-stream",
        deadline,
        response_limit=MAX_MESSAGE_BYTES,
        message_id=None,
    ):
        require(
            type(response_limit) is int
            and 1 <= response_limit <= MAX_MESSAGE_BYTES,
            "invalid_response_limit",
        )
        require(
            type(deadline) in (int, float)
            and math.isfinite(deadline)
            and deadline > 0,
            "invalid_deadline",
        )
        request = Message.request(
            body,
            content_type=content_type,
            message_id=message_id,
        )
        require(len(request.encode()) <= MAX_MESSAGE_BYTES, "request_too_large")
        now = self.clock()
        require(
            type(now) in (int, float) and math.isfinite(now) and now < deadline,
            "transport_deadline_expired",
        )
        raw = self.exchange(request.encode(), response_limit, deadline)
        require(
            type(raw) is bytes and 1 <= len(raw) <= response_limit,
            "invalid_exchange_response",
        )
        require(self.clock() < deadline, "transport_deadline_expired")
        response = decode_message(raw)
        require(response.kind is MessageKind.RESPONSE, "expected_response_message")
        require(
            response.correlation_id == request.message_id,
            "response_correlation_mismatch",
        )
        return response


class MessageServer:
    """Handle one raw MTP1 request and produce one correlated response."""

    def __init__(self, *, clock=time.monotonic):
        require(callable(clock), "invalid_message_server")
        self.clock = clock

    def handle(self, raw, handler, *, deadline, response_limit=MAX_MESSAGE_BYTES):
        require(callable(handler), "invalid_message_handler")
        require(
            type(response_limit) is int
            and 1 <= response_limit <= MAX_MESSAGE_BYTES,
            "invalid_response_limit",
        )
        require(
            type(deadline) in (int, float)
            and math.isfinite(deadline)
            and deadline > 0,
            "invalid_deadline",
        )
        request = decode_message(raw)
        require(request.kind is MessageKind.REQUEST, "expected_request_message")
        require(self.clock() < deadline, "transport_deadline_expired")
        value = handler(request)
        require(self.clock() < deadline, "transport_deadline_expired")
        if type(value) is bytes:
            response = Message.response(request, value)
        elif (
            type(value) is tuple
            and len(value) == 2
            and type(value[0]) is str
            and type(value[1]) is bytes
        ):
            response = Message.response(request, value[1], content_type=value[0])
        elif type(value) is Message:
            response = value
            require(response.kind is MessageKind.RESPONSE, "handler_must_return_response")
            require(
                response.correlation_id == request.message_id,
                "handler_response_correlation_mismatch",
            )
        else:
            raise TransportStateError("invalid_message_handler_result")
        encoded = response.encode()
        require(len(encoded) <= response_limit, "response_exceeds_limit")
        require(self.clock() < deadline, "transport_deadline_expired")
        return encoded
