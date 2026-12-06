"""Caller-owned TUN-like packet descriptor adapter."""

import fcntl
import os
import struct
import sys

from meshticulum.transport.errors import require

from .packet import MAX_IP_PACKET_BYTES, RoutedPacket


LINUX_TUNSETIFF = 0x400454CA
LINUX_IFF_TUN = 0x0001
LINUX_IFF_NO_PI = 0x1000


class LinuxTun:
    """Create and exclusively own one Linux TUN interface.

    Address and route configuration remain explicit operator actions. Closing
    this object releases the interface because it is not created with
    IFF_PERSIST.
    """

    def __init__(self, name, *, max_packet_bytes=MAX_IP_PACKET_BYTES):
        require(sys.platform.startswith("linux"), "linux_tun_required")
        require(
            type(name) is str
            and 1 <= len(name) <= 15
            and name.isascii()
            and all(value.isalnum() or value in "-_" for value in name),
            "invalid_linux_tun_name",
        )
        require(
            type(max_packet_bytes) is int
            and 20 <= max_packet_bytes <= MAX_IP_PACKET_BYTES,
            "invalid_tun_packet_limit",
        )
        descriptor = os.open(
            "/dev/net/tun",
            os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC,
        )
        try:
            request = struct.pack(
                "16sH",
                name.encode("ascii"),
                LINUX_IFF_TUN | LINUX_IFF_NO_PI,
            )
            configured = fcntl.ioctl(descriptor, LINUX_TUNSETIFF, request)
            self.name = configured[:16].split(b"\0", 1)[0].decode("ascii")
            require(self.name == name, "linux_tun_name_changed")
        except BaseException:
            os.close(descriptor)
            raise
        self.fd = descriptor
        self.max_packet_bytes = max_packet_bytes
        self.closed = False

    def _live(self):
        require(not self.closed, "linux_tun_closed")

    def read_packet(self):
        self._live()
        return os.read(self.fd, self.max_packet_bytes + 1)

    def deliver(self, packet):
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
