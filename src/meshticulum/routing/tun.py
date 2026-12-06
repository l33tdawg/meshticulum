"""Caller-owned TUN-like packet descriptor adapter."""

import os

from meshticulum.transport.errors import require

from .packet import MAX_IP_PACKET_BYTES, RoutedPacket


class TunPacketAdapter:
    """Read and write complete IP packets on a caller-supplied packet fd.

    This does not create or configure a Linux TUN interface. The owning host
    application does that separately and hands over a duplicate descriptor.
    """

    def __init__(self, descriptor, *, max_packet_bytes=MAX_IP_PACKET_BYTES):
        require(type(descriptor) is int and descriptor >= 0, "invalid_tun_descriptor")
        require(
            type(max_packet_bytes) is int
            and 20 <= max_packet_bytes <= MAX_IP_PACKET_BYTES,
            "invalid_tun_packet_limit",
        )
        self.fd = os.dup(descriptor)
        os.set_inheritable(self.fd, False)
        self.max_packet_bytes = max_packet_bytes
        self.closed = False

    def _live(self):
        require(not self.closed, "tun_adapter_closed")

    def read_packet(self):
        self._live()
        value = os.read(self.fd, self.max_packet_bytes + 1)
        require(bool(value), "tun_read_empty")
        require(len(value) <= self.max_packet_bytes, "tun_packet_too_large")
        return value

    def read_and_route(self, router):
        """Read one IP packet and pass it to the router as locally originated."""
        self._live()
        require(
            callable(getattr(router, "send", None)),
            "invalid_tun_router",
        )
        return router.send(self.read_packet())

    def deliver(self, packet):
        """Router delivery callback: write one complete IP packet."""
        self._live()
        require(type(packet) is RoutedPacket, "invalid_tun_routed_packet")
        value = memoryview(packet.ip_packet)
        written = 0
        while value:
            count = os.write(self.fd, value)
            require(count > 0, "tun_write_failed")
            value = value[count:]
            written += count
        require(written == len(packet.ip_packet), "tun_partial_write")
        return written

    def close(self):
        if not self.closed:
            self.closed = True
            os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, kind, error, trace):
        self.close()
