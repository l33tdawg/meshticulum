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
    LinuxTun,
    PacketRouter,
    configure_linux_tun,
    load_config,
)

import radio_endpoint
import radio_file as base


MESH_CONTENT_TYPE = "application/vnd.meshticulum.mrt1"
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
    tun = LinuxTun(args.tun_name)
    if args.configure_tun:
        configure_linux_tun(args.tun_name, config)
    delivered = []
    router = PacketRouter(
        config.node_id,
        config.table(),
        deliver=lambda packet: delivered.append(tun.deliver(packet)),
        max_packet_bytes=args.max_packet_bytes,
    )
    fabric = (
        FabricClient(
            runtime.session,
            max_frame_bytes=runtime.authority.transport["max_message_bytes"],
            poll_interval=0.05,
        )
        if runtime.session.initiator
        else FabricServer(
            runtime.session,
            max_frame_bytes=runtime.authority.transport["max_message_bytes"],
        )
    )
    holder = {}
    if runtime.session.initiator:
        channel = fabric.connect(args.fabric_service, content_type=MESH_CONTENT_TYPE)
        while not channel.ready:
            fabric.step()
        carrier = FabricPacketLink(router, channel, link_id=link_id, peer=remote_peer)
    else:
        def on_data(channel, data):
            carrier = holder.get("carrier")
            base.require(carrier is not None, "ip_radio_server_not_ready")
            carrier.receive(data)

        fabric.listen(
            args.fabric_service,
            FabricService(
                on_data=on_data,
                on_fin=lambda channel: channel.finish(),
            ),
        )
        while not (
            fabric._channels
            and any(channel.ready for channel in fabric._channels.values())
        ):
            fabric.step()
        channel = next(
            channel for channel in fabric._channels.values()
            if channel.ready
        )
        carrier = FabricPacketLink(router, channel, link_id=link_id, peer=remote_peer)
        holder["carrier"] = carrier

    deadline = min(
        time.monotonic() + args.duration_seconds,
        runtime.authority.deadlines.application_deadline_monotonic,
    )
    routed = []
    while time.monotonic() < deadline and not channel.closed:
        base.require(runtime.authority.application_live(), "ip_radio_authority_expired")
        carrier.drain()
        result = _read_tun(tun, router)
        if result is not None:
            routed.append({
                "disposition": result.disposition.value,
                "route": result.route,
                "link_id": result.link_id,
            })
        fabric.step()
    close_requested = not channel.closed and channel.ready
    if close_requested:
        channel.finish()
    close_deadline = time.monotonic() + args.close_grace_seconds
    while (
        (not channel.closed or fabric.session.state != "complete")
        and time.monotonic() < close_deadline
    ):
        base.require(
            runtime.authority.application_live(),
            "ip_radio_authority_expired_during_close",
        )
        fabric.step()
        carrier.drain()
        time.sleep(0.01)
    channel_closed = channel.closed
    transport_complete = fabric.session.state == "complete"
    carrier.assert_closed()
    return radio_endpoint.common_result(
        runtime,
        args,
        "initiator" if runtime.session.initiator else "responder",
        schema="meshticulum.ip-radio-service-run.v1",
        fabric_service=args.fabric_service,
        tun_name=tun.name,
        link_id=link_id,
        routed_packets=routed,
        packets_written_to_tun=len(delivered),
        bytes_written_to_tun=sum(delivered),
        packets_sent_to_fabric=carrier.sent_packets,
        packets_received_from_fabric=carrier.received_packets,
        close_requested=close_requested,
        channel_closed=channel_closed,
        transport_complete=transport_complete,
        close_outcome=(
            "complete"
            if channel_closed and transport_complete
            else "bounded_timeout"
        ),
        router=router.snapshot(),
        channel=channel.snapshot(),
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
    value.add_argument("--fabric-service", default="mrt1")
    value.add_argument("--duration-seconds", type=int, default=30)
    value.add_argument("--close-grace-seconds", type=int, default=10)
    value.add_argument("--max-packet-bytes", type=int, default=1558)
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
    base.require(
        args.interface != "usb" or (args.device is not None and args.usb_serial),
        "ip_radio_usb_identity_required",
    )
    return args


def main():
    print(json.dumps(run(parser()), sort_keys=True))


if __name__ == "__main__":
    main()
