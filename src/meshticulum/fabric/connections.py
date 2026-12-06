"""Connection-oriented, multiplexed service fabric over MessageSession."""

from dataclasses import dataclass
from enum import Enum
import secrets

from meshticulum.transport.errors import TransportStateError, require

from .frame import (
    FABRIC_CONTENT_TYPE,
    FLAG_MORE,
    HEADER,
    MAX_FABRIC_FRAME_BYTES,
    MAX_WINDOW_BYTES,
    FabricFrame,
    FrameKind,
    content_type as checked_content_type,
    decode_frame,
    decode_open,
    open_body,
    reason_body,
    service_name,
)


MAX_CHANNELS = 64
MAX_CHANNEL_BUFFER_BYTES = MAX_WINDOW_BYTES


def _session(session, initiator):
    require(
        session is not None
        and getattr(session, "initiator", None) is initiator
        and all(
            callable(getattr(session, name, None))
            for name in ("clock", "request", "serve", "step", "snapshot")
        ),
        "invalid_fabric_session",
    )
    transport = getattr(getattr(session, "authority", None), "transport", None)
    require(
        type(transport) is dict
        and type(transport.get("max_message_bytes")) is int,
        "invalid_fabric_session_transport",
    )
    return transport["max_message_bytes"]


class ChannelState(str, Enum):
    OPENING = "opening"
    OPEN = "open"
    HALF_CLOSED = "half_closed"
    CLOSED = "closed"
    REFUSED = "refused"
    FAILED = "failed"


