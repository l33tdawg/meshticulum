"""Verify two initiated TUN links and one multi-peer relay as A-B-C records."""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import time


SHA = re.compile(r"[0-9a-f]{64}")


def require(value, reason):
    if not value:
        raise SystemExit(reason)


def sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def load(path):
    value = json.loads(Path(path).read_bytes())
    require(type(value) is dict, "invalid_mesh_acceptance_record")
    return value


def local_prefixes(record):
    routes = record.get("router", {}).get("routes", [])
    require(type(routes) is list, "invalid_mesh_router_routes")
    return {
        row["prefix"]
        for row in routes
        if type(row) is dict and row.get("kind") == "local"
    }


def local_host_addresses(record):
    addresses = set()
    for prefix in local_prefixes(record):
        try:
            network = ipaddress.ip_network(prefix, strict=False)
        except ValueError as error:
            raise SystemExit("invalid_mesh_local_address") from error
        require(
            network.prefixlen == network.max_prefixlen,
            "invalid_mesh_local_address",
        )
        addresses.add(network.network_address)
    return addresses


def learned_prefixes(record):
    advertisements = record.get("route_advertisements")
    require(type(advertisements) is dict, "mesh_dynamic_routes_required")
    learned = advertisements.get("learned")
    require(type(learned) is list, "invalid_mesh_learned_routes")
    return {
        row["prefix"]
        for row in learned
        if type(row) is dict
    }


def learned_mtus(record):
    advertisements = record.get("route_advertisements")
    require(type(advertisements) is dict, "mesh_dynamic_routes_required")
    learned = advertisements.get("learned")
    require(type(learned) is list, "invalid_mesh_learned_routes")
    values = {}
    for row in learned:
        require(
            type(row) is dict
            and type(row.get("prefix")) is str
            and type(row.get("mtu")) is int
            and 1280 <= row["mtu"] <= 1500,
            "invalid_mesh_learned_route",
        )
        values[row["prefix"]] = row["mtu"]
    return values


def load_single(value):
    required = {
        "schema",
        "meshticulum_version",
        "role",
        "unit",
        "link_id",
        "grant_digest",
        "session_id",
        "generation",
        "tun_name",
        "tun_mtu",
        "fabric_service",
        "packets_sent_to_fabric",
        "packets_received_from_fabric",
        "router",
        "channel",
        "route_channel_closed",
        "route_advertisements",
        "attempt_journal",
        "transport",
        "cleanup_completed",
        "close_outcome",
    }
    require(
        required <= set(value)
        and value["schema"] == "meshticulum.ip-radio-service-run.v1",
        "invalid_mesh_single_endpoint",
    )
    require(value["role"] == "initiator", "mesh_leaf_must_be_initiator")
    require(value["route_channel_closed"] is True, "mesh_leaf_route_channel_open")
    require(value["close_outcome"] == "complete", "mesh_leaf_close_incomplete")
    require(value["cleanup_completed"] is True, "mesh_leaf_cleanup_missing")
    require(
        sha(value["grant_digest"])
        and re.fullmatch(r"[0-9a-f]{32}", value["session_id"]) is not None
        and re.fullmatch(r"[0-9a-f]{32}", value["generation"]) is not None,
        "invalid_mesh_leaf_identity",
    )
    require(
        value["channel"].get("state") == "closed"
        and value["channel"].get("reason") is None,
        "mesh_leaf_data_channel_open",
    )
    require(
        value["transport"].get("state") == "complete",
        "mesh_leaf_transport_incomplete",
    )
    require(
        value["attempt_journal"].get("fenced") is False
        and type(value["attempt_journal"].get("attempts")) is int
        and value["attempt_journal"]["attempts"] > 0,
        "invalid_mesh_leaf_attempt_journal",
    )
    require(
        type(value["packets_sent_to_fabric"]) is int
        and value["packets_sent_to_fabric"] > 0
        and type(value["packets_received_from_fabric"]) is int
        and value["packets_received_from_fabric"] > 0,
        "invalid_mesh_leaf_packet_counter",
    )
    return value


