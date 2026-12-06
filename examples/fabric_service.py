#!/usr/bin/env python3
"""Run one MFP1 connection over a provisioned radio session."""

import argparse
import json
from pathlib import Path

from meshticulum.fabric import (
    FabricClient,
    FabricServer,
    FabricService,
)

import radio_endpoint
import radio_file as base


def _drive(runtime, step, complete):
    radio_endpoint.pump_until(runtime, step, complete)


def _client(args, runtime):
    request = base.read_file(
        args.request,
        runtime.authority.transport["max_message_bytes"],
    )
    fabric = FabricClient(
        runtime.session,
        max_frame_bytes=runtime.authority.transport["max_message_bytes"],
    )
    channel = fabric.connect(args.fabric_service, content_type=args.content_type)
    _drive(runtime, fabric.step, lambda: channel.ready)
    channel.send(request)
    channel.finish()
    _drive(runtime, fabric.step, lambda: channel.closed)
    response = channel.recv()
    base.require(bool(response), "fabric_empty_response")
    base.publish(args.response_output, response)
    return radio_endpoint.common_result(
        runtime,
        args,
        "initiator",
        schema="meshticulum.fabric-hardware-run.v1",
        fabric_service=args.fabric_service,
        channel_id=channel.channel_id,
        request_content_type=args.content_type,
        response_content_type=args.content_type,
        request_bytes=len(request),
        request_sha256=base.sha(request),
        response_bytes=len(response),
        response_sha256=base.sha(response),
        response_output=str(args.response_output),
        channel=channel.snapshot(),
        fabric=fabric.snapshot(),
    )


def _server(args, runtime):
    received = bytearray()
    fabric = FabricServer(
        runtime.session,
        max_frame_bytes=runtime.authority.transport["max_message_bytes"],
    )

    def on_data(channel, data):
        received.extend(data)
        channel.send(data)

    fabric.listen(
        args.fabric_service,
        FabricService(
            on_data=on_data,
            on_fin=lambda channel: channel.finish(),
        ),
    )
    _drive(
        runtime,
        fabric.step,
        lambda: bool(fabric._channels)
        and any(channel.closed for channel in fabric._channels.values()),
    )
    channel = next(iter(fabric._channels.values()))
    base.require(bool(received), "fabric_empty_request")
    base.publish(args.request_output, bytes(received))
    return radio_endpoint.common_result(
        runtime,
        args,
        "responder",
        schema="meshticulum.fabric-hardware-run.v1",
        fabric_service=args.fabric_service,
        channel_id=channel.channel_id,
        request_content_type=args.content_type,
        response_content_type=args.content_type,
        request_bytes=len(received),
        request_sha256=base.sha(bytes(received)),
        response_bytes=len(received),
        response_sha256=base.sha(bytes(received)),
        request_output=str(args.request_output),
        channel=channel.snapshot(),
        fabric=fabric.snapshot(),
    )


def run(args):
    result = None
    with radio_endpoint.open_session(args) as runtime:
        if runtime.session.initiator:
            result = _client(args, runtime)
        else:
            result = _server(args, runtime)
    result["cleanup_completed"] = True
    return result


def parser():
    value = argparse.ArgumentParser(description=__doc__)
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
    value.add_argument("--content-type", default="application/octet-stream")
    value.add_argument("--fabric-service", required=True)
    value.add_argument("--request", type=Path, help="initiator request body")
    value.add_argument("--response-output", type=Path, help="initiator response destination")
    value.add_argument("--request-output", type=Path, help="responder request destination")
    args = value.parse_args()
    if args.interface == "usb":
        base.require(
            args.device is not None and args.usb_serial,
            "fabric_service_usb_identity_required",
        )
    client = args.request is not None or args.response_output is not None
    server = args.request_output is not None
    base.require(
        (client and not server and args.request is not None and args.response_output is not None)
        or (server and not client and args.request_output is not None),
        "fabric_service_role_arguments_required",
    )
    return args


def main():
    print(json.dumps(run(parser()), sort_keys=True))


if __name__ == "__main__":
    main()