class FabricConnection:
    """One bounded ordered byte channel multiplexed over a message session."""

    def __init__(
        self,
        channel_id,
        *,
        state=ChannelState.OPEN,
        service=None,
        content_type=None,
    ):
        require(type(channel_id) is int and 0 < channel_id <= 0xFFFFFFFF, "invalid_fabric_channel")
        require(type(state) is ChannelState, "invalid_fabric_channel_state")
        self.channel_id = channel_id
        self.service = service
        self.content_type = content_type
        self.state = state
        self._outbound = bytearray()
        self._received = bytearray()
        self._send_offset = 0
        self._receive_offset = 0
        self._send_sequence = 0
        self._receive_sequence = 0
        self._peer_window = 0
        self._local_fin_requested = False
        self._local_fin_sent = False
        self._remote_fin = False
        self._reset_requested = False
        self._reset_sent = False
        self._reason = None

    @property
    def ready(self):
        return self.state in (ChannelState.OPEN, ChannelState.HALF_CLOSED)

    @property
    def closed(self):
        return self.state in (
            ChannelState.CLOSED,
            ChannelState.REFUSED,
            ChannelState.FAILED,
        )

    @property
    def buffered_send_bytes(self):
        return len(self._outbound)

    @property
    def buffered_receive_bytes(self):
        return len(self._received)

    @property
    def peer_window(self):
        return self._peer_window

    @property
    def receive_window(self):
        return MAX_CHANNEL_BUFFER_BYTES - len(self._received)

    @property
    def failure_reason(self):
        return self._reason

    def send(self, data):
        require(self.ready, "fabric_channel_not_open")
        require(not self._local_fin_requested, "fabric_channel_local_fin")
        require(not self._reset_requested, "fabric_channel_reset")
        require(type(data) is bytes and bool(data), "invalid_fabric_data")
        require(
            len(self._outbound) + len(data) <= MAX_CHANNEL_BUFFER_BYTES,
            "fabric_send_buffer_full",
        )
        self._outbound.extend(data)

    def finish(self):
        require(self.ready, "fabric_channel_not_open")
        require(not self._reset_requested, "fabric_channel_reset")
        self._local_fin_requested = True

    def recv(self, maximum=None):
        if maximum is None:
            maximum = len(self._received)
        require(type(maximum) is int and maximum > 0, "invalid_fabric_receive_limit")
        value = bytes(self._received[:maximum])
        del self._received[: len(value)]
        return value

    def reset(self, reason="local_reset"):
        if self.closed or self._reset_requested:
            return
        reason_body(reason)
        self._reason = reason
        self._reset_requested = True
        self._outbound.clear()
        self._received.clear()

    def snapshot(self):
        return {
            "channel_id": self.channel_id,
            "service": self.service,
            "content_type": self.content_type,
            "state": self.state.value,
            "send_offset": self._send_offset,
            "receive_offset": self._receive_offset,
            "send_sequence": self._send_sequence,
            "receive_sequence": self._receive_sequence,
            "buffered_send_bytes": len(self._outbound),
            "buffered_receive_bytes": len(self._received),
            "peer_window": self._peer_window,
            "receive_window": self.receive_window,
            "local_fin": self._local_fin_sent,
            "remote_fin": self._remote_fin,
            "reason": self._reason,
        }

    def _set_peer_window(self, value):
        require(type(value) is int and 0 <= value <= MAX_WINDOW_BYTES, "invalid_fabric_window")
        self._peer_window = value

    def _accept_data(self, frame):
        require(self.ready, "fabric_channel_not_open")
        require(not self._remote_fin, "fabric_data_after_remote_fin")
        require(not self._reset_requested, "fabric_channel_reset")
        require(
            len(frame.body) <= self.receive_window,
            "fabric_receive_window_exceeded",
        )
        require(self._receive_sequence == frame.sequence, "fabric_sequence_mismatch")
        require(self._receive_offset == frame.offset, "fabric_offset_mismatch")
        require(
            len(self._received) + len(frame.body) <= MAX_CHANNEL_BUFFER_BYTES,
            "fabric_receive_buffer_full",
        )
        self._received.extend(frame.body)
        self._receive_sequence += 1
        self._receive_offset += len(frame.body)
        self._set_peer_window(frame.window)

    def _accept_fin(self, frame):
        require(self._receive_sequence == frame.sequence, "fabric_sequence_mismatch")
        require(self._receive_offset == frame.offset, "fabric_offset_mismatch")
        self._receive_sequence += 1
        self._remote_fin = True
        self._set_peer_window(frame.window)
        if self._local_fin_sent:
            self.state = ChannelState.CLOSED
        elif self.state is ChannelState.OPEN:
            self.state = ChannelState.HALF_CLOSED

    def _accept_reset(self, frame):
        self.state = ChannelState.FAILED
        self._reason = frame.body.decode("ascii")
        self._outbound.clear()
        self._received.clear()

    def _next_frame(self, maximum, allow_poll=True):
        if self._reset_requested:
            if self._reset_sent:
                return None
            self._reset_sent = True
            self.state = ChannelState.FAILED
            return FabricFrame(
                FrameKind.RESET,
                self.channel_id,
                0,
                0,
                0,
                reason_body(self._reason or "local_reset"),
            )
        if self.state is ChannelState.OPENING:
            return FabricFrame(
                FrameKind.OPEN,
                self.channel_id,
                0,
                0,
                self.receive_window,
                open_body(self.service, self.content_type),
            )
        if not self.ready:
            return None
        payload_limit = maximum - HEADER.size
        if self._outbound and self._peer_window:
            size = min(payload_limit, self._peer_window, len(self._outbound))
            body = bytes(self._outbound[:size])
            del self._outbound[: len(body)]
            frame = FabricFrame(
                FrameKind.DATA,
                self.channel_id,
                self._send_sequence,
                self._send_offset,
                self.receive_window,
                body,
                FLAG_MORE if self._outbound or self._local_fin_requested else 0,
            )
            self._send_sequence += 1
            self._send_offset += len(body)
            self._peer_window -= len(body)
            return frame
        if self._local_fin_requested and not self._local_fin_sent:
            frame = FabricFrame(
                FrameKind.FIN,
                self.channel_id,
                self._send_sequence,
                self._send_offset,
                self.receive_window,
            )
            self._send_sequence += 1
            self._local_fin_sent = True
            if self._remote_fin:
                self.state = ChannelState.CLOSED
            elif self.state is ChannelState.OPEN:
                self.state = ChannelState.HALF_CLOSED
            return frame
        if not self._remote_fin and allow_poll:
            return FabricFrame(
                FrameKind.POLL,
                self.channel_id,
                0,
                0,
                self.receive_window,
            )
        return None