def load_relay(value):
    required = {
        "schema",
        "meshticulum_version",
        "node_id",
        "manifest_sha256",
        "radio_mode",
        "tun_name",
        "tun_mtu",
        "fabric_service",
        "route_service",
        "dynamic_routes",
        "router",
        "mesh",
        "kernel_routes",
        "peers",
        "close_complete",
        "cleanup_completed",
    }
    require(
        required <= set(value)
        and value["schema"] == "meshticulum.mesh-radio-service-run.v1",
        "invalid_mesh_relay_record",
    )
    require(value["dynamic_routes"] is True, "mesh_relay_dynamic_routes_required")
    require(
        value["radio_mode"] in {"shared_usb", "independent_usb", "mixed"},
        "invalid_mesh_relay_radio_mode",
    )
    require(value["close_complete"] is True, "mesh_relay_close_incomplete")
    require(value["cleanup_completed"] is True, "mesh_relay_cleanup_missing")
    require(sha(value["manifest_sha256"]), "invalid_mesh_manifest_digest")
    require(
        re.fullmatch(r"[0-9a-f]{64}", value["node_id"]) is not None,
        "invalid_mesh_relay_node",
    )
    require(type(value["peers"]) is list and len(value["peers"]) == 2,
            "mesh_relay_requires_two_peers")
    require(
        len({peer.get("unit") for peer in value["peers"] if type(peer) is dict}) == 1,
        "mesh_relay_units_differ",
    )
    require(value["router"].get("counters", {}).get("forwarded", 0) > 0,
            "mesh_relay_forwarding_not_observed")
    error_sources = value["router"].get("icmp_error_sources")
    require(type(error_sources) is dict, "mesh_relay_icmp_error_sources_missing")
    for source, count in error_sources.items():
        try:
            ipaddress.ip_address(source)
        except ValueError as error:
            raise SystemExit("invalid_mesh_icmp_error_source") from error
        require(
            type(count) is int and count > 0,
            "invalid_mesh_icmp_error_source",
        )
    for peer in value["peers"]:
        require(
            type(peer) is dict
            and peer.get("role") == "responder"
            and peer.get("interface") in {"usb", "hat"}
            and peer.get("disconnected") is False
            and peer.get("data_channel", {}).get("state") == "closed"
            and peer.get("route_channel", {}).get("state") == "closed"
            and peer.get("transport", {}).get("state") == "complete"
            and peer.get("attempt_journal", {}).get("fenced") is False
            and peer.get("attempt_journal", {}).get("attempts", 0) > 0
            and peer.get("packets_sent_to_fabric", 0) > 0
            and peer.get("packets_received_from_fabric", 0) > 0
            and type(peer.get("link_mtu")) is int
            and 1280 <= peer["link_mtu"] <= 1500,
            "invalid_mesh_relay_peer",
        )
        if peer["interface"] == "usb":
            require(
                sha(peer.get("device_identity_sha256")),
                "invalid_mesh_relay_usb_identity",
            )
        else:
            require(
                peer.get("device_identity_sha256") is None,
                "invalid_mesh_relay_hat_identity",
            )
    usb_identities = {
        peer["device_identity_sha256"]
        for peer in value["peers"]
        if peer["interface"] == "usb"
    }
    mode = value["radio_mode"]
    if mode == "shared_usb":
        require(
            all(peer["interface"] == "usb" for peer in value["peers"])
            and len(usb_identities) == 1,
            "mesh_relay_shared_radio_identity_mismatch",
        )
    elif mode == "independent_usb":
        require(
            all(peer["interface"] == "usb" for peer in value["peers"])
            and len(usb_identities) == 2,
            "mesh_relay_independent_radio_identity_mismatch",
        )
    else:
        require(
            any(peer["interface"] == "usb" for peer in value["peers"])
            and any(peer["interface"] == "hat" for peer in value["peers"]),
            "invalid_mesh_relay_mixed_radio_identity",
        )
    return value


def load_application(value):
    required = {
        "schema",
        "status",
        "unit",
        "peer_unit",
        "source",
        "destination",
        "ports",
        "tests",
        "scope",
    }
    require(
        required <= set(value)
        and value["schema"] == "meshticulum.mesh-application-probe.v1"
        and value["status"] == "passed",
        "invalid_mesh_application_evidence",
    )
    require(
        type(value["unit"]) is str
        and type(value["peer_unit"]) is str
        and type(value["source"]) is dict
        and type(value["destination"]) is dict
        and set(value["source"]) == {"ipv4", "ipv6"}
        and set(value["destination"]) == {"ipv4", "ipv6"}
        and type(value["tests"]) is list
        and value["scope"]
        == "application traffic over an already routed IP path; not radio evidence",
        "invalid_mesh_application_evidence",
    )
    for family, version in (("ipv4", 4), ("ipv6", 6)):
        try:
            source = ipaddress.ip_address(value["source"][family])
            destination = ipaddress.ip_address(value["destination"][family])
        except ValueError as error:
            raise SystemExit("invalid_mesh_application_address") from error
        require(
            source.version == destination.version == version,
            "invalid_mesh_application_address",
        )
    observed = {
        (row.get("family"), row.get("operation"))
        for row in value["tests"]
        if type(row) is dict and row.get("status") == "passed"
    }
    required_tests = {
        (family, operation)
        for family in ("ipv4", "ipv6")
        for operation in ("ping", "tcp_echo", "http", "messaging")
    }
    require(
        len(value["tests"]) == len(required_tests)
        and observed == required_tests,
        "mesh_application_acceptance_incomplete",
    )
    return value


