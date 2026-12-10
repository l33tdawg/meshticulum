"""Bounded IP-over-Meshticulum routing primitives."""

from .advertise import (
    AdvertisedRoute,
    RouteAdvertisement,
    RouteAdvertisementStream,
    RouteAdvertiser,
    RouteLearner,
)
from .config import OverlayConfig, load as load_config, write as write_config
from .icmp import (
    EchoDatagram,
    MtuErrorDatagram,
    echo_reply,
    echo_request,
    fragmentation_needed,
    packet_too_big,
    parse_echo,
    parse_mtu_error,
)
from .link import FabricPacketLink, RouteAdvertisementLink
from .linux import LinuxLearnedRouteManager, configure_linux_tun
from .manifest import PeerManifest, PeerSpec, load as load_peer_manifest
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
from .runtime import MeshRouteRuntime
from .stream import PacketStream
from .tun import LinuxTun, TunPacketAdapter

__all__ = [
    "MAX_ROUTED_PACKET_BYTES",
    "EchoDatagram",
    "AdvertisedRoute",
    "FabricPacketLink",
    "LocalTopology",
    "LinuxTun",
    "LinuxLearnedRouteManager",
    "MeshRouteRuntime",
    "MtuErrorDatagram",
    "OverlayConfig",
    "PacketStream",
    "PacketDisposition",
    "PacketRouter",
    "PeerManifest",
    "PeerSpec",
    "RouteTable",
    "RouteAdvertisement",
    "RouteAdvertisementLink",
    "RouteAdvertisementStream",
    "RouteAdvertiser",
    "RouteLearner",
    "RouteType",
    "RoutedPacket",
    "RoutingEntry",
    "RoutingResult",
    "TunPacketAdapter",
    "PingReply",
    "PingTracker",
    "decode_packet",
    "configure_linux_tun",
    "echo_reply",
    "echo_request",
    "fragmentation_needed",
    "ip_packet_info",
    "load_config",
    "load_peer_manifest",
    "load_topology",
    "parse_echo",
    "parse_mtu_error",
    "packet_too_big",
    "write_config",
]


def __getattr__(name):
    if name in {"LocalTopology", "PingReply", "PingTracker", "load_topology"}:
        from . import ping

        return getattr(ping, name)
    raise AttributeError(name)
