"""Create paired transport-session grants for two explicitly named peers.

This is a local filesystem tool. It does not enroll peers, contact a device,
write a host boot ID automatically or grant RF authority. The operator supplies
both host boot identities, the radio profile and the approved limits.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import time
import uuid

from meshticulum.bench.gfsk250_profile import Gfsk250Profile
from meshticulum.bench.gfsk_profile import GfskProfile
from meshticulum.bench.serial_protocol import RadioProfile
from meshticulum.bench.authority import revoke as revoke_authority
from meshticulum.contracts.identity import PeerID


SCHEMA = "meshticulum.transport-session.v1"
PROVISIONING_SCHEMA = "meshticulum.transport-provisioning.v1"
MAX_WINDOW_US = 1_200_000_000


def require(value, reason):
    if not value:
        raise ValueError(reason)


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def sha256(data):
    require(type(data) is bytes, "invalid_digest_input")
    return hashlib.sha256(data).hexdigest()


def _peer(value):
    require(type(value) is PeerID, "invalid_peer")
    return {"chain_id": value.chain_id, "agent_id": value.agent_id}


def _unit(value):
    require(
        type(value) is str
        and 1 <= len(value) <= 64
        and value.isascii()
        and all(character.isalnum() or character in "-_" for character in value),
        "invalid_unit",
    )
    return value


def _boot_id(value):
    require(type(value) is str and str(uuid.UUID(value)) == value, "invalid_boot_id")
    return value


def _own_private_directory(path):
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) & 0o077 == 0,
        "unsafe_provisioning_parent",
    )


def _write(path, data):
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            require(written > 0, "provisioning_write_failed")
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_private(path, limit):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(descriptor)
        require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and stat.S_IMODE(before.st_mode) in (0o600, 0o400)
            and before.st_nlink == 1
            and 0 < before.st_size <= limit,
            "unsafe_profile_file",
        )
        data = os.read(descriptor, limit + 1)
        after = os.fstat(descriptor)
        stamp = lambda info: (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        require(
            len(data) == before.st_size
            and stamp(before) == stamp(after)
            and stamp(after) == stamp(Path(path).lstat()),
            "profile_file_changed",
        )
        return data
    finally:
        os.close(descriptor)


def _profile(value, radio_modem):
    require(type(value) is dict, "invalid_radio_profile")
    try:
        if radio_modem == "gfsk125":
            profile = GfskProfile.from_dict(value, board_id=1)
        elif radio_modem == "gfsk250":
            profile = Gfsk250Profile.from_dict(value, board_id=1)
        else:
            require(radio_modem is None, "invalid_radio_modem")
            profile = RadioProfile(**value)
    except (TypeError, ValueError) as error:
        raise ValueError("invalid_radio_profile") from error
    profile.encode(board_id=1)
    return dict(value)


def provision(
    output,
    *,
    initiator_unit,
    responder_unit,
    initiator_peer,
    responder_peer,
    initiator_boot_id,
    responder_boot_id,
    profile,
    radio_modem=None,
    country,
    antenna_confirmed,
    issued_epoch_us,
    duration_seconds,
    max_message_bytes,
    max_messages,
    max_total_bytes,
    max_frames,
    session_id=None,
    generation=None,
):
    """Create the two endpoint directories and return non-secret metadata."""
    initiator_unit = _unit(initiator_unit)
    responder_unit = _unit(responder_unit)
    require(initiator_unit != responder_unit, "duplicate_units")
    require(type(initiator_peer) is PeerID and type(responder_peer) is PeerID, "invalid_peer")
    require(initiator_peer != responder_peer, "identical_peers")
    initiator_boot_id = _boot_id(initiator_boot_id)
    responder_boot_id = _boot_id(responder_boot_id)
    profile = _profile(profile, radio_modem)
    require(
        type(country) is str
        and country.isascii()
        and len(country) == 2
        and country.isalpha(),
        "invalid_country",
    )
    require(antenna_confirmed is True, "explicit_antenna_confirmation_required")
    require(type(issued_epoch_us) is int and 1 <= issued_epoch_us < 2**63, "invalid_issue_time")
    require(
        type(duration_seconds) is int
        and 1 <= duration_seconds <= MAX_WINDOW_US // 1_000_000,
        "invalid_duration",
    )
    expires_epoch_us = issued_epoch_us + duration_seconds * 1_000_000
    require(expires_epoch_us - issued_epoch_us <= MAX_WINDOW_US, "invalid_duration")
    require(
        type(max_message_bytes) is int and 208 <= max_message_bytes <= 16_384,
        "invalid_message_limit",
    )
    require(
        type(max_messages) is int and 1 <= max_messages <= 256,
        "invalid_message_count",
    )
    require(
        type(max_total_bytes) is int
        and max_message_bytes <= max_total_bytes <= 4 * 1024 * 1024,
        "invalid_byte_budget",
    )
    require(
        type(max_frames) is int and 2 * max_messages <= max_frames <= 8192,
        "invalid_frame_budget",
    )
    session_id = secrets.token_bytes(16) if session_id is None else session_id
    generation = secrets.token_bytes(16) if generation is None else generation
    require(type(session_id) is bytes and len(session_id) == 16 and session_id != bytes(16),
            "invalid_session_id")
    require(type(generation) is bytes and len(generation) == 16 and generation != bytes(16),
            "invalid_generation")

    transport = {
        "protocol": "MTP1",
        "max_message_bytes": max_message_bytes,
        "max_messages": max_messages,
        "max_total_bytes": max_total_bytes,
    }
    common = {
        "schema": SCHEMA,
        "initiator": _peer(initiator_peer),
        "responder": _peer(responder_peer),
        "session_id": session_id.hex(),
        "generation": generation.hex(),
        "issued_epoch_us": issued_epoch_us,
        "expires_epoch_us": expires_epoch_us,
        "profile": profile,
        "country": country.upper(),
        "antenna_confirmed": True,
        "max_frames": max_frames,
        "transport": transport,
    }
    if radio_modem is not None:
        common["radio_modem"] = radio_modem
    plans = {}
    for role, unit, local_peer, boot_id in (
        ("initiator", initiator_unit, initiator_peer, initiator_boot_id),
        ("responder", responder_unit, responder_peer, responder_boot_id),
    ):
        plan = dict(common)
        plan.update(unit=unit, local_peer=_peer(local_peer), host_boot_id=boot_id)
        plans[role] = plan

    output = Path(output).absolute()
    require(not output.exists() and not output.is_symlink(), "provisioning_output_exists")
    parent = output.parent
    _own_private_directory(parent)
    staging = Path(tempfile.mkdtemp(prefix="." + output.name + ".", dir=parent))
    os.chmod(staging, 0o700)
    secret = secrets.token_bytes(32)
    try:
        endpoint_records = {}
        for role, plan in plans.items():
            directory = staging / role
            directory.mkdir(mode=0o700)
            raw_plan = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"
            _write(directory / "grant.json", raw_plan)
            _write(directory / "secret.bin", secret)
            _write(directory / "active", b"active\n")
            endpoint_records[role] = {
                "unit": plan["unit"],
                "local_peer": plan["local_peer"],
                "host_boot_id": plan["host_boot_id"],
                "grant_sha256": sha256(raw_plan),
            }
        metadata = {
            "schema": PROVISIONING_SCHEMA,
            "session_id": session_id.hex(),
            "generation": generation.hex(),
            "issued_epoch_us": issued_epoch_us,
            "expires_epoch_us": expires_epoch_us,
            "transport": transport,
            "firmware_profile": profile,
            "radio_modem": radio_modem,
            "endpoints": endpoint_records,
            "secret_written": True,
        }
        _write(staging / "PROVISIONING.json",
               json.dumps(metadata, sort_keys=True, indent=2).encode("ascii") + b"\n")
        descriptor = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        staging.rename(output)
        descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except BaseException:
        # The staging directory is newly created under a verified owner-private
        # parent and contains no pre-existing user data.
        import shutil
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return metadata


def revoke(directory):
    """Retire one consumed or unspent endpoint grant under its write lock."""
    directory = Path(directory).absolute()
    _own_private_directory(directory)
    active = directory / "active"
    info = active.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1,
        "unsafe_active_marker",
    )
    revoke_authority(directory)
    require(active.read_bytes() == b"retired\n", "revocation_not_durable")
    return {"directory": str(directory), "status": "retired"}


def inspect(directory):
    """Inspect one grant without consuming it or opening a radio."""
    directory = Path(directory).absolute()
    _own_private_directory(directory)
    grant_raw = _read_private(directory / "grant.json", 16384)
    secret = _read_private(directory / "secret.bin", 32)
    active = _read_private(directory / "active", 16)
    plan = json.loads(grant_raw)
    require(
        type(plan) is dict
        and plan.get("schema") == SCHEMA
        and type(plan.get("transport")) is dict
        and plan["transport"].get("protocol") == "MTP1",
        "invalid_transport_grant",
    )
    require(len(secret) == 32 and secret != bytes(32), "invalid_session_secret")
    require(active in (b"active\n", b"retired\n"), "invalid_active_marker")
    _profile(plan.get("profile"), plan.get("radio_modem"))
    PeerID(**plan["local_peer"])
    PeerID(**plan["initiator"])
    PeerID(**plan["responder"])
    return {
        "directory": str(directory),
        "grant_sha256": sha256(grant_raw),
        "session_id": plan["session_id"],
        "generation": plan["generation"],
        "unit": plan["unit"],
        "host_boot_id": plan["host_boot_id"],
        "issued_epoch_us": plan["issued_epoch_us"],
        "expires_epoch_us": plan["expires_epoch_us"],
        "transport": plan["transport"],
        "status": "active" if active == b"active\n" else "retired",
        "secret_present": True,
    }


def parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a paired endpoint grant")
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--initiator-unit", required=True)
    create.add_argument("--responder-unit", required=True)
    create.add_argument("--initiator-chain", required=True)
    create.add_argument("--initiator-agent", required=True)
    create.add_argument("--responder-chain", required=True)
    create.add_argument("--responder-agent", required=True)
    create.add_argument("--initiator-boot-id", required=True)
    create.add_argument("--responder-boot-id", required=True)
    create.add_argument("--profile-json", type=Path, required=True)
    create.add_argument("--radio-modem", choices=("gfsk125", "gfsk250"))
    create.add_argument("--country", required=True)
    create.add_argument("--antenna-confirmed", action="store_true")
    create.add_argument("--duration-seconds", type=int, default=600)
    create.add_argument("--issued-epoch-us", type=int)
    create.add_argument("--max-message-bytes", type=int, default=4096)
    create.add_argument("--max-messages", type=int, default=8)
    create.add_argument("--max-total-bytes", type=int, default=32768)
    create.add_argument("--max-frames", type=int, default=512)
    create.add_argument("--session-id", type=lambda text: bytes.fromhex(text))
    create.add_argument("--generation", type=lambda text: bytes.fromhex(text))
    close = commands.add_parser("revoke", help="durably retire one endpoint grant")
    close.add_argument("--directory", type=Path, required=True)
    inspect_command = commands.add_parser("inspect", help="read grant status without consuming it")
    inspect_command.add_argument("--directory", type=Path, required=True)
    return parser


def main():
    args = parser().parse_args()
    if args.command == "revoke":
        print(json.dumps(revoke(args.directory), sort_keys=True))
        return
    if args.command == "inspect":
        print(json.dumps(inspect(args.directory), sort_keys=True))
        return
    profile = json.loads(_read_private(args.profile_json.absolute(), 8192))
    issued = args.issued_epoch_us if args.issued_epoch_us is not None else time.time_ns() // 1000
    metadata = provision(
        args.output,
        initiator_unit=args.initiator_unit,
        responder_unit=args.responder_unit,
        initiator_peer=PeerID(args.initiator_chain, args.initiator_agent),
        responder_peer=PeerID(args.responder_chain, args.responder_agent),
        initiator_boot_id=args.initiator_boot_id,
        responder_boot_id=args.responder_boot_id,
        profile=profile,
        radio_modem=args.radio_modem,
        country=args.country,
        antenna_confirmed=args.antenna_confirmed,
        issued_epoch_us=issued,
        duration_seconds=args.duration_seconds,
        max_message_bytes=args.max_message_bytes,
        max_messages=args.max_messages,
        max_total_bytes=args.max_total_bytes,
        max_frames=args.max_frames,
        session_id=args.session_id,
        generation=args.generation,
    )
    print(json.dumps({
        "output": str(args.output.absolute()),
        "session_id": metadata["session_id"],
        "expires_epoch_us": metadata["expires_epoch_us"],
        "endpoints": metadata["endpoints"],
    }, sort_keys=True))


if __name__ == "__main__":
    main()