def match_peer(relay, leaf):
    matches = [
        peer for peer in relay["peers"]
        if peer["grant_digest"] == leaf["grant_digest"]
        and peer["session_id"] == leaf["session_id"]
        and peer["generation"] == leaf["generation"]
    ]
    require(len(matches) == 1, "mesh_relay_leaf_session_mismatch")
    peer = matches[0]
    require(peer["remote_peer"] == leaf["router"]["node_id"],
            "mesh_relay_leaf_node_mismatch")
    require(
        leaf["fabric_service"] == relay["fabric_service"]
        and leaf["packets_sent_to_fabric"]
        == peer["packets_received_from_fabric"]
        and leaf["packets_received_from_fabric"]
        == peer["packets_sent_to_fabric"],
        "mesh_relay_leaf_packet_mismatch",
    )
    return peer


def verify(left, relay, right, left_application, right_application):
    left = load_single(load(left))
    relay = load_relay(load(relay))
    right = load_single(load(right))
    left_application = load_application(load(left_application))
    right_application = load_application(load(right_application))
    require(
        left["meshticulum_version"]
        == relay["meshticulum_version"]
        == right["meshticulum_version"],
        "mesh_package_version_mismatch",
    )
    require(
        len({left["unit"], relay["peers"][0]["unit"], right["unit"]})
        == 3,
        "mesh_requires_three_distinct_units",
    )
    require(
        left["tun_mtu"] == relay["tun_mtu"] == right["tun_mtu"],
        "mesh_tun_mtu_mismatch",
    )
    left_peer = match_peer(relay, left)
    right_peer = match_peer(relay, right)
    require(
        left_peer["link_id"] != right_peer["link_id"],
        "mesh_relay_links_not_distinct",
    )
    require(
        left_peer["link_mtu"] != right_peer["link_mtu"]
        and min(left_peer["link_mtu"], right_peer["link_mtu"]) == 1280,
        "mesh_mixed_path_mtu_not_observed",
    )

    left_local = local_prefixes(left)
    right_local = local_prefixes(right)
    left_addresses = local_host_addresses(left)
    right_addresses = local_host_addresses(right)
    require(
        {address.version for address in left_addresses} == {4, 6}
        and {address.version for address in right_addresses} == {4, 6},
        "mesh_ipv4_and_ipv6_local_addresses_required",
    )
    for evidence, unit, peer_unit, source_set, destination_set, label in (
        (
            left_application,
            left["unit"],
            right["unit"],
            left_addresses,
            right_addresses,
            "left_to_right",
        ),
        (
            right_application,
            right["unit"],
            left["unit"],
            right_addresses,
            left_addresses,
            "right_to_left",
        ),
    ):
        require(
            evidence["unit"] == unit and evidence["peer_unit"] == peer_unit,
            f"mesh_{label}_application_unit_mismatch",
        )
        require(
            all(
                ipaddress.ip_address(evidence["source"][family]) in source_set
                and ipaddress.ip_address(evidence["destination"][family]) in destination_set
                for family in ("ipv4", "ipv6")
            ),
            f"mesh_{label}_application_address_mismatch",
        )
    relay_learned = {
        row["prefix"]
        for row in relay["mesh"]["learned"]
        if type(row) is dict
    }
    require(
        left_local
        and right_local
        and left_local <= relay_learned
        and right_local <= relay_learned
        and right_local <= learned_prefixes(left)
        and left_local <= learned_prefixes(right),
        "mesh_dynamic_route_propagation_incomplete",
    )
    require(
        right_local <= relay_learned and left_local <= relay_learned,
        "mesh_relay_learned_inventory_mismatch",
    )
    minimum_path_mtu = min(left_peer["link_mtu"], right_peer["link_mtu"])
    left_mtus = learned_mtus(left)
    right_mtus = learned_mtus(right)
    require(
        all(left_mtus.get(prefix) == minimum_path_mtu for prefix in right_local)
        and all(right_mtus.get(prefix) == minimum_path_mtu for prefix in left_local),
        "mesh_path_mtu_mismatch",
    )
    error_sources = {
        ipaddress.ip_address(source)
        for source in relay["router"]["icmp_error_sources"]
    }
    for addresses, label in (
        (left_addresses, "left"),
        (right_addresses, "right"),
    ):
        require(
            all(
                any(
                    address.version == version and address in error_sources
                    for address in addresses
                )
                for version in (4, 6)
            ),
            f"mesh_{label}_icmp_pmtu_error_missing",
        )
    installed = set(relay["kernel_routes"]["installed"])
    require(
        right_local <= installed and left_local <= installed,
        "mesh_relay_kernel_routes_missing",
    )
    kernel_mtus = relay["kernel_routes"].get("mtus")
    require(type(kernel_mtus) is dict, "mesh_relay_kernel_mtus_missing")
    require(
        all(
            kernel_mtus.get(prefix) == minimum_path_mtu
            for prefix in right_local | left_local
        ),
        "mesh_relay_kernel_path_mtu_mismatch",
    )
    require(relay["route_service"] == "mrta", "mesh_route_service_not_mrta")
    return {
        "schema": "meshticulum.mesh-radio-acceptance.v5",
        "status": "passed",
        "verification_scope": "three_record_local_consistency_only",
        "verified_at_epoch": int(time.time()),
        "package_version": relay["meshticulum_version"],
        "relay_node_id": relay["node_id"],
        "relay_radio_mode": relay["radio_mode"],
        "manifest_sha256": relay["manifest_sha256"],
        "topology": {
            "left_link_id": left_peer["link_id"],
            "right_link_id": right_peer["link_id"],
            "left_unit": left["unit"],
            "relay_unit": left_peer["unit"],
            "right_unit": right["unit"],
        },
        "dynamic_routes": {
            "tun_mtu": relay["tun_mtu"],
            "left_learned": sorted(learned_prefixes(left)),
            "right_learned": sorted(learned_prefixes(right)),
            "relay_learned": sorted(relay_learned),
            "relay_kernel_installed": sorted(installed),
        },
        "relay_forwarded_packets": relay["router"]["counters"]["forwarded"],
        "path_mtu": minimum_path_mtu,
        "icmp_error_sources": sorted(str(value) for value in error_sources),
        "application_acceptance": {
            "left_to_right": left_application["unit"],
            "right_to_left": right_application["unit"],
            "tests": sorted(
                (
                    f"{row['family']}:{row['operation']}"
                    for row in (*left_application["tests"], *right_application["tests"])
                )
            ),
        },
        "packet_counts": {
            "left_to_relay": left["packets_sent_to_fabric"],
            "relay_to_left": left["packets_received_from_fabric"],
            "right_to_relay": right["packets_sent_to_fabric"],
            "relay_to_right": right["packets_received_from_fabric"],
        },
        "input_record_sha256": {
            "left": hashlib.sha256(json.dumps(
                left, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            "relay": hashlib.sha256(json.dumps(
                relay, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            "right": hashlib.sha256(json.dumps(
                right, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            "left_application": hashlib.sha256(json.dumps(
                left_application, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            "right_application": hashlib.sha256(json.dumps(
                right_application, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("relay", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("--left-application", type=Path, required=True)
    parser.add_argument("--right-application", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    receipt = verify(
        args.left,
        args.relay,
        args.right,
        args.left_application,
        args.right_application,
    )
    if args.source_commit is not None:
        require(re.fullmatch(r"[0-9a-f]{40}", args.source_commit) is not None,
                "invalid_source_commit")
        receipt["claimed_source_commit"] = args.source_commit
    encoded = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    if args.output is None:
        print(encoded.decode(), end="")
        return
    output = args.output.absolute()
    require(not output.exists() and not output.is_symlink(),
            "mesh_acceptance_output_exists")
    descriptor = os.open(
        output,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )
    try:
        os.write(descriptor, encoded)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    print(json.dumps({
        "acceptance_sha256": hashlib.sha256(encoded).hexdigest(),
        "output": str(output),
        "status": "passed",
    }, sort_keys=True))


if __name__ == "__main__":
    main()
