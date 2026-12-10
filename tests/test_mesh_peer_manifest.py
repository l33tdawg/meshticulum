"""Strict multi-radio peer manifest controls; no hardware."""

import hashlib
import json

import pytest

from meshticulum.routing import PeerManifest, load_peer_manifest
from meshticulum.transport import TransportError


def peer(link_id, device):
    return {
        "link_id": link_id,
        "grant_directory": f"/secure/{link_id}",
        "grant_sha256": "1" * 64,
        "admission": "/secure/admission.json",
        "admission_sha256": "2" * 64,
        "firmware_source": "/secure/firmware.json",
        "firmware_source_sha256": "3" * 64,
        "unit": "relay-b",
        "interface": "usb",
        "device": device,
        "usb_serial": f"serial-{link_id}",
    }


def document():
    return {
        "schema": "meshticulum.mesh-peers.v1",
        "peers": [
            peer("to-a", "/dev/serial/by-id/radio-a"),
            peer("to-c", "/dev/serial/by-id/radio-c"),
        ],
    }


def encoded(value):
    return json.dumps(value, sort_keys=True).encode("ascii")


def test_peer_manifest_accepts_two_independent_radios():
    raw = encoded(document())
    manifest = PeerManifest.from_bytes(
        raw,
        expected_sha256=hashlib.sha256(raw).hexdigest(),
    )
    assert [peer.link_id for peer in manifest.peers] == ["to-a", "to-c"]
    assert manifest.radio_mode == "independent_usb"
    assert manifest.sha256 == hashlib.sha256(raw).hexdigest()


def test_peer_manifest_refuses_duplicate_radio_identity():
    value = document()
    value["peers"][1]["device"] = value["peers"][0]["device"]
    value["peers"][1]["usb_serial"] = value["peers"][0]["usb_serial"]
    raw = encoded(value)
    manifest = PeerManifest.from_bytes(
        raw,
        expected_sha256=hashlib.sha256(raw).hexdigest(),
    )
    assert manifest.radio_mode == "shared_usb"
    assert len({peer.device for peer in manifest.peers}) == 1
    assert len({peer.usb_serial for peer in manifest.peers}) == 1


def test_peer_manifest_accepts_mixed_usb_hat_links():
    value = document()
    value["peers"][1] = {
        "link_id": "to-c",
        "grant_directory": "/secure/to-c",
        "grant_sha256": "3" * 64,
        "admission": "/secure/admission.json",
        "admission_sha256": "2" * 64,
        "firmware_source": "/secure/firmware.json",
        "firmware_source_sha256": "4" * 64,
        "unit": "relay-b",
        "interface": "hat",
        "hat_spi_hz": 4000000,
    }
    raw = encoded(value)
    manifest = PeerManifest.from_bytes(
        raw,
        expected_sha256=hashlib.sha256(raw).hexdigest(),
    )
    assert manifest.radio_mode == "mixed"


def test_peer_manifest_refuses_conflicting_shared_radio_serials():
    value = document()
    value["peers"][1]["device"] = value["peers"][0]["device"]
    value["peers"][1]["usb_serial"] = "serial-different"
    raw = encoded(value)
    with pytest.raises(TransportError, match="duplicate_mesh_peer_radio_identity"):
        PeerManifest.from_bytes(
            raw,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
        )


def test_peer_manifest_refuses_conflicting_shared_radio_options():
    value = document()
    value["peers"][1]["device"] = value["peers"][0]["device"]
    value["peers"][1]["usb_serial"] = value["peers"][0]["usb_serial"]
    value["peers"][1]["event_complete_inventory"] = True
    raw = encoded(value)
    with pytest.raises(
        TransportError,
        match="shared_mesh_peer_hardware_options_differ",
    ):
        PeerManifest.from_bytes(
            raw,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
        )


def test_peer_manifest_refuses_duplicate_usb_identity_in_mixed_mode():
    value = document()
    value["peers"][1] = {
        "link_id": "to-d",
        "grant_directory": "/secure/to-d",
        "grant_sha256": "4" * 64,
        "admission": "/secure/admission.json",
        "admission_sha256": "2" * 64,
        "firmware_source": "/secure/firmware.json",
        "firmware_source_sha256": "3" * 64,
        "unit": "relay-b",
        "interface": "hat",
        "hat_spi_hz": 4000000,
    }
    value["peers"].append(
        peer("to-e", value["peers"][0]["device"])
    )
    value["peers"][2]["usb_serial"] = value["peers"][0]["usb_serial"]
    raw = encoded(value)
    with pytest.raises(TransportError, match="duplicate_mesh_peer_radio_identity"):
        PeerManifest.from_bytes(
            raw,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
        )


def test_peer_manifest_refuses_digest_mismatch():
    with pytest.raises(TransportError, match="mesh_peer_manifest_digest_mismatch"):
        PeerManifest.from_bytes(encoded(document()), expected_sha256="0" * 64)


def test_peer_manifest_validates_per_link_mtu():
    value = document()
    value["peers"][1]["mtu"] = 1279
    raw = encoded(value)
    with pytest.raises(TransportError, match="invalid_mesh_peer_mtu"):
        PeerManifest.from_bytes(
            raw,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
        )


def test_peer_manifest_loader_requires_private_owned_file(tmp_path):
    raw = encoded(document())
    digest = hashlib.sha256(raw).hexdigest()
    path = tmp_path / "peers.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    assert load_peer_manifest(path, expected_sha256=digest).sha256 == digest
    path.chmod(0o644)
    with pytest.raises(TransportError, match="unsafe_mesh_peer_manifest"):
        load_peer_manifest(path, expected_sha256=digest)
