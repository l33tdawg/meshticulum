"""Strict routed IP packet envelope and IPv4/IPv6 validation."""

from dataclasses import dataclass
import ipaddress
import struct

from meshticulum.transport.errors import require


MAGIC = b"MRT1"
VERSION = 1
HEADER = struct.Struct("!4sBBH16s32sH")
MAX_ROUTED_PACKET_BYTES = 1558
MAX_IP_PACKET_BYTES = MAX_ROUTED_PACKET_BYTES - HEADER.size


def _node_id(value):
    require(
        type(value) is bytes and len(value) == 32 and value != bytes(32),
        "invalid_route_node_id",
    )
    return value


def _packet_id(value):
    require(
        type(value) is bytes and len(value) == 16 and value != bytes(16),
        "invalid_route_packet_id",
    )
    return value


def _checksum(value):
    if len(value) % 2:
        value += b"\0"
    total = sum(struct.unpack("!" + "H" * (len(value) // 2), value))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


@dataclass(frozen=True, slots=True)
class IpPacketInfo:
    version: int
    source: ipaddress.IPv4Address | ipaddress.IPv6Address
    destination: ipaddress.IPv4Address | ipaddress.IPv6Address
    hop_limit: int


def ip_packet_info(payload):
    """Validate a complete IPv4/IPv6 packet and return route metadata."""
    require(type(payload) is bytes, "invalid_ip_packet")
    require(1 <= len(payload) <= MAX_IP_PACKET_BYTES, "invalid_ip_packet_size")
    version = payload[0] >> 4
    if version == 4:
        require(len(payload) >= 20, "invalid_ipv4_header")
        header_bytes = (payload[0] & 0x0F) * 4
        require(20 <= header_bytes <= len(payload), "invalid_ipv4_header")
        total = struct.unpack_from("!H", payload, 2)[0]
        require(total == len(payload), "invalid_ipv4_length")
        require(_checksum(payload[:header_bytes]) == 0, "invalid_ipv4_checksum")
        return IpPacketInfo(
            4,
            ipaddress.IPv4Address(payload[12:16]),
            ipaddress.IPv4Address(payload[16:20]),
            payload[8],
        )
    if version == 6:
        require(len(payload) >= 40, "invalid_ipv6_header")
        payload_bytes = struct.unpack_from("!H", payload, 4)[0]
        require(40 + payload_bytes == len(payload), "invalid_ipv6_length")
        return IpPacketInfo(
            6,
            ipaddress.IPv6Address(payload[8:24]),
            ipaddress.IPv6Address(payload[24:40]),
            payload[7],
        )
    raise ValueError("unsupported_ip_version")


def decrement_hop_limit(payload):
    """Return one forwarded IP packet with TTL/Hop Limit decremented."""
    info = ip_packet_info(payload)
    if info.hop_limit <= 1:
        return None
    value = bytearray(payload)
    if info.version == 4:
        value[8] -= 1
        value[10:12] = b"\0\0"
        struct.pack_into("!H", value, 10, _checksum(bytes(value[: (value[0] & 0x0F) * 4])))
    else:
        value[7] -= 1
    forwarded = bytes(value)
    ip_packet_info(forwarded)
    return forwarded


@dataclass(frozen=True, slots=True)
class RoutedPacket:
    packet_id: bytes
    origin: bytes
    ip_packet: bytes

    def __post_init__(self):
        _packet_id(self.packet_id)
        _node_id(self.origin)
        ip_packet_info(self.ip_packet)
        require(
            HEADER.size + len(self.ip_packet) <= MAX_ROUTED_PACKET_BYTES,
            "routed_packet_too_large",
        )

    def encode(self):
        return HEADER.pack(
            MAGIC,
            VERSION,
            0,
            0,
            self.packet_id,
            self.origin,
            len(self.ip_packet),
        ) + self.ip_packet


def decode_packet(raw):
    require(type(raw) is bytes, "invalid_routed_packet_bytes")
    require(
        HEADER.size < len(raw) <= MAX_ROUTED_PACKET_BYTES,
        "invalid_routed_packet_size",
    )
    magic, version, flags, reserved, packet_id, origin, payload_bytes = HEADER.unpack_from(raw)
    require(
        magic == MAGIC and version == VERSION and flags == 0 and reserved == 0,
        "unsupported_routed_packet",
    )
    require(HEADER.size + payload_bytes == len(raw), "routed_packet_length_mismatch")
    packet = RoutedPacket(packet_id, origin, raw[HEADER.size:])
    require(packet.encode() == raw, "noncanonical_routed_packet")
    return packet
