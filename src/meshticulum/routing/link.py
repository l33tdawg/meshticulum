"""Carry complete MRT1 packets over one ordered Meshticulum fabric channel."""

from meshticulum.transport.errors import require

from .advertise import RouteAdvertisement, RouteAdvertisementStream, RouteLearner
from .router import PacketRouter, RoutingLink
from .stream import PacketStream


class FabricPacketLink:
    """Bridge one direct peer's fabric channel to a PacketRouter."""

    def __init__(self, router, channel, *, link_id, peer, mtu=1500):
        require(type(router) is PacketRouter, "invalid_packet_link_router")
        require(
            callable(getattr(channel, "send", None))
            and callable(getattr(channel, "recv", None))
            and getattr(channel, "ready", False) is True,
            "packet_link_channel_not_open",
        )
        require(type(link_id) is str and link_id.isascii(), "invalid_packet_link")
        require(type(peer) is bytes and len(peer) == 32 and peer != bytes(32),
                "invalid_packet_link_peer")
        require(type(mtu) is int and 1280 <= mtu <= 1500, "invalid_packet_link_mtu")
        self.router = router
        self.channel = channel
        self.link_id = link_id
        self.peer = peer
        self.mtu = mtu
        self.stream = PacketStream(max_packet_bytes=router.max_packet_bytes)
        self.sent_packets = 0
        self.received_packets = 0
        router.add_link(RoutingLink(link_id, peer, self._send, mtu))

    def _send(self, raw):
        self.channel.send(self.stream.encode(raw))
        self.sent_packets += 1

    def receive(self, data):
        for packet in self.stream.feed(data):
            self.router.receive(self.link_id, packet)
            self.received_packets += 1

    def drain(self):
        count = 0
        while self.channel.buffered_receive_bytes:
            data = self.channel.recv()
            require(bool(data), "packet_link_empty_receive")
            self.receive(data)
            count += len(data)
        return count

    def assert_closed(self):
        require(self.stream.buffered_bytes == 0, "packet_link_partial_frame")


class RouteAdvertisementLink:
    """Carry length-prefixed MRTA records over one ordered fabric channel."""

    def __init__(self, channel, learner, *, link_id, peer, mtu=1500):
        require(
            callable(getattr(channel, "send", None))
            and callable(getattr(channel, "recv", None))
            and getattr(channel, "ready", False) is True,
            "advertisement_link_channel_not_open",
        )
        require(type(learner) is RouteLearner, "invalid_advertisement_link_learner")
        require(type(link_id) is str and link_id.isascii(), "invalid_advertisement_link")
        require(
            type(peer) is bytes and len(peer) == 32 and peer != bytes(32),
            "invalid_advertisement_link_peer",
        )
        require(type(mtu) is int and 1280 <= mtu <= 1500, "invalid_advertisement_link_mtu")
        self.channel = channel
        self.learner = learner
        self.link_id = link_id
        self.peer = peer
        self.mtu = mtu
        self.stream = RouteAdvertisementStream()
        self.sent_advertisements = 0
        self.received_advertisements = 0
        self.installed_routes = 0
        self.last_received_sequence = None

    def send(self, advertisement):
        require(
            type(advertisement) is RouteAdvertisement,
            "invalid_route_advertisement",
        )
        self.channel.send(self.stream.encode(advertisement))
        self.sent_advertisements += 1

    def receive(self, data):
        for advertisement in self.stream.feed(data):
            installed = self.learner.accept(
                advertisement,
                link_id=self.link_id,
                next_hop=self.peer,
                link_mtu=self.mtu,
            )
            self.installed_routes += installed
            self.received_advertisements += 1
            self.last_received_sequence = advertisement.sequence

    def drain(self):
        count = 0
        while self.channel.buffered_receive_bytes:
            data = self.channel.recv()
            require(bool(data), "advertisement_link_empty_receive")
            self.receive(data)
            count += len(data)
        return count

    def assert_closed(self):
        self.stream.assert_closed()

    def snapshot(self):
        return {
            "link_id": self.link_id,
            "peer": self.peer.hex(),
            "mtu": self.mtu,
            "sent_advertisements": self.sent_advertisements,
            "received_advertisements": self.received_advertisements,
            "installed_routes": self.installed_routes,
            "last_received_sequence": self.last_received_sequence,
            "buffered_bytes": self.stream.buffered_bytes,
        }
