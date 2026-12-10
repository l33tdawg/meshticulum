"""Canonical IPv4/IPv6 ICMP echo and path-MTU error construction."""

from dataclasses import dataclass
import ipaddress
import struct

from meshticulum.transport.errors import require

from .packet import ip_packet_info


MAX_ECHO_PAYLOAD_BYTES = 1200
ICMP_HEADER = struct.Struct("!BBHHH")
ICMPV6_ERROR_HEADER = struct.Struct("!BBHI")
IPV4_FRAGMENTATION_NEEDED = 4
IPV6_PACKET_TOO_BIG = 2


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


@dataclass(frozen=True, slots=True)
class MtuErrorDatagram:
    version: int
    source: ipaddress.IPv4Address | ipaddress.IPv6Address
    destination: ipaddress.IPv4Address | ipaddress.IPv6Address
    mtu: int
    invoking_packet: bytes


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


def fragmentation_needed(
    source,
    destination,
    *,
    mtu,
    invoking_packet,
    max_packet_bytes=1500,
    hop_limit=64,
):
    """Build bounded ICMPv4 Destination Unreachable / Fragmentation Needed."""
    source, destination = _mtu_error_addresses(source, destination, version=4)
    _mtu_error_arguments(
        mtu,
        invoking_packet,
        max_packet_bytes,
        hop_limit,
        version=4,
    )
    header_bytes = (invoking_packet[0] & 0x0F) * 4
    require(20 <= header_bytes <= len(invoking_packet), "invalid_mtu_invoking_packet")
    quote_bytes = max_packet_bytes - 20 - ICMP_HEADER.size
    require(quote_bytes >= header_bytes + 8, "mtu_error_packet_limit_too_small")
    quote = invoking_packet[:quote_bytes]
    value = ICMP_HEADER.pack(
        3,
        IPV4_FRAGMENTATION_NEEDED,
        0,
        0,
        mtu,
    ) + quote
    check = _checksum(value)
    value = ICMP_HEADER.pack(
        3,
        IPV4_FRAGMENTATION_NEEDED,
        check,
        0,
        mtu,
    ) + quote
    packet = _ipv4(source, destination, value, hop_limit=hop_limit)
    require(len(packet) <= max_packet_bytes, "mtu_error_packet_too_large")
    return packet


def packet_too_big(
    source,
    destination,
    *,
    mtu,
    invoking_packet,
    max_packet_bytes=1280,
    hop_limit=64,
):
    """Build bounded ICMPv6 Packet Too Big, never exceeding 1280 bytes."""
    source, destination = _mtu_error_addresses(source, destination, version=6)
    _mtu_error_arguments(
        mtu,
        invoking_packet,
        max_packet_bytes,
        hop_limit,
        version=6,
    )
    limit = min(1280, max_packet_bytes)
    quote_bytes = limit - 40 - ICMPV6_ERROR_HEADER.size
    require(quote_bytes >= 48, "mtu_error_packet_limit_too_small")
    quote = invoking_packet[:quote_bytes]
    value = ICMPV6_ERROR_HEADER.pack(IPV6_PACKET_TOO_BIG, 0, 0, mtu) + quote
    check = _v6_checksum(source, destination, value)
    value = ICMPV6_ERROR_HEADER.pack(IPV6_PACKET_TOO_BIG, 0, check, mtu) + quote
    packet = _ipv6(source, destination, value, hop_limit=hop_limit)
    require(len(packet) <= limit, "mtu_error_packet_too_large")
    return packet


def parse_mtu_error(ip_packet):
    """Validate and decode ICMPv4 Fragmentation Needed or ICMPv6 Packet Too Big."""
    info = ip_packet_info(ip_packet)
    if info.version == 4:
        offset = (ip_packet[0] & 0x0F) * 4
        require(ip_packet[9] == 1, "not_icmp_packet")
        kind, code, stored, unused, mtu = ICMP_HEADER.unpack_from(ip_packet, offset)
        require(
            kind == 3 and code == IPV4_FRAGMENTATION_NEEDED,
            "not_fragmentation_needed",
        )
        require(unused == 0 and 68 <= mtu <= 1500, "invalid_fragmentation_needed_mtu")
        require(_checksum(ip_packet[offset:]) == 0, "invalid_fragmentation_needed_checksum")
        quote_offset = offset + ICMP_HEADER.size
    else:
        offset = 40
        require(ip_packet[6] == 58, "not_icmpv6_packet")
        kind, code, stored, mtu = ICMPV6_ERROR_HEADER.unpack_from(ip_packet, offset)
        require(
            kind == IPV6_PACKET_TOO_BIG and code == 0,
            "not_packet_too_big",
        )
        require(1280 <= mtu <= 1500, "invalid_packet_too_big_mtu")
        require(
            _v6_checksum(info.source, info.destination, ip_packet[offset:]) == 0,
            "invalid_packet_too_big_checksum",
        )
        quote_offset = offset + ICMPV6_ERROR_HEADER.size
    require(len(ip_packet) - quote_offset >= 8, "short_mtu_error_quote")
    return MtuErrorDatagram(
        info.version,
        info.source,
        info.destination,
        mtu,
        ip_packet[quote_offset:],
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


def _mtu_error_addresses(source, destination, *, version):
    source = ipaddress.ip_address(source)
    destination = ipaddress.ip_address(destination)
    require(
        source.version == destination.version == version,
        "icmp_address_family_mismatch",
    )
    return source, destination


def _mtu_error_arguments(mtu, invoking_packet, max_packet_bytes, hop_limit, *, version):
    require(type(mtu) is int and 1280 <= mtu <= 1500, "invalid_icmp_mtu")
    require(type(invoking_packet) is bytes and len(invoking_packet) >= 20,
            "invalid_mtu_invoking_packet")
    require(invoking_packet[0] >> 4 == version, "mtu_error_address_family_mismatch")
    if version == 6:
        require(len(invoking_packet) >= 40, "invalid_mtu_invoking_packet")
    require(
        type(max_packet_bytes) is int and 1280 <= max_packet_bytes <= 1500,
        "invalid_icmp_error_limit",
    )
    require(type(hop_limit) is int and 1 <= hop_limit <= 255,
            "invalid_icmp_hop_limit")
