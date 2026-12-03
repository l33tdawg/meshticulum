"""Sequential request/reply transport over admitted BenchFlow sessions.

One MTP1 exchange uses two consecutive flows from a single provisioned message
session: the initiator sends the request on an odd flow ID and the responder
sends its reply on the next even flow ID. The frozen MT05 flow remains the
reliability engine. This module owns no radio, grant, consent or worker.
"""

from dataclasses import dataclass
import time

from meshticulum.bench.authority import RunAuthority
from meshticulum.bench.flow_runtime import BenchFlow
from meshticulum.scheduler.budget import BudgetPolicy, Ledger
from meshticulum.transport.errors import TransportStateError, require
from meshticulum.transport.message import Message, MessageKind, decode_message


def _system_clock():
    return time.time_ns() // 1000, time.monotonic_ns() // 1000


@dataclass(frozen=True, slots=True)
class TransportResult:
    message: Message
    request_flow_id: int
    response_flow_id: int


class MessageSession:
    """A sequential, duplex request/reply session over one provisioned secret.

    The initiator calls request(); the responder calls serve(handler). Both
    endpoints advance the same flow IDs with step(). Only one exchange is active
    at a time. A completed exchange can be followed by another until the
    authority's message budget is exhausted.
    """

    def __init__(self, authority, worker, cipher, journal, *, clock=_system_clock):
        require(type(authority) is RunAuthority, "invalid_transport_authority")
        require(authority.transport is not None, "transport_session_required")
        require(callable(clock), "invalid_transport_clock")
        self.authority, self.worker, self.cipher, self.journal = (
            authority,
            worker,
            cipher,
            journal,
        )
        self.clock = clock
        self.initiator = authority.local_peer == authority.grant.session.initiator
        self.sequence = 1
        self.state = "idle"
        self.current_flow = None
        self.pending_request = None
        self.pending_response = None
        self.handler = None
        self.result = None
        self.sent_messages = 0
        self.received_messages = 0
        self.sent_bytes = 0
        self.received_bytes = 0
        self.total_bytes = 0
        self._request_wire = None
        self._request_flow_id = None
        self._response_flow_id = None

    @property
    def complete(self):
        return self.state == "complete"

    def request(self, body, *, content_type="application/octet-stream", message_id=None):
        """Start one request on the initiating endpoint."""
        require(self.initiator, "response_endpoint_cannot_initiate")
        require(self.state in ("idle", "complete"), "transport_exchange_active")
        require(
            self.sequence <= self.authority.transport["max_messages"],
            "transport_message_budget_exhausted",
        )
        request = Message.request(body, content_type=content_type, message_id=message_id)
        wire = request.encode()
        require(
            len(wire) <= self.authority.transport["max_message_bytes"],
            "transport_message_too_large",
        )
        require(
            self.total_bytes + len(wire) <= self.authority.transport["max_total_bytes"],
            "transport_byte_budget_exhausted",
        )
        self.total_bytes += len(wire)
        self.pending_request = request
        self.pending_response = None
        self.result = None
        self._request_wire = wire
        self._request_flow_id = 2 * self.sequence - 1
        self._response_flow_id = self._request_flow_id + 1
        self.state = "sending_request"

    def serve(self, handler):
        """Start one server exchange using a response handler."""
        require(not self.initiator, "initiating_endpoint_cannot_serve")
        require(callable(handler), "invalid_message_handler")
        require(self.state in ("idle", "complete"), "transport_exchange_active")
        require(
            self.sequence <= self.authority.transport["max_messages"],
            "transport_message_budget_exhausted",
        )
        self.handler = handler
        self.pending_request = None
        self.pending_response = None
        self.result = None
        self._request_flow_id = 2 * self.sequence - 1
        self._response_flow_id = self._request_flow_id + 1
        self.state = "waiting_request"

    def _open(self, flow_id):
        authority = self.authority
        flow_key = authority.flow_key_for(flow_id)
        contract = authority.contract_for_flow(flow_id)
        sends = authority.local_peer == flow_key.initiator
        policy = authority.profile
        window = policy.lease_ms * 1000
        own = min(window, policy.max_boot_estimated_airtime_us)
        ledger = Ledger(
            BudgetPolicy(window, own, min(window, 2 * own), min(window, 1_000_000), quantization_us=1),
            authority.ledger_epoch,
            self.clock()[1],
        )
        self.current_flow = BenchFlow(
            authority=authority,
            worker=self.worker,
            cipher=self.cipher,
            journal=self.journal,
            flow_key=flow_key,
            contract=contract,
            profile=authority.carrier_profile,
            ledger=ledger,
            scheduler_epoch=authority.scheduler_epoch,
            broker_epoch=authority.broker_epoch,
            sends=sends,
            clock=self.clock,
        )
        return self.current_flow

    def _finish_flow(self):
        flow = self.current_flow
        require(flow is not None and flow.flow.complete and flow.flow.failure is None, "transport_flow_incomplete")
        flow.close()
        self.current_flow = None
        return flow

    def _receive(self):
        flow = self._finish_flow()
        raw = bytes(flow.received)
        require(
            len(raw) <= self.authority.transport["max_message_bytes"],
            "transport_message_too_large",
        )
        require(
            self.total_bytes + len(raw) <= self.authority.transport["max_total_bytes"],
            "transport_byte_budget_exhausted",
        )
        self.total_bytes += len(raw)
        self.received_bytes += len(raw)
        return decode_message(raw)

    def _send_flow(self, flow_id, wire):
        flow = self._open(flow_id)
        require(flow.sends, "transport_sender_flow_mismatch")
        flow.send(wire)
        return flow

    def step(self):
        """Advance the current exchange; returns True when the exchange completes."""
        require(self.state not in ("closed", "failed"), "transport_session_not_running")
        try:
            if self.state == "sending_request":
                if self.current_flow is None:
                    self._send_flow(self._request_flow_id, self._request_wire)
                if not self.current_flow.step():
                    return False
                self.sent_messages += 1
                self.sent_bytes += len(self._request_wire)
                self._finish_flow()
                self.state = "waiting_response"
                return False

            if self.state == "waiting_response":
                if self.current_flow is None:
                    self._open(self._response_flow_id)
                if not self.current_flow.step():
                    return False
                response = self._receive()
                require(response.kind is MessageKind.RESPONSE, "expected_response_message")
                require(
                    response.correlation_id == self.pending_request.message_id,
                    "response_correlation_mismatch",
                )
                self.received_messages += 1
                self.result = TransportResult(
                    response,
                    self._request_flow_id,
                    self._response_flow_id,
                )
                self.state = "complete"
                self.sequence += 1
                return True

            if self.state == "waiting_request":
                if self.current_flow is None:
                    self._open(self._request_flow_id)
                if not self.current_flow.step():
                    return False
                request = self._receive()
                require(request.kind is MessageKind.REQUEST, "expected_request_message")
                self.received_messages += 1
                value = self.handler(request)
                if type(value) is Message:
                    response = value
                    require(response.kind is MessageKind.RESPONSE, "handler_must_return_response")
                    require(
                        response.correlation_id == request.message_id,
                        "handler_response_correlation_mismatch",
                    )
                elif type(value) is bytes:
                    response = Message.response(request, value)
                elif (
                    type(value) is tuple
                    and len(value) == 2
                    and type(value[0]) is str
                    and type(value[1]) is bytes
                ):
                    response = Message.response(request, value[1], content_type=value[0])
                else:
                    raise TransportStateError("invalid_message_handler_result")
                wire = response.encode()
                require(
                    len(wire) <= self.authority.transport["max_message_bytes"],
                    "transport_message_too_large",
                )
                require(
                    self.total_bytes + len(wire) <= self.authority.transport["max_total_bytes"],
                    "transport_byte_budget_exhausted",
                )
                self.total_bytes += len(wire)
                self.pending_request = request
                self.pending_response = response
                self.sent_messages += 1
                self.sent_bytes += len(wire)
                self.current_flow = self._send_flow(self._response_flow_id, wire)
                self.state = "sending_response"
                return False

            if self.state == "sending_response":
                if not self.current_flow.step():
                    return False
                self._finish_flow()
                self.result = TransportResult(
                    self.pending_response,
                    self._request_flow_id,
                    self._response_flow_id,
                )
                self.state = "complete"
                self.sequence += 1
                return True

            require(self.state == "complete", "transport_operation_not_started")
            return True
        except BaseException:
            self.state = "failed"
            if self.current_flow is not None:
                self.current_flow.close()
                self.current_flow = None
            raise

    def snapshot(self):
        flow = None if self.current_flow is None else self.current_flow.snapshot()
        return {
            "state": self.state,
            "initiator": self.initiator,
            "sequence": self.sequence,
            "request_flow_id": self._request_flow_id,
            "response_flow_id": self._response_flow_id,
            "sent_messages": self.sent_messages,
            "received_messages": self.received_messages,
            "sent_bytes": self.sent_bytes,
            "received_bytes": self.received_bytes,
            "total_bytes": self.total_bytes,
            "current_flow": flow,
            "authority": self.authority.transport,
        }

    def close(self):
        if self.current_flow is not None:
            self.current_flow.close()
            self.current_flow = None
        self.state = "closed"
