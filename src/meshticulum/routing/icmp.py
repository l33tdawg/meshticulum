"""Canonical IPv4/IPv6 ICMP echo construction and validation."""

from dataclasses import dataclass
import ipaddress
import struct

from meshticulum.transport.errors import require

from .packet import ip_packet_info


MAX_ECHO_PAYLOAD_BYTES = 1200
ICMP_HEADER = struct.Struct("!BBHHH")


def _checksum(value):
    if len(value) % 2:
        value += b"\0"
    total = sum(struct.unpack("!" + "H" * (len(value) // 2), value))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def _ipv4(source, destination, payload, *, hop_limit):
    total = 20 + len(payload)
    require(total <= 1500, "icmp_packet_too_large")
    header = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        total,
        1,
        0,
        hop_limit,
        1,
        0,
        source.packed,
        destination.packed,
    )
    header = header[:10] + struct.pack("!H", _checksum(header)) + header[12:]
    return header + payload


def _ipv6(source, destination, payload, *, hop_limit):
    require(40 + len(payload) <= 1500, "icmp_packet_too_large")
    header = struct.pack(
        "!IHBB16s16s",
        6 << 28,
        len(payload),
        58,
        hop_limit,
        source.packed,
        destination.packed,
    )
    return header + payload


def _v6_checksum(source, destination, payload):
    pseudo = source.packed + destination.packed + struct.pack(
        "!I3xB", len(payload), 58
    )
    return _checksum(pseudo + payload)


@dataclass(frozen=True, slots=True)
class EchoDatagram:
    version: int
    source: ipaddress.IPv4Address | ipaddress.IPv6Address
    destination: ipaddress.IPv4Address | ipaddress.IPv6Address
    request: bool
    identifier: int
    sequence: int
    payload: bytes


def echo_request(source, destination, *, identifier, sequence, payload=b"", hop_limit=64):
    return _echo(
        source,
        destination,
        identifier=identifier,
        sequence=sequence,
        payload=payload,
        hop_limit=hop_limit,
        request=True,
    )


def _echo(source, destination, *, identifier, sequence, payload, hop_limit, request):
    _echo_arguments(identifier, sequence, payload, hop_limit)
    source = ipaddress.ip_address(source)
    destination = ipaddress.ip_address(destination)
    require(source.version == destination.version, "icmp_address_family_mismatch")
    kind = (8 if request else 0) if source.version == 4 else (128 if request else 129)
    header = ICMP_HEADER.pack(kind, 0, 0, identifier, sequence)
    value = header + payload
    check = _checksum(value) if source.version == 4 else _v6_checksum(source, destination, value)
    value = ICMP_HEADER.pack(kind, 0, check, identifier, sequence) + payload
    return (
        _ipv4(source, destination, value, hop_limit=hop_limit)
        if source.version == 4
        else _ipv6(source, destination, value, hop_limit=hop_limit)
    )


def echo_reply(request):
    value = parse_echo(request)
    require(value.request, "icmp_request_required")
    return _echo(
        value.destination,
        value.source,
        identifier=value.identifier,
        sequence=value.sequence,
        payload=value.payload,
        hop_limit=64,
        request=False,
    )


def parse_echo(ip_packet):
    info = ip_packet_info(ip_packet)
    if info.version == 4:
        offset = (ip_packet[0] & 0x0F) * 4
        require(ip_packet[9] == 1, "not_icmp_packet")
        check = _checksum(ip_packet[offset:])
        request = ip_packet[offset] == 8
        reply = ip_packet[offset] == 0
    else:
        offset = 40
        require(ip_packet[6] == 58, "not_icmpv6_packet")
        source = ipaddress.IPv6Address(ip_packet[8:24])
        destination = ipaddress.IPv6Address(ip_packet[24:40])
        check = _v6_checksum(source, destination, ip_packet[offset:])
        request = ip_packet[offset] == 128
        reply = ip_packet[offset] == 129
    require(request or reply, "unsupported_icmp_echo_type")
    require(len(ip_packet) >= offset + ICMP_HEADER.size, "short_icmp_echo")
    kind, code, _stored, identifier, sequence = ICMP_HEADER.unpack_from(ip_packet, offset)
    require(code == 0 and check == 0, "invalid_icmp_echo")
    require(identifier > 0, "invalid_icmp_identifier")
    source = ipaddress.ip_address(ip_packet[12:16] if info.version == 4 else ip_packet[8:24])
    destination = ipaddress.ip_address(ip_packet[16:20] if info.version == 4 else ip_packet[24:40])
    return EchoDatagram(
        info.version,
        source,
        destination,
        request,
        identifier,
        sequence,
        ip_packet[offset + ICMP_HEADER.size:],
    )


def _echo_arguments(identifier, sequence, payload, hop_limit):
    require(type(identifier) is int and 1 <= identifier <= 0xFFFF,
            "invalid_icmp_identifier")
    require(type(sequence) is int and 0 <= sequence <= 0xFFFF,
            "invalid_icmp_sequence")
    require(type(payload) is bytes and len(payload) <= MAX_ECHO_PAYLOAD_BYTES,
            "invalid_icmp_payload")
    require(type(hop_limit) is int and 1 <= hop_limit <= 255,
            "invalid_icmp_hop_limit")
