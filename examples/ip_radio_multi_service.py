#!/usr/bin/env python3
"""Route IP packets across multiple admitted radio links on one mesh node."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
from pathlib import Path
import select
from types import SimpleNamespace
import time

from meshticulum import __version__
from meshticulum.fabric import FabricClient, FabricServer, FabricService
from meshticulum.routing import (
    FabricPacketLink,
    LinuxLearnedRouteManager,
    LinuxTun,
    MeshRouteRuntime,
    PacketRouter,
    RouteAdvertisementLink,
    configure_linux_tun,
    load_config,
    load_peer_manifest,
)

import radio_endpoint
import radio_file as base


MESH_CONTENT_TYPE = "application/vnd.meshticulum.mrt1"
ROUTE_CONTENT_TYPE = "application/vnd.meshticulum.mrta"


def _clock_ms():
    return int(time.monotonic() * 1000)


def _peer_args(peer):
    return SimpleNamespace(
        grant_directory=peer.grant_directory,
        grant_sha256=peer.grant_sha256,
        admission=peer.admission,
        admission_sha256=peer.admission_sha256,
        firmware_source=peer.firmware_source,
        firmware_source_sha256=peer.firmware_source_sha256,
        unit=peer.unit,
        interface=peer.interface,
        device=peer.device,
        usb_serial=peer.usb_serial,
        hat_spi_hz=peer.hat_spi_hz,
        event_complete_inventory=peer.event_complete_inventory,
    )


def _shared_radio(endpoint_args):
    return (
        len(endpoint_args) > 1
        and all(args.interface == "usb" for args in endpoint_args)
        and len({args.device for args in endpoint_args}) == 1
        and len({args.usb_serial for args in endpoint_args}) == 1
    )


@dataclass(slots=True)
class PeerState:
    spec: object
    args: object
    runtime: object
    remote_peer: bytes
    fabric: object
    mesh: object = None
    data_channel: object = None
    route_channel: object = None
    packet_link: FabricPacketLink | None = None
    advertisement_link: RouteAdvertisementLink | None = None
    pending_data: bytearray = field(default_factory=bytearray)
    pending_routes: bytearray = field(default_factory=bytearray)
    disconnected: bool = False

    @property
    def ready(self):
        return (
            self.mesh is not None
            and self.packet_link is not None
            and (
                not self.mesh.dynamic_routes
                or (
                    self.route_channel is not None
                    and self.advertisement_link is not None
                )
            )
        )


def _read_tun(tun, router):
    readable, _, _ = select.select([tun.fd], [], [], 0)
    if not readable:
        return None
    try:
        packet = tun.read_packet()
    except BlockingIOError:
        return None
    base.require(len(packet) <= tun.max_packet_bytes, "tun_packet_too_large")
    return router.send(packet)


def _remote_peer(runtime):
    value = (
        runtime.authority.grant.session.responder.agent_id
        if runtime.session.initiator
        else runtime.authority.grant.session.initiator.agent_id
    )
    return bytes.fromhex(value)


def _record_channel(state, channel):
    if channel.content_type == MESH_CONTENT_TYPE:
        base.require(state.data_channel is None, "duplicate_mesh_data_channel")
        state.data_channel = channel
    elif channel.content_type == ROUTE_CONTENT_TYPE:
        base.require(state.route_channel is None, "duplicate_mesh_route_channel")
        state.route_channel = channel
    else:
        channel.reset("unsupported_mesh_content_type")


def _receive(state, content_type, data):
    if content_type == MESH_CONTENT_TYPE:
        if state.packet_link is None:
            state.pending_data.extend(data)
        else:
            state.packet_link.receive(data)
    elif content_type == ROUTE_CONTENT_TYPE:
        if state.advertisement_link is None:
            state.pending_routes.extend(data)
        else:
            state.advertisement_link.receive(data)
    else:
        base.require(False, "unsupported_mesh_content_type")


def _build_links(state, mesh):
    if state.packet_link is not None:
        return
    if mesh.dynamic_routes and state.route_channel is None:
        return
    if not (
        state.data_channel is not None
        and state.data_channel.ready
        and (
            state.route_channel is None
            or state.route_channel.ready
        )
    ):
        return
    base.require(state.data_channel.ready, "mesh_data_channel_not_open")
    state.packet_link = FabricPacketLink(
        mesh.router,
        state.data_channel,
        link_id=state.spec.link_id,
        peer=state.remote_peer,
        mtu=getattr(state.spec, "mtu", 1500),
    )
    if state.route_channel is not None:
        state.advertisement_link = RouteAdvertisementLink(
            state.route_channel,
            mesh.learner,
            link_id=state.spec.link_id,
            peer=state.remote_peer,
            mtu=getattr(state.spec, "mtu", 1500),
        )
    mesh.add_peer(state.packet_link, state.advertisement_link)
    if state.pending_data:
        state.packet_link.receive(bytes(state.pending_data))
        state.pending_data.clear()
    if state.pending_routes:
        base.require(state.advertisement_link is not None,
                     "mesh_route_data_without_control_channel")
        state.advertisement_link.receive(bytes(state.pending_routes))
        state.pending_routes.clear()


def _fabric_for(state, args, on_open, on_data, on_fin):
    if state.runtime.session.initiator:
        fabric = FabricClient(
            state.runtime.session,
            max_frame_bytes=state.runtime.authority.transport["max_message_bytes"],
            poll_interval=args.poll_interval_seconds,
        )
        state.data_channel = fabric.connect(
            args.fabric_service,
            content_type=MESH_CONTENT_TYPE,
        )
        if args.dynamic_routes:
            state.route_channel = fabric.connect(
                args.route_service,
                content_type=ROUTE_CONTENT_TYPE,
            )
        return fabric
    fabric = FabricServer(
        state.runtime.session,
        max_frame_bytes=state.runtime.authority.transport["max_message_bytes"],
    )
    fabric.listen(
        args.fabric_service,
        FabricService(
            on_open=on_open,
            on_data=on_data,
            on_fin=on_fin,
        ),
    )
    if args.dynamic_routes:
        fabric.listen(
            args.route_service,
            FabricService(
                on_open=on_open,
                on_data=on_data,
                on_fin=on_fin,
            ),
        )
    return fabric


def _require_authorities(states, closing=False):
    reason = (
        "mesh_authority_expired_during_close"
        if closing
        else "mesh_authority_expired"
    )
    base.require(
        all(state.runtime.authority.application_live() for state in states),
        reason,
    )


def _step_all(states):
    completed = 0
    for state in states:
        if state.fabric.step():
            completed += 1
        _build_links(state, state.mesh)
    return completed


def _connect_peers(args, states, mesh):
    deadline = time.monotonic() + args.peer_startup_seconds
    while True:
        _require_authorities(states)
        for state in states:
            state.fabric.step()
            _build_links(state, mesh)
        if all(state.ready for state in states):
            return
        base.require(time.monotonic() < deadline, "mesh_peer_startup_timeout")
        time.sleep(0.01)


def _close_peers(args, states, mesh, deadline):
    mesh.withdraw()
    for state in states:
        for channel in (state.data_channel, state.route_channel):
            if channel is not None and channel.ready and not channel.closed:
                channel.finish()
    while time.monotonic() < deadline:
        _require_authorities(states, closing=True)
        mesh.tick(advertisements=False)
        completed = 0
        for state in states:
            completed += int(state.fabric.step())
        if all(
            (
                state.data_channel is None
                or state.data_channel.closed
            )
            and (
                state.route_channel is None
                or state.route_channel.closed
            )
            and state.fabric.session.state == "complete"
            for state in states
        ):
            return True
        if not completed:
            time.sleep(0.01)
    return False


def _snapshot(state, mesh):
    link = next(
        (
            row for row in mesh.snapshot()["peers"]
            if row["link_id"] == state.spec.link_id
        ),
        None,
    )
    return {
        "link_id": state.spec.link_id,
        "remote_peer": state.remote_peer.hex(),
        "role": "initiator" if state.runtime.session.initiator else "responder",
        "unit": state.runtime.plan["unit"],
        "host_boot_id": state.runtime.plan["host_boot_id"],
        "firmware_identity": state.runtime.version,
        "interface": state.spec.interface,
        "link_mtu": getattr(state.spec, "mtu", 1500),
        "device_identity_sha256": (
            None
            if state.spec.usb_serial is None
            else base.sha(state.spec.usb_serial.encode())
        ),
        "grant_digest": state.runtime.authority.grant.digest.hex(),
        "session_id": state.runtime.authority.grant.session.session_id.hex(),
        "generation": state.runtime.authority.grant.session.session_generation.hex(),
        "packets_sent_to_fabric": (
            0 if state.packet_link is None else state.packet_link.sent_packets
        ),
        "packets_received_from_fabric": (
            0 if state.packet_link is None else state.packet_link.received_packets
        ),
        "disconnected": state.disconnected,
        "data_channel": (
            None if state.data_channel is None else state.data_channel.snapshot()
        ),
        "route_channel": (
            None if state.route_channel is None else state.route_channel.snapshot()
        ),
        "link": link,
        "attempt_journal": state.runtime.journal.snapshot(),
        "transport": state.runtime.session.snapshot(),
        "fabric": state.fabric.snapshot(),
    }


def _run(args, config, manifest, states):
    base.require(
        all(
            config.node_id.hex() == state.runtime.authority.local_peer.agent_id
            for state in states
        ),
        "routing_config_node_id_mismatch",
    )
    base.require(
        len({state.remote_peer for state in states}) == len(states),
        "duplicate_mesh_remote_peer",
    )
    by_link = {state.spec.link_id: state for state in states}
    for route in config.routes:
        base.require(route.link_id in by_link, "routing_config_unknown_mesh_link")
        base.require(
            by_link[route.link_id].remote_peer == route.next_hop,
            "routing_config_next_hop_mismatch",
        )

    tun = LinuxTun(args.tun_name, max_packet_bytes=args.mtu)
    try:
        if args.configure_tun:
            configure_linux_tun(args.tun_name, config, mtu=args.mtu)
        delivered = []
        router = PacketRouter(
            config.node_id,
            config.table(),
            deliver=lambda packet: delivered.append(tun.deliver(packet)),
            max_packet_bytes=args.mtu + 58,
        )
        learned_routes = (
            LinuxLearnedRouteManager(args.tun_name, interface_mtu=args.mtu)
            if args.install_learned_routes
            else None
        )
        route_changes = []

        def routes_changed(learned):
            if learned_routes is None:
                return None
            change = learned_routes.sync([
                {"prefix": row["prefix"], "mtu": row["mtu"]}
                for row in learned
            ])
            if change["added"] or change["removed"]:
                route_changes.append(change)
            return change

        mesh = MeshRouteRuntime(
            router,
            dynamic_routes=args.dynamic_routes,
            advertisement_seconds=args.route_advertisement_seconds,
            hold_seconds=args.route_hold_seconds,
            clock_ms=_clock_ms,
            on_routes_changed=routes_changed,
        )
        for state in states:
            state.mesh = mesh
            if state.runtime.session.initiator:
                state.fabric = _fabric_for(
                    state,
                    args,
                    None,
                    None,
                    None,
                )
            else:
                def on_open(channel, current=state):
                    _record_channel(current, channel)

                def on_data(channel, data, current=state):
                    _receive(current, channel.content_type, data)

                def on_fin(channel):
                    channel.finish()

                state.fabric = _fabric_for(
                    state,
                    args,
                    on_open,
                    on_data,
                    on_fin,
                )

        _connect_peers(args, states, mesh)
        deadline = min(
            time.monotonic() + args.duration_seconds,
            *(
                state.runtime.authority.deadlines.application_deadline_monotonic
                for state in states
            ),
        )
        routed = []
        while time.monotonic() < deadline:
            _require_authorities(states)
            mesh.tick()
            result = _read_tun(tun, router)
            if result is not None:
                routed.append({
                    "disposition": result.disposition.value,
                    "route": result.route,
                    "link_id": result.link_id,
                    "mtu": result.mtu,
                })
            _step_all(states)
            for state in states:
                if (
                    not state.disconnected
                    and state.data_channel is not None
                    and state.data_channel.closed
                ):
                    mesh.remove_peer(state.spec.link_id)
                    state.disconnected = True
            time.sleep(0.001)

        close_complete = _close_peers(
            args,
            states,
            mesh,
            time.monotonic() + args.close_grace_seconds,
        )
        for state in states:
            if state.advertisement_link is not None:
                state.advertisement_link.drain()
            if state.packet_link is not None:
                state.packet_link.drain()
        mesh.assert_closed()
        router_record = router.snapshot()
        mesh_record = mesh.snapshot()
        result = {
            "schema": "meshticulum.mesh-radio-service-run.v1",
            "meshticulum_version": __version__,
            "node_id": config.node_id.hex(),
            "manifest_sha256": manifest.sha256,
            "radio_mode": manifest.radio_mode,
            "tun_name": tun.name,
            "tun_mtu": args.mtu,
            "fabric_service": args.fabric_service,
            "route_service": args.route_service,
            "dynamic_routes": args.dynamic_routes,
            "routed_packets": routed,
            "packets_written_to_tun": len(delivered),
            "bytes_written_to_tun": sum(delivered),
            "router": router_record,
            "mesh": mesh_record,
            "kernel_routes": (
                None if learned_routes is None else learned_routes.snapshot()
            ),
            "kernel_route_changes": route_changes,
            "close_complete": close_complete,
            "peers": [_snapshot(state, mesh) for state in states],
        }
    finally:
        tun.close()
    result["cleanup_completed"] = True
    return result


def run(args):
    config = load_config(args.config)
    manifest = load_peer_manifest(
        args.peers_manifest,
        expected_sha256=args.peers_manifest_sha256,
    )
    with ExitStack() as stack:
        states = []
        endpoint_args = [_peer_args(peer) for peer in manifest.peers]
        if _shared_radio(endpoint_args):
            runtimes = stack.enter_context(
                radio_endpoint.open_shared_sessions(endpoint_args)
            )
        else:
            runtimes = [
                stack.enter_context(radio_endpoint.open_session(args))
                for args in endpoint_args
            ]
        for peer, args, runtime in zip(manifest.peers, endpoint_args, runtimes):
            states.append(PeerState(
                peer,
                args,
                runtime,
                _remote_peer(runtime),
                None,
            ))
        return _run(args, config, manifest, states)


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--config", type=Path, required=True)
    value.add_argument("--peers-manifest", type=Path, required=True)
    value.add_argument("--peers-manifest-sha256", required=True)
    value.add_argument("--tun-name", default="mtc0")
    value.add_argument("--configure-tun", action="store_true")
    value.add_argument("--mtu", type=int, default=1500)
    value.add_argument("--fabric-service", default="mrt1")
    value.add_argument("--dynamic-routes", action="store_true")
    value.add_argument("--install-learned-routes", action="store_true")
    value.add_argument("--route-service", default="mrta")
    value.add_argument("--route-advertisement-seconds", type=int, default=3)
    value.add_argument("--route-hold-seconds", type=int, default=12)
    value.add_argument("--poll-interval-seconds", type=float, default=1.0)
    value.add_argument("--peer-startup-seconds", type=int, default=20)
    value.add_argument("--duration-seconds", type=int, default=30)
    value.add_argument("--close-grace-seconds", type=int, default=20)
    args = value.parse_args()
    base.require(3 <= args.duration_seconds <= 300, "invalid_mesh_duration")
    base.require(5 <= args.peer_startup_seconds <= 120, "invalid_mesh_peer_startup")
    base.require(5 <= args.close_grace_seconds <= 30, "invalid_mesh_close_grace")
    base.require(1280 <= args.mtu <= 1500, "invalid_mesh_mtu")
    base.require(
        1 <= args.route_advertisement_seconds <= 60,
        "invalid_route_advertisement_interval",
    )
    base.require(
        args.route_hold_seconds >= 3 * args.route_advertisement_seconds
        and args.route_hold_seconds <= 3600,
        "invalid_route_advertisement_hold",
    )
    base.require(
        0.1 <= args.poll_interval_seconds <= 10,
        "invalid_mesh_poll_interval",
    )
    base.require(
        not args.install_learned_routes or args.dynamic_routes,
        "learned_route_installation_requires_dynamic_routes",
    )
    return args


def main():
    print(json.dumps(run(parser()), sort_keys=True))


if __name__ == "__main__":
    main()
