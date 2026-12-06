"""Shared ownership-safe radio session setup for beta.1 examples."""

from contextlib import ExitStack, contextmanager
import json
import math
import time
from types import SimpleNamespace

from meshticulum import __version__
from meshticulum.bench.attempts import AttemptJournal
from meshticulum.bench.authority import RunAuthority
from meshticulum.bench.hat_worker import journal_binding as hat_binding
from meshticulum.bench.linux_hat import LinuxHAT
from meshticulum.bench.serial_port import ExclusiveSerial
from meshticulum.bench.serial_worker import journal_binding
from meshticulum.bench.state import SessionStore
from meshticulum.bench.wire import SessionCipher
from meshticulum.transport import MessageSession

import radio_file as base


def admission(path, pin, modem):
    value = json.loads(base.read_file(path, 8192, pin=pin, private=True))
    for name in ("frequencies_hz", "powers_dbm"):
        if name in value:
            value[name] = tuple(value[name])
    if "waveforms" in value:
        value["waveforms"] = tuple(tuple(row) for row in value["waveforms"])
    return base.modem_classes(modem)[3](**value)


def wait_for_work(worker, timeout):
    wait = getattr(worker, "wait_for_activity", None)
    if wait is not None and wait(timeout) is not None:
        return
    time.sleep(timeout)


class _CloseContext:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, kind, error, trace):
        self.value.close()


class _OwnerContext(_CloseContext):
    pass


@contextmanager
def open_session(args):
    """Open one exact grant and yield the shared session composition."""
    raw = base.read_file(
        args.grant_directory / "grant.json",
        16384,
        pin=args.grant_sha256,
        private=True,
    )
    plan = json.loads(raw)
    base.require(
        plan.get("schema") == "meshticulum.transport-session.v1",
        "message_service_requires_transport_grant",
    )
    modem = base.plan_modem(plan)
    radio_admission = admission(args.admission, args.admission_sha256, modem)
    version = base.firmware_identity(
        args.firmware_source,
        args.firmware_source_sha256,
    )
    profile_cls, hat_cls, serial_cls, _ = base.modem_classes(modem)

    with ExitStack() as stack:
        transport = (
            LinuxHAT(**base.hat_spi_options(args))
            if args.interface == "hat"
            else ExclusiveSerial(args.device, usb_serial=args.usb_serial)
        )
        stack.callback(transport.close)
        owner = stack.enter_context(
            _OwnerContext(
                base.HeldHardware(
                    transport,
                    by_id=args.device if args.interface == "usb" else None,
                    usb_serial=args.usb_serial,
                    event_complete_inventory=args.event_complete_inventory,
                )
            )
        )
        authority = stack.enter_context(
            _CloseContext(
                RunAuthority(
                    args.grant_directory,
                    expected_unit=args.unit,
                    host_boot_id=base.host_boot(),
                    clock=base.clock,
                    owner_probe=owner.current,
                    radio_admission=radio_admission,
                )
            )
        )
        base.require(
            authority.plan_bytes == raw and authority.application_live(),
            "message_service_authority_changed",
        )
        base.require(
            type(authority.profile) is profile_cls,
            "message_service_profile_mismatch",
        )

        worker = None
        if args.interface == "usb":
            worker = serial_cls(transport)
            identity = worker.discover(
                expected_board_id=1,
                expected_version=version,
            )
            binding = journal_binding(
                authority.grant.digest,
                identity,
                authority.profile,
            )
        else:
            binding = hat_binding(
                authority.grant.digest,
                transport.boot_id,
                authority.profile,
            )

        limits = authority.operation_limits
        journal = stack.enter_context(
            _CloseContext(
                AttemptJournal(
                    args.grant_directory / "attempts.db",
                    binding=binding,
                    max_attempts=limits.attempts,
                    max_airtime_us=limits.estimated_airtime_us,
                    create=True,
                    request_clock=lambda: base.clock()[0],
                )
            )
        )
        store = stack.enter_context(
            _CloseContext(
                SessionStore(
                    args.grant_directory / "wire.db",
                    authority.grant,
                    authority.local_peer,
                    boot_id=base.host_boot(),
                    clock=base.clock,
                    create=True,
                )
            )
        )

        if worker is not None:
            stack.callback(worker.disarm)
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
        session = stack.enter_context(
            _CloseContext(
                MessageSession(
                    authority,
                    worker,
                    cipher,
                    journal,
                    clock=base.clock,
                )
            )
        )
        yield SimpleNamespace(
            raw=raw,
            plan=plan,
            modem=modem,
            version=version,
            owner=owner,
            authority=authority,
            journal=journal,
            store=store,
            worker=worker,
            session=session,
        )


def pump_session(runtime):
    base.run_host_pump(
        runtime.session.step,
        check=runtime.authority.application_live,
        wait=lambda timeout: wait_for_work(runtime.worker, timeout),
        clock_us=lambda: base.clock()[1],
        deadline_us=math.floor(
            runtime.authority.deadlines.application_deadline_monotonic * 1_000_000
        ),
    )


def pump_until(runtime, step, complete):
    """Run bounded fabric exchanges until the caller observes its state."""
    while not complete():
        base.run_host_pump(
            step,
            check=runtime.authority.application_live,
            wait=lambda timeout: wait_for_work(runtime.worker, timeout),
            clock_us=lambda: base.clock()[1],
            deadline_us=math.floor(
                runtime.authority.deadlines.application_deadline_monotonic
                * 1_000_000
            ),
        )


def common_result(runtime, args, role, **values):
    raw = runtime.raw
    plan = runtime.plan
    result = {
        "role": role,
        "schema": "meshticulum.transport-hardware-run.v1",
        "meshticulum_version": __version__,
        "grant_sha256": base.sha(raw),
        "grant_digest": runtime.authority.grant.digest.hex(),
        "session_id": runtime.authority.grant.session.session_id.hex(),
        "generation": runtime.authority.grant.session.session_generation.hex(),
        "unit": plan["unit"],
        "host_boot_id": plan["host_boot_id"],
        "initiator": plan["initiator"],
        "responder": plan["responder"],
        "radio_modem": runtime.modem,
        "profile_sha256": base.sha(
            json.dumps(
                plan["profile"],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ),
        "firmware_identity": runtime.version,
        "interface": args.interface,
        "device_identity_sha256": (
            base.sha(args.usb_serial.encode())
            if args.usb_serial is not None
            else None
        ),
        **values,
    }
    result["attempt_journal"] = runtime.journal.snapshot()
    result["transport"] = runtime.session.snapshot()
    return result
