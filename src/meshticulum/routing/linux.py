"""Explicit Linux interface setup for the routed-mesh TUN boundary."""

import ipaddress
import shutil
import subprocess
import sys

from meshticulum.transport.errors import require

from .config import OverlayConfig
from .packet import MAX_IP_PACKET_BYTES


def configure_linux_tun(
    interface,
    config,
    *,
    mtu=1500,
    ip_command=None,
    runner=subprocess.run,
):
    """Assign configured host addresses and static routes to one TUN."""
    require(sys.platform.startswith("linux"), "linux_tun_required")
    require(type(config) is OverlayConfig, "invalid_routed_mesh_config")
    require(
        type(interface) is str
        and 1 <= len(interface) <= 15
        and interface.isascii()
        and all(value.isalnum() or value in "-_" for value in interface),
        "invalid_linux_tun_name",
    )
    require(
        type(mtu) is int and 1280 <= mtu <= MAX_IP_PACKET_BYTES,
        "invalid_linux_tun_mtu",
    )
    command = ip_command or shutil.which("ip")
    require(type(command) is str and command, "linux_ip_command_missing")
    require(callable(runner), "invalid_linux_command_runner")
    commands = [
        ("link", "set", "dev", interface, "mtu", str(mtu), "up"),
    ]
    for value in config.addresses:
        address = ipaddress.ip_address(value)
        commands.append((
            f"-{address.version}",
            "address",
            "add",
            f"{address}/{address.max_prefixlen}",
            "dev",
            interface,
        ))
    for route in config.routes:
        commands.append((
            f"-{route.prefix.version}",
            "route",
            "add",
            str(route.prefix),
            "dev",
            interface,
            "metric",
            str(route.metric),
        ))
    completed = []
    for arguments in commands:
        result = runner(
            [command, *arguments],
            capture_output=True,
            text=True,
            timeout=10,
        )
        require(result.returncode == 0, "linux_tun_configuration_failed")
        completed.append(list(arguments))
    return completed
