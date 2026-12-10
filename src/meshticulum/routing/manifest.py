"""Bounded peer manifest for one local single- or multi-radio mesh node."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from meshticulum.transport.errors import require


SCHEMA = "meshticulum.mesh-peers.v1"
MAX_MANIFEST_BYTES = 65536
MAX_PEERS = 8
SHA256 = re.compile(r"[0-9a-f]{64}")


def _digest(value, reason):
    require(type(value) is str and SHA256.fullmatch(value) is not None, reason)
    return value


def _absolute_path(value, reason):
    require(type(value) is str and value, reason)
    path = Path(value)
    require(path.is_absolute(), reason)
    return path


def _link_id(value):
    require(
        type(value) is str
        and 1 <= len(value) <= 64
        and value.isascii()
        and all(character.isalnum() or character in "-_" for character in value),
        "invalid_mesh_peer_link_id",
    )
    return value


def _unit(value):
    require(
        type(value) is str
        and 1 <= len(value) <= 64
        and value.isascii()
        and all(character.isalnum() or character in "-_" for character in value),
        "invalid_mesh_peer_unit",
    )
    return value


@dataclass(frozen=True, slots=True)
class PeerSpec:
    link_id: str
    grant_directory: Path
    grant_sha256: str
    admission: Path
    admission_sha256: str
    firmware_source: Path
    firmware_source_sha256: str
    unit: str
    interface: str
    device: Path | None = None
    usb_serial: str | None = None
    hat_spi_hz: int | None = None
    event_complete_inventory: bool = False
    mtu: int = 1500

    def __post_init__(self):
        _link_id(self.link_id)
        require(self.grant_directory.is_absolute(), "invalid_mesh_peer_grant_directory")
        require(self.admission.is_absolute(), "invalid_mesh_peer_admission")
        require(self.firmware_source.is_absolute(), "invalid_mesh_peer_firmware")
        _digest(self.grant_sha256, "invalid_mesh_peer_grant_digest")
        _digest(self.admission_sha256, "invalid_mesh_peer_admission_digest")
        _digest(self.firmware_source_sha256, "invalid_mesh_peer_firmware_digest")
        _unit(self.unit)
        require(self.interface in ("usb", "hat"), "invalid_mesh_peer_interface")
        require(
            type(self.event_complete_inventory) is bool,
            "invalid_mesh_peer_event_inventory",
        )
        require(type(self.mtu) is int and 1280 <= self.mtu <= 1500,
                "invalid_mesh_peer_mtu")
        if self.interface == "usb":
            require(
                isinstance(self.device, Path)
                and self.device.is_absolute()
                and type(self.usb_serial) is str
                and self.usb_serial.isascii()
                and self.usb_serial,
                "mesh_peer_usb_identity_required",
            )
            require(self.hat_spi_hz is None, "mesh_peer_usb_hat_option")
        else:
            require(
                self.device is None
                and self.usb_serial is None
                and (
                    self.hat_spi_hz is None
                    or self.hat_spi_hz in (1000000, 4000000)
                ),
                "mesh_peer_hat_identity_invalid",
            )

    @classmethod
    def from_dict(cls, value):
        allowed = {
            "link_id",
            "grant_directory",
            "grant_sha256",
            "admission",
            "admission_sha256",
            "firmware_source",
            "firmware_source_sha256",
            "unit",
            "interface",
            "device",
            "usb_serial",
            "hat_spi_hz",
            "event_complete_inventory",
            "mtu",
        }
        required = {
            "link_id",
            "grant_directory",
            "grant_sha256",
            "admission",
            "admission_sha256",
            "firmware_source",
            "firmware_source_sha256",
            "unit",
            "interface",
        }
        require(
            type(value) is dict
            and required <= set(value)
            and set(value) <= allowed,
            "invalid_mesh_peer",
        )
        return cls(
            link_id=value["link_id"],
            grant_directory=_absolute_path(
                value["grant_directory"],
                "invalid_mesh_peer_grant_directory",
            ),
            grant_sha256=value["grant_sha256"],
            admission=_absolute_path(
                value["admission"],
                "invalid_mesh_peer_admission",
            ),
            admission_sha256=value["admission_sha256"],
            firmware_source=_absolute_path(
                value["firmware_source"],
                "invalid_mesh_peer_firmware",
            ),
            firmware_source_sha256=value["firmware_source_sha256"],
            unit=value["unit"],
            interface=value["interface"],
            device=(
                None
                if "device" not in value
                else _absolute_path(value["device"], "invalid_mesh_peer_device")
            ),
            usb_serial=value.get("usb_serial"),
            hat_spi_hz=value.get("hat_spi_hz"),
            event_complete_inventory=value.get(
                "event_complete_inventory",
                False,
            ),
            mtu=value.get("mtu", 1500),
        )

    def snapshot(self):
        return {
            "link_id": self.link_id,
            "grant_directory": str(self.grant_directory),
            "grant_sha256": self.grant_sha256,
            "admission": str(self.admission),
            "admission_sha256": self.admission_sha256,
            "firmware_source": str(self.firmware_source),
            "firmware_source_sha256": self.firmware_source_sha256,
            "unit": self.unit,
            "interface": self.interface,
            "device": None if self.device is None else str(self.device),
            "usb_serial": self.usb_serial,
            "hat_spi_hz": self.hat_spi_hz,
            "event_complete_inventory": self.event_complete_inventory,
            "mtu": self.mtu,
        }


@dataclass(frozen=True, slots=True)
class PeerManifest:
    peers: tuple[PeerSpec, ...]
    sha256: str

    def __post_init__(self):
        require(
            type(self.peers) is tuple
            and 1 <= len(self.peers) <= MAX_PEERS
            and all(type(peer) is PeerSpec for peer in self.peers),
            "invalid_mesh_peer_manifest",
        )
        require(
            len({peer.link_id for peer in self.peers}) == len(self.peers),
            "duplicate_mesh_peer_link",
        )
        require(
            len({peer.grant_directory for peer in self.peers}) == len(self.peers),
            "duplicate_mesh_peer_grant",
        )
        require(
            len({peer.unit for peer in self.peers}) == 1,
            "mesh_peer_units_differ",
        )
        usb = [peer for peer in self.peers if peer.interface == "usb"]
        if usb:
            devices = {peer.device for peer in usb}
            serials = {peer.usb_serial for peer in usb}
            shared = len(devices) == len(serials) == 1
            independent = len(devices) == len(serials) == len(usb)
            require(
                independent or (len(usb) == len(self.peers) and shared),
                "duplicate_mesh_peer_radio_identity",
            )
            if shared and len(usb) == len(self.peers):
                require(
                    len({peer.event_complete_inventory for peer in usb}) == 1,
                    "shared_mesh_peer_hardware_options_differ",
                )
        _digest(self.sha256, "invalid_mesh_peer_manifest_digest")

    @classmethod
    def from_bytes(cls, raw, *, expected_sha256):
        require(
            type(raw) is bytes and 0 < len(raw) <= MAX_MANIFEST_BYTES,
            "invalid_mesh_peer_manifest_file",
        )
        _digest(expected_sha256, "invalid_mesh_peer_manifest_digest")
        actual = hashlib.sha256(raw).hexdigest()
        require(actual == expected_sha256, "mesh_peer_manifest_digest_mismatch")
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("invalid_mesh_peer_manifest") from error
        require(
            type(value) is dict
            and set(value) == {"schema", "peers"}
            and value["schema"] == SCHEMA
            and type(value["peers"]) is list,
            "invalid_mesh_peer_manifest",
        )
        return cls(
            tuple(PeerSpec.from_dict(peer) for peer in value["peers"]),
            actual,
        )

    @property
    def radio_mode(self):
        usb = [peer for peer in self.peers if peer.interface == "usb"]
        if len(usb) == len(self.peers):
            if (
                len({peer.device for peer in usb}) == 1
                and len({peer.usb_serial for peer in usb}) == 1
            ):
                return "shared_usb"
            return "independent_usb"
        return "mixed"

    def snapshot(self):
        return {
            "schema": SCHEMA,
            "sha256": self.sha256,
            "radio_mode": self.radio_mode,
            "peers": [peer.snapshot() for peer in self.peers],
        }


def load(path, *, expected_sha256):
    path = Path(path).absolute()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) & 0o077 == 0
            and info.st_nlink == 1
            and 0 < info.st_size <= MAX_MANIFEST_BYTES,
            "unsafe_mesh_peer_manifest",
        )
        raw = os.read(descriptor, MAX_MANIFEST_BYTES + 1)
    finally:
        os.close(descriptor)
    require(len(raw) == info.st_size, "mesh_peer_manifest_changed")
    return PeerManifest.from_bytes(raw, expected_sha256=expected_sha256)
