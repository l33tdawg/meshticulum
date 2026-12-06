"""Carry complete MRT1 packets over one ordered Meshticulum fabric channel."""

from meshticulum.transport.errors import require

from .router import PacketRouter, RoutingLink
from .stream import PacketStream


class FabricPacketLink:
    """Bridge one direct peer's fabric channel to a PacketRouter."""

    def __init__(self, router, channel, *, link_id, peer):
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
        self.router = router
        self.channel = channel
        self.link_id = link_id
        self.peer = peer
        self.stream = PacketStream(max_packet_bytes=router.max_packet_bytes)
        self.sent_packets = 0
        self.received_packets = 0
        router.add_link(RoutingLink(link_id, peer, self._send))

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
