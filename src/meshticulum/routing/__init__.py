"""Bounded IP-over-Meshticulum routing primitives."""

from .config import OverlayConfig, load as load_config, write as write_config
from .icmp import EchoDatagram, echo_reply, echo_request, parse_echo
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
    "EchoDatagram",
    "LocalTopology",
    "OverlayConfig",
    "PacketDisposition",
    "PacketRouter",
    "RouteTable",
    "RouteType",
    "RoutedPacket",
    "RoutingEntry",
    "RoutingResult",
    "TunPacketAdapter",
    "PingReply",
    "PingTracker",
    "decode_packet",
    "echo_reply",
    "echo_request",
    "ip_packet_info",
    "load_config",
    "load_topology",
    "parse_echo",
    "write_config",
]


def __getattr__(name):
    if name in {"LocalTopology", "PingReply", "PingTracker", "load_topology"}:
        from . import ping

        return getattr(ping, name)
    raise AttributeError(name)
