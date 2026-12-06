"""Strict MFP1 frames for multiplexed application connections."""

from dataclasses import dataclass
from enum import IntEnum
import re
import struct

from meshticulum.transport.errors import require


MAGIC = b"MFP1"
VERSION = 1
FABRIC_CONTENT_TYPE = "application/vnd.meshticulum.fabric.v1"
MAX_FABRIC_FRAME_BYTES = 16_384
MAX_SERVICE_BYTES = 127
MAX_CONTENT_TYPE_BYTES = 127
MAX_REASON_BYTES = 127
MAX_WINDOW_BYTES = 65_535
FLAG_MORE = 1
HEADER = struct.Struct("!4sBBBBIIQHH")
_SERVICE = re.compile(r"[a-z0-9][a-z0-9._/-]*")
_CONTENT_TYPE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+(?:/[!#$%&'*+.^_`|~0-9A-Za-z-]+)?")


class FrameKind(IntEnum):
    NOOP = 0
    OPEN = 1
    OPEN_OK = 2
    OPEN_REFUSED = 3
    DATA = 4
    FIN = 5
    RESET = 6
    POLL = 7


def _ascii(value, code, maximum):
    require(
        type(value) is str
        and value.isascii()
        and 1 <= len(value.encode("ascii")) <= maximum,
        code,
    )
    return value


def service_name(value):
    value = _ascii(value, "invalid_fabric_service", MAX_SERVICE_BYTES)
    require(_SERVICE.fullmatch(value) is not None, "invalid_fabric_service")
    return value


def content_type(value):
    value = _ascii(value, "invalid_fabric_content_type", MAX_CONTENT_TYPE_BYTES)
    require(_CONTENT_TYPE.fullmatch(value) is not None, "invalid_fabric_content_type")
    return value


def open_body(service, content_type_value):
    return service_name(service).encode("ascii") + b"\0" + content_type(
        content_type_value
    ).encode("ascii")


def decode_open(body):
    require(type(body) is bytes and 3 <= len(body) <= 2 * 127 + 1, "invalid_fabric_open")
    try:
        service_raw, content_type_raw = body.split(b"\0", 1)
        service = service_raw.decode("ascii")
        content_type_value = content_type_raw.decode("ascii")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("invalid_fabric_open") from None
    return service_name(service), content_type(content_type_value)


def reason_body(value):
    return _ascii(value, "invalid_fabric_reason", MAX_REASON_BYTES).encode("ascii")


@dataclass(frozen=True, slots=True)
class FabricFrame:
    kind: FrameKind
    channel_id: int
    sequence: int
    offset: int
    window: int
    body: bytes = b""
    flags: int = 0

    def __post_init__(self):
        require(type(self.kind) is FrameKind, "invalid_fabric_kind")
        require(
            type(self.flags) is int
            and self.flags >= 0
            and self.flags & ~FLAG_MORE == 0,
            "invalid_fabric_flags",
        )
        require(
            type(self.channel_id) is int and 0 <= self.channel_id <= 0xFFFFFFFF,
            "invalid_fabric_channel",
        )
        require(
            type(self.sequence) is int and 0 <= self.sequence <= 0xFFFFFFFF,
            "invalid_fabric_sequence",
        )
        require(
            type(self.offset) is int and 0 <= self.offset < 2**64,
            "invalid_fabric_offset",
        )
        require(
            type(self.window) is int and 0 <= self.window <= MAX_WINDOW_BYTES,
            "invalid_fabric_window",
        )
        require(type(self.body) is bytes, "invalid_fabric_body")
        require(
            HEADER.size + len(self.body) <= MAX_FABRIC_FRAME_BYTES,
            "fabric_frame_too_large",
        )
        if self.kind is FrameKind.OPEN:
            decode_open(self.body)
        elif self.kind is FrameKind.DATA:
            require(bool(self.body), "empty_fabric_data")
        elif self.kind in (FrameKind.OPEN_REFUSED, FrameKind.RESET):
            require(
                1 <= len(self.body) <= MAX_REASON_BYTES and self.body.isascii(),
                "invalid_fabric_reason",
            )
        else:
            require(not self.body, "unexpected_fabric_body")

    @property
    def more(self):
        return bool(self.flags & FLAG_MORE)

    def encode(self, *, maximum=MAX_FABRIC_FRAME_BYTES):
        require(
            type(maximum) is int and HEADER.size < maximum <= MAX_FABRIC_FRAME_BYTES,
            "invalid_fabric_frame_limit",
        )
        raw = b"".join(
            (
                HEADER.pack(
                    MAGIC,
                    VERSION,
                    int(self.kind),
                    self.flags,
                    0,
                    self.channel_id,
                    self.sequence,
                    self.offset,
                    self.window,
                    len(self.body),
                ),
                self.body,
            )
        )
        require(len(raw) <= maximum, "fabric_frame_too_large")
        return raw


def decode_frame(raw, *, maximum=MAX_FABRIC_FRAME_BYTES):
    require(type(raw) is bytes, "invalid_fabric_bytes")
    require(
        type(maximum) is int and HEADER.size < maximum <= MAX_FABRIC_FRAME_BYTES,
        "invalid_fabric_frame_limit",
    )
    require(HEADER.size <= len(raw) <= maximum, "invalid_fabric_frame_size")
    (
        magic,
        version,
        kind,
        flags,
        reserved,
        channel_id,
        sequence,
        offset,
        window,
        body_bytes,
    ) = HEADER.unpack_from(raw)
    require(magic == MAGIC and version == VERSION and reserved == 0,
            "unsupported_fabric_frame")
    require(flags & ~FLAG_MORE == 0, "unsupported_fabric_frame")
    require(kind in FrameKind._value2member_map_, "invalid_fabric_kind")
    require(HEADER.size + body_bytes == len(raw), "fabric_length_mismatch")
    frame = FabricFrame(
        FrameKind(kind),
        channel_id,
        sequence,
        offset,
        window,
        raw[HEADER.size:],
        flags,
    )
    require(frame.encode(maximum=maximum) == raw, "noncanonical_fabric_frame")
    return frame
