#!/usr/bin/env python3
"""Carry Linux TUN IPv4/IPv6 packets over one admitted radio fabric channel."""

import argparse
import json
from pathlib import Path
import select
import time

from meshticulum.fabric import FabricClient, FabricServer, FabricService
from meshticulum.routing import (
    FabricPacketLink,
    LinuxLearnedRouteManager,
    LinuxTun,
    PacketRouter,
    RouteAdvertisementLink,
    RouteAdvertiser,
    RouteLearner,
    configure_linux_tun,
    load_config,
)

import radio_endpoint
import radio_file as base


MESH_CONTENT_TYPE = "application/vnd.meshticulum.mrt1"
ROUTE_CONTENT_TYPE = "application/vnd.meshticulum.mrta"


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


def _clock_ms():
    return int(time.monotonic() * 1000)


def _run_session(args, runtime, config):
    base.require(
        config.node_id.hex() == runtime.authority.local_peer.agent_id,
        "routing_config_node_id_mismatch",
    )
    remote_peer_text = (
        runtime.authority.grant.session.responder.agent_id
        if runtime.session.initiator
        else runtime.authority.grant.session.initiator.agent_id
    )
    remote_peer = bytes.fromhex(remote_peer_text)
    if args.link_id is not None:
        link_id = args.link_id
    else:
        direct_links = sorted({
            route.link_id
            for route in config.routes
            if route.next_hop == remote_peer
        })
        base.require(
            len(direct_links) == 1,
            "routing_config_requires_one_direct_link_to_fabric_peer",
        )
        link_id = direct_links[0]
    tun = LinuxTun(args.tun_name, max_packet_bytes=args.mtu)
    if args.configure_tun:
        configure_linux_tun(args.tun_name, config, mtu=args.mtu)
    delivered = []
    router = PacketRouter(
        config.node_id,
        config.table(),
        deliver=lambda packet: delivered.append(tun.deliver(packet)),
        max_packet_bytes=args.mtu + 58,
    )
    learner = RouteLearner(router.routes, clock_ms=_clock_ms)
    advertiser = (
        RouteAdvertiser(config.node_id, router.routes, learner)
        if args.dynamic_routes
        else None
    )
    learned_routes = (
        LinuxLearnedRouteManager(args.tun_name, interface_mtu=args.mtu)
        if args.install_learned_routes
        else None
    )
    fabric = (
        FabricClient(
            runtime.session,
            max_frame_bytes=runtime.authority.transport["max_message_bytes"],
            poll_interval=args.poll_interval_seconds,
        )
        if runtime.session.initiator
        else FabricServer(
            runtime.session,
            max_frame_bytes=runtime.authority.transport["max_message_bytes"],
        )
    )
    holder = {}
    route_channel = None
    route_link = None
    if runtime.session.initiator:
        channel = fabric.connect(args.fabric_service, content_type=MESH_CONTENT_TYPE)
        if advertiser is not None:
            route_channel = fabric.connect(
                args.route_service,
                content_type=ROUTE_CONTENT_TYPE,
            )
        while not channel.ready or (
            route_channel is not None and not route_channel.ready
        ):
            fabric.step()
        carrier = FabricPacketLink(
            router,
            channel,
            link_id=link_id,
            peer=remote_peer,
            mtu=args.mtu,
        )
        if route_channel is not None:
            route_link = RouteAdvertisementLink(
                route_channel,
                learner,
                link_id=link_id,
                peer=remote_peer,
                mtu=args.mtu,
            )
    else:
        def on_data(channel, data):
            if channel.content_type == MESH_CONTENT_TYPE:
                carrier = holder.get("carrier")
                base.require(carrier is not None, "ip_radio_server_not_ready")
                carrier.receive(data)
            elif channel.content_type == ROUTE_CONTENT_TYPE:
                advertisements = holder.get("route_link")
                base.require(
                    advertisements is not None,
                    "route_advertisement_server_not_ready",
                )
                advertisements.receive(data)
            else:
                channel.reset("unsupported_ip_radio_content_type")

        fabric.listen(
            args.fabric_service,
            FabricService(
                on_data=on_data,
                on_fin=lambda channel: channel.finish(),
            ),
        )
        if advertiser is not None:
            fabric.listen(
                args.route_service,
                FabricService(
                    on_data=on_data,
                    on_fin=lambda channel: channel.finish(),
                ),
            )

        def channels_ready():
            values = [
                channel
                for channel in fabric._channels.values()
                if channel.ready
            ]
            data_channel = next(
                (
                    channel for channel in values
                    if channel.content_type == MESH_CONTENT_TYPE
                ),
                None,
            )
            control_channel = next(
                (
                    channel for channel in values
                    if channel.content_type == ROUTE_CONTENT_TYPE
                ),
                None,
            )
            return (
                data_channel,
                None if advertiser is None else control_channel,
            )

        while True:
            channel, route_channel = channels_ready()
            if channel is not None and (
                advertiser is None or route_channel is not None
            ):
                break
            fabric.step()
        carrier = FabricPacketLink(
            router,
            channel,
            link_id=link_id,
            peer=remote_peer,
            mtu=args.mtu,
        )
        holder["carrier"] = carrier
        if route_channel is not None:
            route_link = RouteAdvertisementLink(
                route_channel,
                learner,
                link_id=link_id,
                peer=remote_peer,
                mtu=args.mtu,
            )
            holder["route_link"] = route_link

    deadline = min(
        time.monotonic() + args.duration_seconds,
        runtime.authority.deadlines.application_deadline_monotonic,
    )
    next_advertisement = time.monotonic()
    advertisements_sent = 0
    learned_route_changes = []
    routed = []
    while time.monotonic() < deadline and not channel.closed:
        base.require(runtime.authority.application_live(), "ip_radio_authority_expired")
        carrier.drain()
        if route_link is not None:
            route_link.drain()
            learner.expire()
            if learned_routes is not None:
                change = learned_routes.sync([
                    {"prefix": row["prefix"], "mtu": row["mtu"]}
                    for row in learner.snapshot()
                ])
                if change["added"] or change["removed"]:
                    learned_route_changes.append(change)
            now = time.monotonic()
            if now >= next_advertisement:
                route_link.send(advertiser.advertisement(
                    link_id=link_id,
                    peer=remote_peer,
                    hold_ms=args.route_hold_seconds * 1000,
                ))
                advertisements_sent += 1
                next_advertisement = now + args.route_advertisement_seconds
        result = _read_tun(tun, router)
        if result is not None:
            routed.append({
                "disposition": result.disposition.value,
                "route": result.route,
                "link_id": result.link_id,
                "mtu": result.mtu,
            })
        fabric.step()
    if route_link is not None:
        route_link.drain()
    close_requested = (
        (not channel.closed and channel.ready)
        or (
            route_channel is not None
            and not route_channel.closed
            and route_channel.ready
        )
    )
    if close_requested:
        if channel.ready and not channel.closed:
            channel.finish()
        if (
            route_channel is not None
            and route_channel.ready
            and not route_channel.closed
        ):
            route_channel.finish()
    close_deadline = time.monotonic() + args.close_grace_seconds
    while (
        (
            not channel.closed
            or (route_channel is not None and not route_channel.closed)
            or fabric.session.state != "complete"
        )
        and time.monotonic() < close_deadline
    ):
        base.require(
            runtime.authority.application_live(),
            "ip_radio_authority_expired_during_close",
        )
        fabric.step()
        carrier.drain()
        if route_link is not None:
            route_link.drain()
        time.sleep(0.01)
    channel_closed = channel.closed
    route_channel_closed = (
        None if route_channel is None else route_channel.closed
    )
    transport_complete = fabric.session.state == "complete"
    carrier.assert_closed()
    router_record = router.snapshot()
    route_record = None
    if route_link is not None:
        route_link.assert_closed()
        route_record = {
            "content_type": ROUTE_CONTENT_TYPE,
            "service": args.route_service,
            "sent": advertisements_sent,
            "advertiser": advertiser.snapshot(),
            "link": route_link.snapshot(),
            "learned": learner.snapshot(),
            "kernel": (
                None if learned_routes is None else learned_routes.snapshot()
            ),
            "kernel_changes": learned_route_changes,
        }
        learner.withdraw(link_id=link_id, next_hop=remote_peer)
    return radio_endpoint.common_result(
        runtime,
        args,
        "initiator" if runtime.session.initiator else "responder",
        schema="meshticulum.ip-radio-service-run.v1",
        fabric_service=args.fabric_service,
        tun_name=tun.name,
        tun_mtu=args.mtu,
        link_id=link_id,
        routed_packets=routed,
        packets_written_to_tun=len(delivered),
        bytes_written_to_tun=sum(delivered),
        packets_sent_to_fabric=carrier.sent_packets,
        packets_received_from_fabric=carrier.received_packets,
        close_requested=close_requested,
        channel_closed=channel_closed,
        route_channel_closed=route_channel_closed,
        transport_complete=transport_complete,
        close_outcome=(
            "complete"
            if (
                channel_closed
                and (route_channel is None or route_channel_closed)
                and transport_complete
            )
            else "bounded_timeout"
        ),
        router=router_record,
        channel=channel.snapshot(),
        route_advertisements=route_record,
        fabric=fabric.snapshot(),
    )