class FabricClient:
    """Open and multiplex named service connections over one MessageSession."""

    def __init__(self, session, *, max_frame_bytes=4096, poll_interval=1.0):
        session_maximum = _session(session, True)
        require(
            type(max_frame_bytes) is int
            and HEADER.size < max_frame_bytes <= MAX_FABRIC_FRAME_BYTES,
            "invalid_fabric_frame_limit",
        )
        require(
            session_maximum >= max_frame_bytes,
            "fabric_frame_exceeds_session",
        )
        require(
            type(poll_interval) in (int, float) and 0 < poll_interval <= 60,
            "invalid_fabric_poll_interval",
        )
        self.session = session
        self.max_frame_bytes = max_frame_bytes
        self.poll_interval = poll_interval
        self._channels = {}
        self._order = []
        self._cursor = 0
        self._active = None
        self._next_poll_at = 0.0

    def connect(self, service, *, content_type="application/octet-stream"):
        """Start a connection to one provisioned service name."""
        require(len(self._channels) < MAX_CHANNELS, "fabric_channel_limit")
        service = service_name(service)
        content_type = checked_content_type(content_type)
        used = set(self._channels)
        for _ in range(0xFFFFFFFF):
            channel_id = secrets.randbelow(0xFFFFFFFF) + 1
            if channel_id not in used:
                break
        else:
            raise TransportStateError("fabric_channel_id_exhausted")
        channel = FabricConnection(
            channel_id,
            state=ChannelState.OPENING,
            service=service,
            content_type=content_type,
        )
        self._channels[channel_id] = channel
        self._order.append(channel_id)
        return channel

    open = connect

    def snapshot(self):
        return {
            "role": "client",
            "session": self.session.snapshot(),
            "channels": [
                self._channels[channel_id].snapshot()
                for channel_id in self._order
            ],
        }

    def step(self):
        """Advance at most one fabric exchange; return true when it completed."""
        try:
            complete = (
                self._active is not None
                and self.session.state == "complete"
            )
            if (
                not complete
                and self.session.state in ("idle", "complete")
                and self._active is None
            ):
                now = self.session.clock()[1] / 1_000_000
                choice = self._next_action(allow_poll=now >= self._next_poll_at)
                if choice is None:
                    return False
                channel, frame = choice
                self._active = (channel, frame.kind)
                self.session.request(
                    frame.encode(maximum=self.max_frame_bytes),
                    content_type=FABRIC_CONTENT_TYPE,
                )
            if not complete:
                complete = self.session.step()
        except BaseException:
            if self._active is not None:
                channel, _ = self._active
                channel.state = ChannelState.FAILED
                channel._reason = "exchange_failed"
            self._active = None
            raise
        if not complete:
            return False
        channel, request_kind = self._active
        try:
            response = decode_frame(
                self.session.result.message.body,
                maximum=self.max_frame_bytes,
            )
            self._apply_response(channel, request_kind, response)
        except BaseException:
            channel.state = ChannelState.FAILED
            channel._reason = "invalid_response"
            self._active = None
            raise
        self._active = None
        now = self.session.clock()[1] / 1_000_000
        if response.more:
            self._next_poll_at = 0.0
        elif not channel.closed:
            self._next_poll_at = now + self.poll_interval
        return True

    def _next_action(self, *, allow_poll):
        if not self._order:
            return None
        for _ in range(len(self._order)):
            channel_id = self._order[self._cursor]
            self._cursor = (self._cursor + 1) % len(self._order)
            channel = self._channels[channel_id]
            frame = channel._next_frame(self.max_frame_bytes, allow_poll=allow_poll)
            if frame is not None:
                return channel, frame
        return None

    def _apply_response(self, channel, request_kind, response):
        require(response.channel_id == channel.channel_id, "fabric_channel_mismatch")
        if request_kind is FrameKind.OPEN:
            if response.kind is FrameKind.OPEN_OK:
                require(not response.body, "unexpected_fabric_open_body")
                channel._set_peer_window(response.window)
                channel.state = ChannelState.OPEN
                return
            if response.kind is FrameKind.OPEN_REFUSED:
                channel.state = ChannelState.REFUSED
                channel._reason = response.body.decode("ascii")
                return
            raise TransportStateError("invalid_fabric_open_response")
        if response.kind is FrameKind.DATA:
            channel._accept_data(response)
        elif response.kind is FrameKind.FIN:
            channel._accept_fin(response)
        elif response.kind is FrameKind.RESET:
            channel._accept_reset(response)
        elif response.kind is FrameKind.NOOP:
            channel._set_peer_window(response.window)
        else:
            raise TransportStateError("invalid_fabric_response")


