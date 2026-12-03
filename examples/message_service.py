#!/usr/bin/env python3
"""Run one MTP1 request/reply exchange over an approved radio session.

This is the beta.1 host-to-radio example. It opens one exclusively owned
radio, keeps it armed for both directions, and creates fresh admitted flows for
the request and response. It does not provision grants, enrol peers, discover
stations or start a background daemon.
"""

import argparse
from contextlib import ExitStack
import json
import math
from pathlib import Path
import time

from meshticulum import __version__
from meshticulum.bench.attempts import AttemptJournal
from meshticulum.bench.authority import RunAuthority
from meshticulum.bench.hat_worker import HATWorker, journal_binding as hat_binding
from meshticulum.bench.linux_hat import LinuxHAT
from meshticulum.bench.serial_port import ExclusiveSerial
from meshticulum.bench.serial_worker import SerialWorker, journal_binding
from meshticulum.bench.state import SessionStore
from meshticulum.bench.wire import SessionCipher
from meshticulum.transport import MessageSession

import radio_file as base


def _admission(path, pin, modem):
    value = json.loads(base.read_file(path, 8192, pin=pin, private=True))
    for name in ("frequencies_hz", "powers_dbm"):
        if name in value:
            value[name] = tuple(value[name])
    if "waveforms" in value:
        value["waveforms"] = tuple(tuple(row) for row in value["waveforms"])
    return base.modem_classes(modem)[3](**value)


def _wait_for_work(worker):
    wait = getattr(worker, "wait_for_activity", None)
    if wait is not None and wait(0.05) is not None:
        return
    time.sleep(0.01)


def run(args):
    raw = base.read_file(args.grant_directory / "grant.json", 16384,
                         pin=args.grant_sha256, private=True)
    plan = json.loads(raw)
    base.require(plan.get("schema") == "meshticulum.transport-session.v1",
                 "message_service_requires_transport_grant")
    modem = base.plan_modem(plan)
    admission = _admission(args.admission, args.admission_sha256, modem)
    version = base.firmware_identity(args.firmware_source, args.firmware_source_sha256)
    profile_cls, hat_cls, serial_cls, _ = base.modem_classes(modem)
    result = None

    with ExitStack() as stack:
        transport = (LinuxHAT(**base.hat_spi_options(args))
                     if args.interface == "hat" else
                     ExclusiveSerial(args.device, usb_serial=args.usb_serial))
        stack.callback(transport.close)
        owner = stack.enter_context(
            _OwnerContext(base.HeldHardware(
                transport,
                by_id=args.device if args.interface == "usb" else None,
                usb_serial=args.usb_serial,
                event_complete_inventory=args.event_complete_inventory,
            ))
        )
        authority = stack.enter_context(_CloseContext(RunAuthority(
            args.grant_directory,
            expected_unit=args.unit,
            host_boot_id=base.host_boot(),
            clock=base.clock,
            owner_probe=owner.current,
            radio_admission=admission,
        )))
        base.require(authority.plan_bytes == raw and authority.application_live(),
                     "message_service_authority_changed")
        base.require(type(authority.profile) is profile_cls,
                     "message_service_profile_mismatch")

        worker = None
        if args.interface == "usb":
            worker = serial_cls(transport)
            identity = worker.discover(expected_board_id=1, expected_version=version)
            binding = journal_binding(authority.grant.digest, identity, authority.profile)
        else:
            binding = hat_binding(authority.grant.digest, transport.boot_id, authority.profile)
        stack.callback(worker.disarm if worker is not None else transport.close)

        limits = authority.operation_limits
        journal = stack.enter_context(_CloseContext(AttemptJournal(
            args.grant_directory / "attempts.db",
            binding=binding,
            max_attempts=limits.attempts,
            max_airtime_us=limits.estimated_airtime_us,
            create=True,
            request_clock=lambda: base.clock()[0],
        )))
        store = stack.enter_context(_CloseContext(SessionStore(
            args.grant_directory / "wire.db",
            authority.grant,
            authority.local_peer,
            boot_id=base.host_boot(),
            clock=base.clock,
            create=True,
        )))
        stack.callback(store.retire)

        if worker is not None:
            worker.arm(
                journal=journal,
                profile=authority.profile,
                context_digest=authority.grant.digest,
                authorize=authority.application_live,
                authority_deadline=authority.deadlines.application_deadline_monotonic,
            )
        else:
            worker = hat_cls(
                transport,
                journal=journal,
                profile=authority.profile,
                context_digest=authority.grant.digest,
                authorize=authority.application_live,
                authority_deadline=authority.deadlines.application_deadline_monotonic,
                antenna_confirmed=plan["antenna_confirmed"],
            )
            stack.callback(worker.disarm)

        cipher = SessionCipher(authority.grant, authority.local_peer, store)
        session = stack.enter_context(_CloseContext(MessageSession(
            authority, worker, cipher, journal, clock=base.clock,
        )))

        if session.initiator:
            request = base.read_file(args.request, authority.transport["max_message_bytes"])
            session.request(request, content_type=args.content_type)
        else:
            response = base.read_file(args.response, authority.transport["max_message_bytes"])
            session.serve(lambda request: (args.content_type, response))

        base.run_host_pump(
            session.step,
            check=authority.application_live,
            wait=lambda: _wait_for_work(worker),
            clock_us=lambda: base.clock()[1],
            deadline_us=math.floor(
                authority.deadlines.application_deadline_monotonic * 1_000_000
            ),
        )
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
        result.update({
            "schema": "meshticulum.transport-hardware-run.v1",
            "meshticulum_version": __version__,
            "grant_sha256": base.sha(raw),
            "grant_digest": authority.grant.digest.hex(),
            "session_id": authority.grant.session.session_id.hex(),
            "generation": authority.grant.session.session_generation.hex(),
            "unit": plan["unit"],
            "host_boot_id": plan["host_boot_id"],
            "initiator": plan["initiator"],
            "responder": plan["responder"],
            "radio_modem": modem,
            "profile_sha256": base.sha(json.dumps(
                plan["profile"], sort_keys=True, separators=(",", ":")
            ).encode()),
            "firmware_identity": version,
            "interface": args.interface,
            "device_identity_sha256": (
                base.sha(args.usb_serial.encode()) if args.usb_serial is not None else None
            ),
        })
        result["attempt_journal"] = journal.snapshot()
        result["transport"] = session.snapshot()
    result["cleanup_completed"] = True
    return result


class _CloseContext:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, kind, error, trace):
        self.value.close()


class _OwnerContext(_CloseContext):
    def __enter__(self):
        return self.value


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
