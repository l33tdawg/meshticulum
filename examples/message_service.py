#!/usr/bin/env python3
"""Run one MTP1 request/reply exchange over an approved radio session.

This is the beta.1 host-to-radio example. It opens one exclusively owned
radio, keeps it armed for both directions, and creates fresh admitted flows for
the request and response. It does not provision grants, enrol peers, discover
stations or start a background daemon.
"""

import argparse
import json
from pathlib import Path

import radio_endpoint
import radio_file as base


def run(args):
    result = None
    with radio_endpoint.open_session(args) as runtime:
        session = runtime.session
        authority = runtime.authority
        if session.initiator:
            request = base.read_file(args.request, authority.transport["max_message_bytes"])
            session.request(request, content_type=args.content_type)
        else:
            response = base.read_file(args.response, authority.transport["max_message_bytes"])
            session.serve(lambda request: (args.content_type, response))

        radio_endpoint.pump_session(runtime)
        base.require(session.complete, "message_service_incomplete")

        if session.initiator:
            message = session.result.message
            base.publish(args.response_output, message.body)
            result = {
                "role": "initiator",
                "request_message_id": session.pending_request.message_id.hex(),
                "response_message_id": message.message_id.hex(),
                "correlation_id": message.correlation_id.hex(),
                "request_content_type": session.pending_request.content_type,
                "request_flow_id": session.result.request_flow_id,
                "response_flow_id": session.result.response_flow_id,
                "request_sha256": base.sha(session.pending_request.body),
                "request_bytes": len(session.pending_request.body),
                "response_bytes": len(message.body),
                "response_content_type": message.content_type,
                "response_sha256": base.sha(message.body),
                "response_output": str(args.response_output),
            }
        else:
            request = session.pending_request
            base.publish(args.request_output, request.body)
            result = {
                "role": "responder",
                "request_message_id": request.message_id.hex(),
                "response_message_id": session.pending_response.message_id.hex(),
                "correlation_id": session.pending_response.correlation_id.hex(),
                "request_flow_id": session.result.request_flow_id,
                "response_flow_id": session.result.response_flow_id,
                "request_bytes": len(request.body),
                "request_content_type": request.content_type,
                "request_sha256": base.sha(request.body),
                "response_bytes": len(session.pending_response.body),
                "response_content_type": session.pending_response.content_type,
                "response_sha256": base.sha(session.pending_response.body),
                "request_output": str(args.request_output),
            }
        result = radio_endpoint.common_result(
            runtime,
            args,
            result.pop("role"),
            **result,
        )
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
    value.add_argument("--request", type=Path, help="initiator request body")
    value.add_argument("--response", type=Path, help="responder response body")
    value.add_argument("--response-output", type=Path, help="initiator response destination")
    value.add_argument("--request-output", type=Path, help="responder request destination")
    args = value.parse_args()
    if args.interface == "usb":
        base.require(args.device is not None and args.usb_serial,
                     "message_service_usb_identity_required")
    base.require(
        (args.request is not None and args.response_output is not None
         and args.response is None and args.request_output is None)
        or (args.response is not None and args.request_output is not None
            and args.request is None and args.response_output is None),
        "message_service_role_arguments_required",
    )
    return args


def main():
    print(json.dumps(run(parser()), sort_keys=True))


if __name__ == "__main__":
    main()