class FabricService:
    """Application callbacks for one named service."""

    def __init__(self, *, on_open=None, on_data=None, on_fin=None, on_reset=None):
        for callback in (on_open, on_data, on_fin, on_reset):
            require(callback is None or callable(callback), "invalid_fabric_service_callback")
        self.on_open = on_open
        self.on_data = on_data
        self.on_fin = on_fin
        self.on_reset = on_reset


class FabricServer:
    """Serve named channels from one responder MessageSession."""

    def __init__(self, session, *, services=None, max_frame_bytes=4096):
        session_maximum = _session(session, False)
        require(
            type(max_frame_bytes) is int
            and HEADER.size < max_frame_bytes <= MAX_FABRIC_FRAME_BYTES,
            "invalid_fabric_frame_limit",
        )
        require(
            session_maximum >= max_frame_bytes,
            "fabric_frame_exceeds_session",
        )
        self.session = session
        self.max_frame_bytes = max_frame_bytes
        self._services = {}
        self._channels = {}
        for name, service in (services or {}).items():
            self.listen(name, service)

    def listen(self, service, handler):
        service = service_name(service)
        require(service not in self._services, "duplicate_fabric_service")
        require(type(handler) is FabricService, "invalid_fabric_service")
        self._services[service] = handler

    def snapshot(self):
        return {
            "role": "server",
            "session": self.session.snapshot(),
            "services": sorted(self._services),
            "channels": [
                channel.snapshot() for channel in self._channels.values()
            ],
        }

    def step(self):
        """Advance at most one service exchange; return true when it completed."""
        if self.session.state in ("idle", "complete"):
            self.session.serve(self._handler)
        return self.session.step()

    def _handler(self, request):
        try:
            frame = decode_frame(request.body, maximum=self.max_frame_bytes)
            response = self._request(frame)
        except Exception:
            channel_id = 0
            try:
                channel_id = decode_frame(request.body, maximum=self.max_frame_bytes).channel_id
            except BaseException:
                pass
            channel = self._channels.get(channel_id)
            if channel is not None:
                channel.state = ChannelState.FAILED
                channel._reason = "service_error"
                channel._outbound.clear()
                channel._received.clear()
            response = FabricFrame(
                FrameKind.RESET,
                channel_id,
                0,
                0,
                MAX_WINDOW_BYTES,
                reason_body("service_error"),
            )
        return FABRIC_CONTENT_TYPE, response.encode(maximum=self.max_frame_bytes)

    def _request(self, frame):
        if frame.kind is FrameKind.OPEN:
            return self._open(frame)
        channel = self._channels.get(frame.channel_id)
        if frame.kind is FrameKind.RESET:
            if channel is None:
                return FabricFrame(
                    FrameKind.RESET,
                    frame.channel_id,
                    0,
                    0,
                    0,
                    reason_body("unknown_channel"),
                )
            channel._accept_reset(frame)
            service = self._services[channel.service]
            if service.on_reset is not None:
                service.on_reset(channel)
            return FabricFrame(
                FrameKind.NOOP,
                channel.channel_id,
                0,
                0,
                0,
            )
        if channel is None or not channel.ready:
            return FabricFrame(
                FrameKind.RESET,
                frame.channel_id,
                0,
                0,
                MAX_WINDOW_BYTES,
                reason_body("unknown_channel"),
            )
        channel._set_peer_window(frame.window)
        service = self._services[channel.service]
        if frame.kind is FrameKind.DATA:
            require(not channel._remote_fin, "fabric_data_after_remote_fin")
            require(frame.sequence == channel._receive_sequence, "fabric_sequence_mismatch")
            require(frame.offset == channel._receive_offset, "fabric_offset_mismatch")
            require(len(frame.body) <= channel.receive_window, "fabric_receive_window_exceeded")
            if service.on_data is not None:
                channel._receive_sequence += 1
                channel._receive_offset += len(frame.body)
                service.on_data(channel, frame.body)
            else:
                channel._accept_data(frame)
        elif frame.kind is FrameKind.FIN:
            require(frame.sequence == channel._receive_sequence, "fabric_sequence_mismatch")
            require(frame.offset == channel._receive_offset, "fabric_offset_mismatch")
            channel._receive_sequence += 1
            channel._remote_fin = True
            if service.on_fin is not None:
                service.on_fin(channel)
            if channel._local_fin_sent:
                channel.state = ChannelState.CLOSED
        elif frame.kind is FrameKind.POLL:
            pass
        else:
            raise TransportStateError("invalid_fabric_request")
        return self._response(channel)

    def _open(self, frame):
        require(frame.channel_id not in self._channels, "duplicate_fabric_channel")
        service_name_value, content_type = decode_open(frame.body)
        service = self._services.get(service_name_value)
        if service is None or len(self._channels) >= MAX_CHANNELS:
            return FabricFrame(
                FrameKind.OPEN_REFUSED,
                frame.channel_id,
                0,
                0,
                0,
                reason_body("service_unavailable"),
            )
        channel = FabricConnection(
            frame.channel_id,
            state=ChannelState.OPEN,
            service=service_name_value,
            content_type=content_type,
        )
        channel._set_peer_window(frame.window)
        if service.on_open is not None:
            try:
                accepted = service.on_open(channel)
            except Exception:
                return FabricFrame(
                    FrameKind.OPEN_REFUSED,
                    frame.channel_id,
                    0,
                    0,
                    0,
                    reason_body("service_error"),
                )
            if accepted is False:
                return FabricFrame(
                    FrameKind.OPEN_REFUSED,
                    frame.channel_id,
                    0,
                    0,
                    0,
                    reason_body("service_refused"),
                )
        self._channels[frame.channel_id] = channel
        return FabricFrame(
            FrameKind.OPEN_OK,
            frame.channel_id,
            0,
            0,
            channel.receive_window,
            flags=FLAG_MORE if channel._outbound or channel._local_fin_requested else 0,
        )

    def _response(self, channel):
        if channel.state is ChannelState.FAILED:
            return FabricFrame(
                FrameKind.RESET,
                channel.channel_id,
                0,
                0,
                0,
                reason_body(channel.failure_reason or "channel_failed"),
            )
        if channel._outbound and channel._peer_window:
            size = min(
                self.max_frame_bytes - HEADER.size,
                channel._peer_window,
                len(channel._outbound),
            )
            body = bytes(channel._outbound[:size])
            del channel._outbound[: len(body)]
            frame = FabricFrame(
                FrameKind.DATA,
                channel.channel_id,
                channel._send_sequence,
                channel._send_offset,
                channel.receive_window,
                body,
                FLAG_MORE if channel._outbound or channel._local_fin_requested else 0,
            )
            channel._send_sequence += 1
            channel._send_offset += len(body)
            channel._peer_window -= len(body)
            return frame
        if channel._local_fin_requested and not channel._local_fin_sent:
            frame = FabricFrame(
                FrameKind.FIN,
                channel.channel_id,
                channel._send_sequence,
                channel._send_offset,
                channel.receive_window,
            )
            channel._send_sequence += 1
            channel._local_fin_sent = True
            if channel._remote_fin:
                channel.state = ChannelState.CLOSED
            return frame
        return FabricFrame(
            FrameKind.NOOP,
            channel.channel_id,
            0,
            0,
            channel.receive_window,
        )