def run(args):
    config = load_config(args.config)
    with radio_endpoint.open_session(args) as runtime:
        result = _run_session(args, runtime, config)
    result["cleanup_completed"] = True
    return result


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--config", type=Path, required=True)
    value.add_argument("--tun-name", default="mtc0")
    value.add_argument("--configure-tun", action="store_true")
    value.add_argument("--mtu", type=int, default=1500)
    value.add_argument("--link-id")
    value.add_argument("--fabric-service", default="mrt1")
    value.add_argument("--dynamic-routes", action="store_true")
    value.add_argument("--install-learned-routes", action="store_true")
    value.add_argument("--route-service", default="mrta")
    value.add_argument("--route-advertisement-seconds", type=int, default=3)
    value.add_argument("--route-hold-seconds", type=int, default=12)
    value.add_argument("--poll-interval-seconds", type=float, default=1.0)
    value.add_argument("--duration-seconds", type=int, default=30)
    value.add_argument("--close-grace-seconds", type=int, default=10)
    value.add_argument("--grant-directory", type=Path, required=True)
    value.add_argument("--grant-sha256", required=True)
    value.add_argument("--admission", type=Path, required=True)
    value.add_argument("--admission-sha256", required=True)
    value.add_argument("--firmware-source", type=Path, required=True)
    value.add_argument("--firmware-source-sha256", required=True)
    value.add_argument("--unit", required=True)
    value.add_argument("--interface", choices=("hat", "usb"), required=True)
    value.add_argument("--device", type=Path)
    value.add_argument("--usb-serial")
    value.add_argument("--hat-spi-hz", type=int, choices=(1000000, 4000000))
    value.add_argument("--event-complete-inventory", action="store_true")
    args = value.parse_args()
    base.require(3 <= args.duration_seconds <= 300, "invalid_ip_radio_duration")
    base.require(1 <= args.close_grace_seconds <= 30, "invalid_ip_radio_close_grace")
    base.require(1280 <= args.mtu <= 1500, "invalid_ip_radio_mtu")
    base.require(
        args.link_id is None
        or (
            1 <= len(args.link_id) <= 64
            and args.link_id.isascii()
        ),
        "invalid_ip_radio_link_id",
    )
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
        "invalid_ip_radio_poll_interval",
    )
    base.require(
        not args.install_learned_routes or args.dynamic_routes,
        "learned_route_installation_requires_dynamic_routes",
    )
    base.require(
        args.interface != "usb" or (args.device is not None and args.usb_serial),
        "ip_radio_usb_identity_required",
    )
    return args


def main():
    print(json.dumps(run(parser()), sort_keys=True))


if __name__ == "__main__":
    main()
