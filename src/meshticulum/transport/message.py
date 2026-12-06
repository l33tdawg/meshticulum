"""Bounded MTP1 application messages.

MTP1 is carried inside the authenticated reliable flow. It adds application
message identity and request/response correlation; it is not another encryption
layer and does not grant transport authority.
"""

from dataclasses import dataclass
from enum import IntEnum
import re
import secrets
import struct

from .errors import TransportStateError, require


MAGIC = b"MTP1"
VERSION = 1
FLAGS = 0
MAX_MESSAGE_BYTES = 16_384
MAX_CONTENT_TYPE_BYTES = 127
HEADER = struct.Struct("!4sBBBB16s16sI")
ZERO_ID = bytes(16)
_CONTENT_TYPE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+(?:/[!#$%&'*+.^_`|~0-9A-Za-z-]+)?")


class MessageKind(IntEnum):
    REQUEST = 1
    RESPONSE = 2


def _identifier(value, code, *, optional=False):
    require(
        type(value) is bytes
        and len(value) == 16
        and (optional or value != ZERO_ID),
        code,
    )
    return value


def _body(value):
    require(type(value) is bytes, "invalid_message_body")
    return value


def _content_type(value):
    require(
        type(value) is str
        and 1 <= len(value.encode("ascii", "ignore")) <= MAX_CONTENT_TYPE_BYTES
        and value.isascii()
        and ".." not in value
        and _CONTENT_TYPE.fullmatch(value) is not None,
        "invalid_content_type",
    )
    return value


@dataclass(frozen=True, slots=True)
class Message:
    """One complete MTP1 request or response."""

    kind: MessageKind
    message_id: bytes
    correlation_id: bytes
    content_type: str
    body: bytes

    def __post_init__(self):
        require(type(self.kind) is MessageKind, "invalid_message_kind")
        _identifier(self.message_id, "invalid_message_id")
        _identifier(
            self.correlation_id,
            "invalid_correlation_id",
            optional=self.kind is MessageKind.REQUEST,
        )
        if self.kind is MessageKind.REQUEST:
            require(self.correlation_id == ZERO_ID, "request_correlation_must_be_zero")
        else:
            require(self.correlation_id != ZERO_ID, "response_correlation_required")
        _content_type(self.content_type)
        _body(self.body)
        require(
            HEADER.size + len(self.content_type) + len(self.body) <= MAX_MESSAGE_BYTES,
            "message_too_large",
        )

    def encode(self):
        """Return the canonical MTP1 bytes."""
        content_type = self.content_type.encode("ascii")
        return b"".join(
            (
                HEADER.pack(
                    MAGIC,
                    VERSION,
                    int(self.kind),
                    FLAGS,
                    len(content_type),
                    self.message_id,
                    self.correlation_id,
                    len(self.body),
                ),
                content_type,
                self.body,
            )
        )

    @classmethod
    def request(
        cls,
        body,
        *,
        content_type="application/octet-stream",
        message_id=None,
    ):
        return cls(
            MessageKind.REQUEST,
            secrets.token_bytes(16) if message_id is None else message_id,
            ZERO_ID,
            content_type,
            body,
        )

    @classmethod
    def response(
        cls,
        request,
        body,
        *,
        content_type="application/octet-stream",
        message_id=None,
    ):
        require(type(request) is Message and request.kind is MessageKind.REQUEST, "invalid_request_message")
        return cls(
            MessageKind.RESPONSE,
            secrets.token_bytes(16) if message_id is None else message_id,
            request.message_id,
            content_type,
            body,
        )


def decode_message(raw):
    """Strictly decode one canonical MTP1 message."""
    require(type(raw) is bytes, "invalid_message_bytes")
    require(HEADER.size <= len(raw) <= MAX_MESSAGE_BYTES, "invalid_message_size")
    magic, version, kind, flags, content_type_len, message_id, correlation_id, body_len = (
        HEADER.unpack_from(raw)
    )
    require(magic == MAGIC and version == VERSION, "unsupported_message_version")
    require(flags == FLAGS, "unsupported_message_flags")
    require(kind in MessageKind._value2member_map_, "invalid_message_kind")
    require(1 <= content_type_len <= MAX_CONTENT_TYPE_BYTES, "invalid_content_type")
    require(HEADER.size + content_type_len + body_len == len(raw), "message_length_mismatch")
    content_start = HEADER.size
    body_start = content_start + content_type_len
    try:
        content_type = raw[content_start:body_start].decode("ascii")
    except UnicodeDecodeError:
        raise TransportStateError("invalid_content_type") from None
    message = Message(
        MessageKind(kind),
        message_id,
        correlation_id,
        content_type,
        raw[body_start:],
    )
    require(message.encode() == raw, "noncanonical_message")
    return message
