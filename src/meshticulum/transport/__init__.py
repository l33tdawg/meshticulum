"""Carrier-neutral application transport primitives.

The beta transport API is intentionally small: strict bounded messages,
request/response correlation and explicit caller-owned deadlines. Radio and IP
carriers implement the same exchange boundary; this package opens no device or
network connection.
"""

from .errors import TransportError, TransportStateError
from .exchange import MessageClient, MessageServer
from .message import (
    MAX_CONTENT_TYPE_BYTES,
    MAX_MESSAGE_BYTES,
    Message,
    MessageKind,
    decode_message,
)
from .session import MessageSession, TransportResult

__all__ = [
    "MAX_CONTENT_TYPE_BYTES",
    "MAX_MESSAGE_BYTES",
    "Message",
    "MessageClient",
    "MessageKind",
    "MessageServer",
    "MessageSession",
    "TransportError",
    "TransportResult",
    "TransportStateError",
    "decode_message",
]
