"""Length-prefixed MRT1 packets over one ordered fabric channel."""

import struct

from meshticulum.transport.errors import require

from .packet import MAX_ROUTED_PACKET_BYTES


LENGTH = struct.Struct("!H")
MAX_BUFFERED_BYTES = 64 * MAX_ROUTED_PACKET_BYTES


class PacketStream:
    """Encode and incrementally decode complete routed packets."""

    def __init__(self, *, max_packet_bytes=MAX_ROUTED_PACKET_BYTES):
        require(
            type(max_packet_bytes) is int
            and 59 <= max_packet_bytes <= MAX_ROUTED_PACKET_BYTES,
            "invalid_packet_stream_limit",
        )
        self.max_packet_bytes = max_packet_bytes
        self._buffer = bytearray()

    def encode(self, packet):
        require(
            type(packet) is bytes
            and 59 <= len(packet) <= self.max_packet_bytes,
            "invalid_packet_stream_packet",
        )
        return LENGTH.pack(len(packet)) + packet

    def feed(self, data):
        require(type(data) is bytes and bool(data), "invalid_packet_stream_data")
        require(
            len(self._buffer) + len(data) <= MAX_BUFFERED_BYTES,
            "packet_stream_buffer_full",
        )
        self._buffer.extend(data)
        packets = []
        while len(self._buffer) >= LENGTH.size:
            size = LENGTH.unpack_from(self._buffer)[0]
            require(
                LENGTH.size < size <= self.max_packet_bytes,
                "invalid_packet_stream_length",
            )
            end = LENGTH.size + size
            if len(self._buffer) < end:
                break
            packets.append(bytes(self._buffer[LENGTH.size:end]))
            del self._buffer[:end]
        return packets

    @property
    def buffered_bytes(self):
        return len(self._buffer)
