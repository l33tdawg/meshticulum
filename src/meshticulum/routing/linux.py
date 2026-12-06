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
        require(route.mtu <= mtu, "linux_tun_route_mtu_exceeds_interface")
        commands.append((
            f"-{route.prefix.version}",
            "route",
            "add",
            str(route.prefix),
            "dev",
            interface,
            "mtu",
            str(route.mtu),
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


class LinuxLearnedRouteManager:
    """Mirror validated learned prefixes into the kernel route table."""

    def __init__(
        self,
        interface,
        *,
        metric=10,
        interface_mtu=1500,
        ip_command=None,
        runner=subprocess.run,
    ):
        require(sys.platform.startswith("linux"), "linux_tun_required")
        require(
            type(interface) is str
            and 1 <= len(interface) <= 15
            and interface.isascii()
            and all(value.isalnum() or value in "-_" for value in interface),
            "invalid_linux_tun_name",
        )
        require(type(metric) is int and 1 <= metric <= 0xFFFFFFFF, "invalid_route_metric")
        require(type(interface_mtu) is int and 1280 <= interface_mtu <= MAX_IP_PACKET_BYTES,
                "invalid_linux_tun_mtu")
        command = ip_command or shutil.which("ip")
        require(type(command) is str and command, "linux_ip_command_missing")
        require(callable(runner), "invalid_linux_command_runner")
        self.interface = interface
        self.metric = metric
        self.interface_mtu = interface_mtu
        self.command = command
        self.runner = runner
        self.installed = {}

    def _run(self, action, prefix, mtu):
        result = self.runner(
            [
                self.command,
                f"-{prefix.version}",
                "route",
                action,
                str(prefix),
                "dev",
                self.interface,
                "mtu",
                str(mtu),
                "metric",
                str(self.metric),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        require(result.returncode == 0, "linux_learned_route_configuration_failed")

    def sync(self, prefixes):
        require(type(prefixes) in (list, tuple), "invalid_learned_route_set")
        current = {}
        for value in prefixes:
            if type(value) is dict:
                require(
                    set(value) == {"prefix", "mtu"},
                    "invalid_learned_route",
                )
                prefix = value["prefix"]
                mtu = value["mtu"]
            else:
                prefix = value
                mtu = MAX_IP_PACKET_BYTES
            network = ipaddress.ip_network(prefix, strict=False)
            require(
                0 < network.prefixlen <= network.max_prefixlen
                and not network.is_multicast
                and not network.is_unspecified
                and type(mtu) is int
                and 1280 <= mtu <= MAX_IP_PACKET_BYTES,
                "invalid_learned_route",
            )
            current[network] = min(mtu, self.interface_mtu)
        removed = []
        added = []
        for prefix in sorted(set(self.installed) - set(current), key=str):
            self._run("del", prefix, self.installed[prefix])
            del self.installed[prefix]
            removed.append(str(prefix))
        for prefix in sorted(
            {
                prefix for prefix, mtu in current.items()
                if self.installed.get(prefix) != mtu
            },
            key=str,
        ):
            self._run("replace", prefix, current[prefix])
            self.installed[prefix] = current[prefix]
            added.append(str(prefix))
        return {"added": added, "removed": removed}

    def snapshot(self):
        return {
            "interface": self.interface,
            "metric": self.metric,
            "interface_mtu": self.interface_mtu,
            "installed": sorted(str(prefix) for prefix in self.installed),
            "mtus": {
                str(prefix): mtu
                for prefix, mtu in sorted(self.installed.items(), key=lambda row: str(row[0]))
            },
        }
