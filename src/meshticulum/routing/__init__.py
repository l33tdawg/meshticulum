"""Bounded IP-over-Meshticulum routing primitives."""

from .packet import (
    MAX_ROUTED_PACKET_BYTES,
    RoutedPacket,
    decode_packet,
    ip_packet_info,
)
from .router import (
    PacketDisposition,
    PacketRouter,
    RoutingResult,
)
from .routes import RouteTable, RouteType, RoutingEntry
from .tun import TunPacketAdapter

__all__ = [
    "MAX_ROUTED_PACKET_BYTES",
    "PacketDisposition",
    "PacketRouter",
    "RouteTable",
    "RouteType",
    "RoutedPacket",
    "RoutingEntry",
    "RoutingResult",
    "TunPacketAdapter",
    "decode_packet",
    "ip_packet_info",
]
