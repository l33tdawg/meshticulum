#!/usr/bin/env python3
"""A bounded own-hardware file example; see examples/README.md before `transfer`.

`manifest`, `assemble` and `firmware-identity` use no hardware. `transfer`
consumes already approved RunAuthority grants. It neither provisions grants nor
discovers RF permission.
No application or fleet integration is imported by this example.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import struct
import threading
import time

from meshticulum.bench.admission import Gfsk250Admission, RadioAdmission
from meshticulum.bench.continuation import ContinuationRecord, ContinuationApproval, ContinuationAdmission, ContinuationOwner, canonical as continuation_canonical
from meshticulum.bench.attempts import AttemptJournal
from meshticulum.bench.authority import OperationLimits, RunAuthority
from meshticulum.bench.flow_runtime import BenchFlow
from meshticulum.bench.host_timing import HostPhaseTimings, Phase, phase
from meshticulum.bench.authority_timing import AuthorityPhaseTimings, AuthorityPhase, authority_timed, AuthorityTimingBindings
from meshticulum.bench.host_pump import run_host_pump
from meshticulum.bench.gfsk250_profile import Gfsk250Profile
from meshticulum.bench.open_watch import OpenCollisionWatch
from meshticulum.bench.objects import VerifiedChunks, VerifiedFile64, VerifiedFile48
from meshticulum.bench.file_capability import FILE64_BYTES, FILE64_SCHEMA, FILE48_BYTES, FILE48_SCHEMA, file_capability_mode
from meshticulum.bench.serial_port import ExclusiveSerial, usb_identity
from meshticulum.bench.serial_protocol import Frame, Message, Gfsk250Status, RadioProfile
from meshticulum.bench.serial_worker import Gfsk250SerialWorker, SerialWorker, journal_binding
from meshticulum.bench.burst_worker import BurstSerialWorker
from meshticulum.bench.state import SessionStore
from meshticulum.bench.wire import SessionCipher, require
from meshticulum.bench.turn_end import admitted as turn_end_admitted
from meshticulum.scheduler.budget import BudgetPolicy, Ledger

CHUNK_BYTES, MAX_FILE_BYTES, ACK_GRACE_US = 16384, 64 * 16384, 20000000
FILE_SCHEMA = 'meshticulum.example-radio-file.v1'
MAX_FIRMWARE_SOURCE_BYTES = 8 * 1024 * 1024
MODEMS = ('gfsk250', 'lora')
Gfsk250HATWorker = HATWorker = LinuxHAT = None


def hat_worker_cls(modem):
    """Resolve HAT-only imports after the USB fast path has been admitted."""
    global Gfsk250HATWorker, HATWorker
    if modem == 'gfsk250':
        if Gfsk250HATWorker is None:
            from meshticulum.bench.hat_worker import Gfsk250HATWorker as value
            Gfsk250HATWorker = value
        return Gfsk250HATWorker
    if HATWorker is None:
        from meshticulum.bench.hat_worker import HATWorker as value
        HATWorker = value
    return HATWorker


def linux_hat_cls():
    global LinuxHAT
    if LinuxHAT is None:
        from meshticulum.bench.linux_hat import LinuxHAT as value
        LinuxHAT = value
    return LinuxHAT


def modem_classes(modem):
    """Return profile, HAT worker, serial worker and admission for one modem."""
    if modem == 'gfsk250':
        return (Gfsk250Profile, hat_worker_cls('gfsk250'),
                Gfsk250SerialWorker, Gfsk250Admission)
    require(modem == 'lora', 'example_unknown_radio_modem')
    return (RadioProfile, hat_worker_cls('lora'),
            SerialWorker, RadioAdmission)


def plan_modem(plan):
    """Plans without a modem marker are the LoRa profile path."""
    modem = plan.get('radio_modem')
    if modem is None:
        return 'lora'
    require(modem == 'gfsk250', 'example_unknown_radio_modem')
    return modem


def add_operation_limit_arguments(parser):
    parser.add_argument('--operation-attempt-limit', type=int,
        help='reduce this operation journal attempt cap; never changes the MCU boot cap')
    parser.add_argument('--operation-airtime-limit-us', type=int,
        help='reduce this operation journal estimated-airtime cap in microseconds')


def add_host_timing_argument(parser):
    parser.add_argument('--data-turn-end', action='store_true',
                        help='opt in to grant-bound authenticated train32 final-admission DATA')
    parser.add_argument('--hat-spi-hz', type=int, choices=(1000000, 4000000),
                        help='Explicit HAT SPI request; default remains 1 MHz. 4 MHz is experimental.')
    parser.add_argument('--hat-checked-rearm', action='store_true',
                        help='opt in to checked, consume-once HAT RX rearm handoff')
    parser.add_argument('--hat-receive-timeline', action='store_true',
                        help='Bounded receive/rearm timing diagnostic; extra host clocks, no extra SPI')
    parser.add_argument('--hat-receive-reasons', action='store_true',
                        help='Collect bounded HAT receive software counters (no packet identities).')
    parser.add_argument('--profile-authority', action='store_true',
        help='bounded inclusive wall/thread-CPU authority diagnostics; no scheduler-causation claim')
    parser.add_argument('--profile-host', action='store_true',
        help='include bounded host phase timings; diagnostic only, adds measurement overhead')


def hat_spi_options(args):
    value = getattr(args, 'hat_spi_hz', None)
    require(value is None or (args.interface == 'hat' and type(value) is int
            and value in (1000000, 4000000)), 'invalid_hat_spi_hz_option')
    return {} if value is None else dict(spi_hz=value)


def operation_journal_limits(args, admitted):
    attempts = getattr(args, 'operation_attempt_limit', None)
    airtime = getattr(args, 'operation_airtime_limit_us', None)
    limits = OperationLimits(admitted.attempts if attempts is None else attempts,
                             admitted.estimated_airtime_us if airtime is None else airtime)
    require(limits.attempts <= admitted.attempts
            and limits.estimated_airtime_us <= admitted.estimated_airtime_us,
            'example_operation_limits_exceed_grant')
    return limits


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path, limit, *, pin=None, private=False):
    """Read an ordinary bounded local file, refusing replacement and mutation."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                and 0 < before.st_size <= limit, 'invalid_example_file')
        if private:
            require(before.st_uid == os.geteuid()
                    and stat.S_IMODE(before.st_mode) == 0o600, 'example_file_not_private')
        data = os.read(fd, limit + 1)
        after = os.fstat(fd)
        stamp = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid,
                           s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        require(len(data) == before.st_size and stamp(before) == stamp(after)
                and stamp(after) == stamp(Path(path).lstat()), 'example_file_changed')
        require(pin is None or sha(data) == pin, 'example_file_hash_mismatch')
        return data
    finally:
        os.close(fd)


def file_mode(*, file64=False, file48=False):
    require(type(file64) is bool, 'invalid_file64_option')
    require(type(file48) is bool, 'invalid_file48_option')
    require(not (file64 and file48), 'invalid_explicit_file_mode')
    return 'file48' if file48 else ('file64' if file64 else None)


def file_cache(mode):
    return VerifiedFile48 if mode == 'file48' else (VerifiedFile64 if mode == 'file64' else VerifiedChunks)


def manifest(data, *, file64=False, file48=False):
    mode = file_mode(file64=file64, file48=file48)
    require(not file48 or type(data) is bytes and len(data) == FILE48_BYTES, 'invalid_file48_size')
    require(not file64 or type(data) is bytes and len(data) == FILE64_BYTES, 'invalid_file64_size')
    chunk_bytes = FILE48_BYTES if file48 else (FILE64_BYTES if file64 else CHUNK_BYTES)
    require(type(data) is bytes and 0 < len(data) <= MAX_FILE_BYTES, 'example_file_size')
    digest = sha(data)
    return {'schema': FILE48_SCHEMA if file48 else (FILE64_SCHEMA if file64 else FILE_SCHEMA), 'bytes': len(data), 'sha256': digest,
            'chunks': [{'object_id': digest, 'chunk_index': i, 'bytes': len(part),
                        'sha256': sha(part)} for i, part in enumerate(
                            data[n:n + chunk_bytes] for n in range(0, len(data), chunk_bytes))]}


def load_manifest(path, pin, *, file64=False, file48=False):
    mode = file_mode(file64=file64, file48=file48)
    chunk_bytes = FILE48_BYTES if file48 else (FILE64_BYTES if file64 else CHUNK_BYTES)
    value = json.loads(read_file(path, 32768, pin=pin))
    require(type(value) is dict and set(value) == {'schema', 'bytes', 'sha256', 'chunks'}
            and value['schema'] == (FILE48_SCHEMA if file48 else (FILE64_SCHEMA if file64 else FILE_SCHEMA)) and type(value['bytes']) is int
            and 0 < value['bytes'] <= MAX_FILE_BYTES and type(value['chunks']) is list
            and 1 <= len(value['chunks']) <= 64, 'invalid_example_manifest')
    require(type(value['sha256']) is str and re.fullmatch('[0-9a-f]{64}', value['sha256']),
            'invalid_example_digest')
    require(not file48 or (value['bytes'] == FILE48_BYTES and len(value['chunks']) == 1),
            'invalid_file48_manifest')
    require(not file64 or (value['bytes'] == FILE64_BYTES and len(value['chunks']) == 1),
            'invalid_file64_manifest')
    total = 0
    for index, chunk in enumerate(value['chunks']):
        require(type(chunk) is dict and set(chunk) == {'object_id', 'chunk_index', 'bytes', 'sha256'}
                and chunk['object_id'] == value['sha256'] and type(chunk['chunk_index']) is int
                and chunk['chunk_index'] == index and type(chunk['bytes']) is int
                and 0 < chunk['bytes'] <= chunk_bytes and type(chunk['sha256']) is str
                and re.fullmatch('[0-9a-f]{64}', chunk['sha256']), 'invalid_example_chunk')
        require(index == len(value['chunks']) - 1 or chunk['bytes'] == chunk_bytes,
                'noncanonical_example_chunks')
        total += chunk['bytes']
    require(mode is None or value['chunks'][0]['sha256'] == value['sha256'],
            'invalid_file48_manifest' if file48 else 'invalid_file64_manifest')
    require(total == value['bytes'], 'example_manifest_size_mismatch')
    return value


def publish(path, data):
    """Publish a verified result once; never overwrite an existing destination."""
    directory = Path(path).absolute().parent
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, 'example_output_directory_not_private')
    # VerifiedChunks uses fsynced no-replace publication and directory syncs.
    VerifiedChunks._publish(Path(path), data)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def bind_file_window(cache, file, issued, expires, *, time_source=None, boot_reader=None):
    return FileWindow(cache.path, file, issued, expires,
                      time_source=time_source, boot_reader=boot_reader)


def clock():
    return time.time_ns() // 1000, time.monotonic_ns() // 1000


def host_boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def firmware_source_identity(source):
    require(type(source) is dict
            and source.get('schema') == 'meshticulum.raw-firmware-prepared.v1'
            and type(source.get('application')) is dict
            and set(source['application']) in (
                {'main.cpp', 'protocol.hpp', 'gfsk_profile.hpp', 'gfsk250_profile.hpp'},
                {'main.cpp', 'protocol.hpp', 'gfsk_profile.hpp', 'gfsk250_profile.hpp',
                 'burst_adapter.hpp', 'experimental/tx_burst.hpp'},
                {'main.cpp', 'protocol.hpp', 'gfsk_profile.hpp', 'gfsk250_profile.hpp',
                 'burst_adapter.hpp', 'experimental/tx_burst.hpp', 'native_profile.hpp',
                 'native_profile_config.hpp'},
                {'main.cpp', 'protocol.hpp', 'gfsk_profile.hpp', 'gfsk250_profile.hpp',
                 'burst_adapter.hpp', 'experimental/tx_burst.hpp', 'native_profile.hpp',
                 'native_profile_config.hpp', 'burst_wake_hint.hpp'})
            and all(type(value) is str and re.fullmatch('[0-9a-f]{64}', value)
                    for value in source['application'].values())
            and source.get('identity') == 'mtb1-' + sha(json.dumps(
                source['application'], sort_keys=True).encode())[:10], 'example_firmware_source_mismatch')
    return source['identity']


def firmware_identity(path, pin):
    return firmware_source_identity(json.loads(read_file(path, 65536, pin=pin)))


def compact_firmware_identity(args):
    """Retain an exact full-manifest digest; do not verify a build or source tree."""
    pin = args.firmware_source_sha256
    require(type(pin) is str and re.fullmatch('[0-9a-f]{64}', pin), 'invalid_example_digest')
    source = json.loads(read_file(args.firmware_source, MAX_FIRMWARE_SOURCE_BYTES, pin=pin))
    identity = firmware_source_identity(source)
    compact = {key: source[key] for key in ('schema', 'identity', 'application')}
    compact['source_manifest_sha256'] = pin
    data = json.dumps(compact, sort_keys=True, separators=(',', ':')).encode() + b'\n'
    publish(args.output, data)
    return dict(output=str(args.output), identity=identity,
                firmware_source_sha256=sha(data), source_manifest_sha256=pin)


def inspect_usb(args):
    """HELLO, capabilities and STATUS only: no grant, ARM, TX or disarm."""
    modem = getattr(args, 'modem', 'gfsk250')
    _, _, serial_cls, _ = modem_classes(modem)
    version = firmware_identity(args.firmware_source, args.firmware_source_sha256)
    with ExclusiveSerial(args.device, usb_serial=args.usb_serial) as channel:
        worker = serial_cls(channel)
        identity = worker.discover(expected_board_id=1, expected_version=version)
        request, deadline = secrets.randbits(63) or 1, channel.monotonic() + 2
        worker._send(Frame(Message.STATUS, identity.boot, request), deadline)
        reply = worker._wait(request, deadline)
        require(reply.boot == identity.boot and reply.request == request
                and channel.monotonic() < deadline, 'example_unbound_status')
        if modem == 'gfsk250' and reply.type is Message.REFUSED and reply.body == b'\x01':
            # Current firmware refuses LoRa STATUS in GFSK mode (BAD_COMMAND).
            # Query that modem without reconfiguring it or renewing this deadline.
            request += 1
            worker._send(Frame(Message.GFSK250_STATUS, identity.boot, request), deadline)
            reply = worker._wait(request, deadline)
            require(reply.type is Message.GFSK250_STATUS_REPLY, 'example_expected_gfsk250_status')
        require(reply.boot == identity.boot and reply.request == request
                and channel.monotonic() < deadline, 'example_unbound_status')
        if reply.type is Message.GFSK250_STATUS_REPLY:
            status = Gfsk250Status.from_reply(reply, boot=identity.boot,
                request=request, board_id=identity.board_id)
            require(not status.armed and not status.transmitting and not status.fenced,
                    'example_board_not_disarmed_and_unfenced')
            attempts, airtime, dropped = (status.boot_attempts,
                status.boot_reserved_estimated_airtime_us, status.dropped_receive)
        else:
            require(reply.type is Message.STATUS_REPLY and len(reply.body) == 49,
                    'example_expected_unconfigured_or_gfsk250_status')
            attempts, airtime, dropped = struct.unpack('!IQI', reply.body[30:46])
            require(reply.body[46:] == bytes(3), 'example_board_not_disarmed_and_unfenced')
        return dict(firmware=version, boot=identity.boot.hex(), board_id=identity.board_id,
                    boot_attempts=attempts, boot_reserved_airtime_us=airtime,
                    dropped_receive=dropped, armed=False, transmitting=False, fenced=False)


class FileWindow:
    """A retained original file clock/boot binding; not RF authority."""
    def __init__(self, directory, file, issued, expires, *, time_source=None, boot_reader=None,
                 max_window_us=240_000_000):
        self.path = Path(directory) / (file['sha256'] + '-window.json')
        self.clock, self.boot_reader = time_source or clock, boot_reader or host_boot
        now = self.clock()
        require(type(issued) is int and type(expires) is int and 0 < issued < expires
                and type(max_window_us) is int and 0 < max_window_us <= 1200000000
                and expires - issued <= max_window_us and issued <= now[0] < expires,
                'example_file_window_bound')
        expected = dict(schema='meshticulum.example-file-window.v2', manifest=file,
                        issued_epoch_us=issued, expires_epoch_us=expires,
                        host_boot_id=self.boot_reader())
        if not self.path.exists():
            first = dict(expected, original_epoch_us=now[0], original_monotonic_us=now[1],
                         deadline_monotonic_us=now[1] + expires - now[0])
            publish(self.path, json.dumps(first, sort_keys=True, separators=(',', ':')).encode())
        self.raw = read_file(self.path, 65536, private=True)
        self.record = json.loads(self.raw)
        require(set(self.record) == set(expected) | {'original_epoch_us', 'original_monotonic_us',
                'deadline_monotonic_us'} and all(self.record[k] == v for k, v in expected.items())
                and all(type(self.record[k]) is int for k in ('original_epoch_us',
                    'original_monotonic_us', 'deadline_monotonic_us'))
                and self.record['deadline_monotonic_us'] == self.record['original_monotonic_us']
                    + expires - self.record['original_epoch_us'], 'example_original_file_window_changed')
        info = self.path.lstat()
        self.identity = (info.st_dev, info.st_ino)
        self.deadline_us, self.last = self.record['deadline_monotonic_us'], None
        self.check()

    @authority_timed(AuthorityPhase.FILE_WINDOW_CHECK)
    def check(self):
        info = self.path.lstat()
        require((info.st_dev, info.st_ino) == self.identity
                and read_file(self.path, 65536, private=True) == self.raw
                and self.boot_reader() == self.record['host_boot_id'], 'example_file_window_rebound')
        now = self.clock()  # Last callback: file/boot reads cannot make this a stale sample.
        require(type(now) is tuple and len(now) == 2
                and all(type(n) is int and 0 <= n < 2**63 for n in now), 'example_invalid_clock')
        require(self.record['original_epoch_us'] <= now[0] < self.record['expires_epoch_us']
                and self.record['original_monotonic_us'] <= now[1] < self.deadline_us
                and (self.last is None or all(a >= b for a, b in zip(now, self.last))),
                'example_original_file_window_expired')
        self.last = now
        return now

    def current(self):
        try:
            self.check()
            return True
        except (OSError, ValueError):
            return False

    def require_capacity(self, remaining_parts):
        now = self.check()
        require(type(remaining_parts) is int and remaining_parts > 0
                and remaining_parts * ACK_GRACE_US < self.deadline_us - now[1],
                'example_no_time_for_remaining_ack_graces')

    def pin_mcu(self, identity):
        self.check()
        path = self.path.with_name(self.path.stem + '-mcu.json')
        raw = json.dumps(dict(file_window_sha256=sha(self.raw), boot=identity.boot.hex(),
            board_id=identity.board_id, firmware=identity.version), sort_keys=True).encode()
        if not path.exists():
            publish(path, raw)
        require(read_file(path, 4096, private=True) == raw, 'example_mcu_boot_or_identity_changed')
        self.check()


class HeldHardware:
    """Fresh cooperative OS ownership checks for an already exclusive driver.

    The SDK process must not fork or pass its held device descriptors. Host
    root is trusted; this probe does not isolate the radio from host root.
    """
    def __init__(self, transport, *, by_id=None, usb_serial=None, event_complete_inventory=False):
        self.transport, self.by_id, self.usb_serial = transport, by_id, usb_serial
        self.boot, self.pid = host_boot(), os.getpid()
        names = ('fd', 'lock_fd') if type(transport) is ExclusiveSerial else (
            'spi_fd', 'chip_fd', 'lines_fd', 'lock_fd')
        self.fds = tuple((name, getattr(transport, name), os.fstat(getattr(transport, name)))
                         for name in names)
        self.opens = OpenCollisionWatch(self.fds[0][2],
            event_complete_inventory=event_complete_inventory)

    def close(self):
        self.opens.close()

    @authority_timed(AuthorityPhase.OWNER_CURRENT)
    def current(self):
        try:
            if os.getpid() != self.pid or host_boot() != self.boot:
                return False
            for name, fd, original in self.fds:
                if getattr(self.transport, name) != fd:
                    return False
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino, info.st_rdev, info.st_mode, info.st_uid) != (
                        original.st_dev, original.st_ino, original.st_rdev,
                        original.st_mode, original.st_uid):
                    return False
            radio = self.fds[0][2]
            if self.by_id is not None:
                node = Path(self.by_id).resolve(strict=True)
                bound = (node.stat().st_rdev == radio.st_rdev
                         and usb_identity(node.name) == ('303a', '1001', self.usb_serial))
            else:
                bound = (Path('/dev/spidev0.0').stat().st_rdev == radio.st_rdev
                         and self.transport.boot_id == self.boot)
            return bound and self.opens.current()
        except (OSError, ValueError):
            return False


class ChunkTransfer:
    """Compose the public reliable flow; receiver ACK retirement stays finite."""
    def __init__(self, authority, worker, journal, cipher, descriptor, cache, *, clock):
        require(authority.plan['object'] == descriptor, 'example_grant_object_mismatch')
        window = authority.profile.lease_ms * 1000
        own = min(window, authority.profile.max_boot_estimated_airtime_us)
        ledger = Ledger(BudgetPolicy(window, own, min(window, 2 * own),
                                     min(window, 1000000), quantization_us=1),
                        authority.ledger_epoch, clock()[1])
        self.endpoint = BenchFlow(authority=authority, worker=worker, cipher=cipher,
            journal=journal, flow_key=authority.flow_key, contract=authority.contract,
            profile=authority.carrier_profile, ledger=ledger,
            scheduler_epoch=authority.scheduler_epoch, broker_epoch=authority.broker_epoch,
            sends=authority.sends, clock=clock,
            host_timing=getattr(journal, 'host_timing', None))
        self.authority, self.descriptor, self.cache, self.clock = authority, descriptor, cache, clock
        require(authority.application_deadline_us - clock()[1] > ACK_GRACE_US,
                'example_no_room_for_ack_retirement')
        self.completed_at = None

    def enable_receipt_confirmation(self, context):
        self.endpoint.enable_receipt_confirmation(context,
            receiver_ready=None if self.endpoint.sends else lambda: self.completed_at is not None)

    def send(self, payload):
        self.endpoint.send(payload)

    def step(self):
        require(self.authority.application_live(), 'example_authority_not_current')
        complete = self.endpoint.step()
        if not complete:
            return False
        if self.endpoint.sends:
            if self.endpoint.receipt_confirmation_enabled:
                self.endpoint.confirm_receipt()
            return True
        if self.completed_at is None:
            require(self.authority.application_live(), 'example_commit_authority_expired')
            self.cache.commit(self.descriptor, bytes(self.endpoint.received))
            require(self.authority.application_live(), 'example_commit_authority_expired')
            self.completed_at = self.clock()[1]
        # Repeated authenticated final DATA can still receive its original ACK.
        # This start is never renewed, and the original grant still bounds step.
        return (self.endpoint.receipt_confirmed
                or self.clock()[1] - self.completed_at >= ACK_GRACE_US)

    def close(self):
        self.endpoint.close()


class FileTransfer(ChunkTransfer):
    """Optional authenticated retirement bound to the original file window."""
    def __init__(self, authority, worker, journal, cipher, descriptor, cache, *,
                 clock, window, chunk, confirm_receipt=False, pace_selective_repeats=False,
                 receiver_ack_quiet_us=None):
        require(receiver_ack_quiet_us is None or type(receiver_ack_quiet_us) is int
                and receiver_ack_quiet_us == 150000, 'invalid_receiver_ack_quiet_option')
        require(type(confirm_receipt) is bool, 'invalid_receipt_confirmation_option')
        require(type(pace_selective_repeats) is bool
                and (not pace_selective_repeats or confirm_receipt),
                'invalid_selective_repeat_pacing_option')
        context = None
        if confirm_receipt:
            window.check()
            record = window.record
            require(type(chunk) is int and 0 <= chunk < len(record['manifest']['chunks'])
                    and descriptor == record['manifest']['chunks'][chunk]
                    and authority.plan['issued_epoch_us'] == record['issued_epoch_us']
                    and authority.plan['expires_epoch_us'] == record['expires_epoch_us'],
                    'example_file_receipt_context_mismatch')
            context = hashlib.sha256(json.dumps(dict(
                schema='meshticulum.file-receipt-context.v1', manifest=record['manifest'],
                chunk=chunk, issued_epoch_us=record['issued_epoch_us'],
                expires_epoch_us=record['expires_epoch_us']),
                sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).digest()
        super().__init__(authority, worker, journal, cipher, descriptor, cache, clock=clock)
        if context is not None:
            self.enable_receipt_confirmation(context)
        if pace_selective_repeats:
            self.endpoint.enable_selective_repeat_pacing()
        if receiver_ack_quiet_us is not None:
            self.endpoint.set_receiver_ack_quiet_us(receiver_ack_quiet_us)


def continuation_admission(args, plan, base):
    enabled=getattr(args,'boot_continuation',False)
    path=getattr(args,'boot_continuation_approval',None)
    pin=getattr(args,'boot_continuation_approval_sha256',None)
    require(type(enabled) is bool,'invalid_continuation_option')
    if not enabled:
        require('boot_continuation' not in plan and path is None and pin is None,'explicit_continuation_required')
        return base
    require(type(base) is RadioAdmission and path is not None and type(pin) is str
            and 'boot_continuation' in plan,'explicit_continuation_approval_required')
    record=ContinuationRecord(continuation_canonical(plan['boot_continuation']))
    raw=read_file(path,8192,pin=pin,private=True)
    approval=ContinuationApproval(raw,pin,record)
    approval.check_plan(plan)
    return ContinuationAdmission(base,approval)


def continuation_native_owner(owner, transport, record):
    expected=record.value()['baseline']['usb_serial']
    require(type(owner) is HeldHardware and type(transport) is ExclusiveSerial
            and owner.transport is transport and owner.usb_serial == expected
            and owner.by_id is not None,'continuation_requires_held_usb_owner')
    by_id=owner.by_id;current=owner.current;fds=owner.fds
    require(type(fds) is tuple and len(fds) == 2
            and tuple(row[0] for row in fds) == ('fd', 'lock_fd')
            and all(type(row[1]) is int and row[1] >= 0 for row in fds),
            'continuation_usb_descriptors_invalid')
    def binding():
        return (type(owner) is HeldHardware and owner.transport is transport
                and owner.usb_serial == expected and owner.by_id == by_id and owner.fds is fds
                and owner.current.__func__ is current.__func__
                and all(type(getattr(transport,name,None)) is int
                        and getattr(transport,name) == fd for name,fd,_ in fds))
    def check():return binding() and current() is True and binding()
    require(check(),'continuation_usb_owner_changed')
    return ContinuationOwner(check,binding)


def transfer_chunk(args):
    file = load_manifest(args.manifest, args.manifest_sha256, file64=getattr(args, 'file64', False), file48=getattr(args, 'file48', False))
    require(0 <= args.chunk < len(file['chunks']), 'example_chunk_index')
    descriptor = file['chunks'][args.chunk]
    raw = read_file(args.grant_directory / 'grant.json', 16384,
                    pin=args.grant_sha256, private=True)
    plan = json.loads(raw)
    modem = plan_modem(plan)
    mode = file_mode(file64=getattr(args, 'file64', False), file48=getattr(args, 'file48', False))
    enabled = mode is not None
    require(file_capability_mode(plan) == mode, 'example_file48_admission_mismatch' if mode == 'file48' else 'example_file64_admission_mismatch')
    require(not enabled or plan['file_capability']['manifest_sha256'] == args.manifest_sha256,
            'example_file48_manifest_pin_mismatch' if mode == 'file48' else 'example_file64_manifest_pin_mismatch')
    require(plan['object'] == descriptor
            and plan['schema'] == 'meshticulum.bench-run.v1', 'example_requires_matching_bench_grant')
    require(plan['expires_epoch_us'] - plan['issued_epoch_us'] <= 240000000,
            'example_grant_window_too_large')
    require(args.file_issued_epoch_us == plan['issued_epoch_us']
            and args.file_expires_epoch_us == plan['expires_epoch_us'],
            'example_original_file_deadline_mismatch')
    require(len(file['chunks']) * ACK_GRACE_US
            < args.file_expires_epoch_us - args.file_issued_epoch_us,
            'example_file_cannot_fit_original_window')
    admission = json.loads(read_file(args.admission, 8192, pin=args.admission_sha256, private=True))
    for name in ('frequencies_hz', 'powers_dbm'):
        if name in admission:
            admission[name] = tuple(admission[name])
    if 'waveforms' in admission:
        admission['waveforms'] = tuple(tuple(row) for row in admission['waveforms'])
    admission = modem_classes(modem)[3](**admission)
    admission = continuation_admission(args, plan, admission)
    payload = None
    if args.input is not None:
        data = read_file(args.input, MAX_FILE_BYTES)
        require(manifest(data, file64=mode == 'file64', file48=mode == 'file48') == file, 'example_input_mismatch')
        offset = args.chunk * (FILE48_BYTES if mode == 'file48' else (FILE64_BYTES if enabled else CHUNK_BYTES))
        payload = data[offset:offset + descriptor['bytes']]
    require((plan['sender_unit'] == args.unit) == (payload is not None), 'example_role_mismatch')
    version = firmware_identity(args.firmware_source, args.firmware_source_sha256)
    cache = file_cache(mode)(args.chunks)
    window = bind_file_window(cache, file, args.file_issued_epoch_us, args.file_expires_epoch_us)
    window.require_capacity(len(file['chunks']) - args.chunk)
    return run_object(args, raw, admission, version, payload, window,
        lambda authority, worker, journal, cipher: FileTransfer(
            authority, worker, journal, cipher, descriptor, cache, clock=clock,
            window=window, chunk=args.chunk,
            confirm_receipt=getattr(args, 'confirm_receipt', False),
            pace_selective_repeats=getattr(args, 'pace_selective_repeats', False),
            receiver_ack_quiet_us=getattr(args, 'receiver_ack_quiet_us', None)))


class FileHardware:
    """Keep OS ownership for one file; every part still uses a fresh grant.

    This holds no worker, ARM, cipher or journal across parts. A failed part or
    failed cleanup permanently prevents another loan from this owner.
    """
    _paths = ('state', 'device', 'pack', 'trust_root', 'admission', 'firmware_source','boot_continuation_approval')
    _values = ('unit', 'interface', 'usb_serial', 'manifest_sha256',
               'trust_root_sha256', 'admission_sha256', 'firmware_source_sha256',
               'file_issued_epoch_us', 'file_expires_epoch_us', 'event_complete_inventory', 'receiver_ack_quiet_us', 'file64', 'file48', 'hat_receive_reasons', 'hat_receive_timeline', 'hat_spi_hz', 'hat_checked_rearm', 'data_turn_end', 'boot_continuation', 'boot_continuation_approval_sha256')

    @classmethod
    def _binding(cls, args):
        return tuple(None if getattr(args, key, None) is None else
                     str(Path(getattr(args, key)).absolute()) for key in cls._paths) + tuple(
                         getattr(args, key, None) for key in cls._values)

    def __init__(self, args):
        require(args.interface in ('usb', 'hat'), 'example_unknown_interface')
        self.binding = self._binding(args)
        self.pid, self.thread, self.boot = os.getpid(), threading.get_ident(), host_boot()
        self.closed = self.active = self.poisoned = False
        self.window_raw = None
        self.options = (args.interface, args.device, getattr(args, 'usb_serial', None))
        self.spi_options = hat_spi_options(args)
        self.transport = self.owner = None
        self.event_complete_inventory = getattr(args, 'event_complete_inventory', False)

    def _open(self):
        interface, device, serial = self.options
        if interface == 'hat':
            self.transport = linux_hat_cls()(**self.spi_options)
        else:
            self.transport = ExclusiveSerial(device, usb_serial=serial)
        try:
            self.owner = HeldHardware(self.transport,
                by_id=device if interface == 'usb' else None, usb_serial=serial,
                event_complete_inventory=self.event_complete_inventory)
        except BaseException as error:
            self.closed = True
            try:
                self.transport.close()
            except BaseException as cleanup:
                raise BaseExceptionGroup('File owner setup and cleanup failed', [error, cleanup]) from None
            raise

    def _check_context(self):
        # A changed boot prevents another loan, but must not prevent this
        # process/thread from closing its descriptors after a failed check.
        require((self.pid, self.thread) == (os.getpid(), threading.get_ident()),
                'example_file_hardware_binding_changed')

    def borrow(self, args, window, timing):
        self._check_context()
        require(not self.closed and not self.poisoned and not self.active,
                'example_file_hardware_not_available')
        require(self.boot == host_boot() and self.binding == self._binding(args),
                'example_file_hardware_binding_changed')
        window.check()
        require(type(window.raw) is bytes, 'example_original_file_window_changed')
        if self.transport is None:
            self._open()
        require(self.owner.current(),
                'example_file_hardware_owner_changed')
        if self.window_raw is None:
            self.window_raw = window.raw
        require(self.window_raw == window.raw, 'example_original_file_window_changed')
        self.transport.host_timing = timing
        self.active = True
        return self.transport, self.owner

    def release(self, success):
        self._check_context()
        require(self.active and type(success) is bool, 'example_file_hardware_not_borrowed')
        self.active = False
        self.poisoned = self.poisoned or not success
        self.transport.host_timing = None

    def poison(self):
        """Stop reuse after a surrounding verification/publication failure."""
        self._check_context()
        self.poisoned = True

    def close(self):
        self._check_context()
        if self.closed:
            return
        require(not self.active, 'example_file_hardware_still_borrowed')
        self.closed = True
        errors = []
        for close in ([self.owner.close] if self.owner is not None else []) + (
                [self.transport.close] if self.transport is not None else []):
            try:
                close()
            except BaseException as error:
                errors.append(error)
        if errors:
            raise BaseExceptionGroup('File hardware cleanup failed', errors)

    def __enter__(self):
        self._check_context()
        require(not self.closed and not self.poisoned, 'example_file_hardware_not_available')
        return self

    def __exit__(self, kind, error, trace):
        try:
            self.close()
        except BaseException as cleanup:
            if error is not None:
                raise BaseExceptionGroup('File transfer and hardware cleanup failed', [error, cleanup]) from None
            raise


def run_object(args, raw, admission, version, payload, window, factory, *, hardware=None):
    plan = json.loads(raw)
    turn_end = getattr(args, 'data_turn_end', False)
    require(type(turn_end) is bool and turn_end is turn_end_admitted(plan),
            'turn_end_example_capability_mismatch')
    if type(admission) is ContinuationAdmission:
        require(getattr(args,'boot_continuation',False) is True,'explicit_continuation_required')
        admission.approval.check_plan(plan)
        require(args.interface == ('usb' if plan['unit'] == plan['sender_unit'] else 'hat'),
                'continuation_requires_usb_sender_hat_receiver')
    else:
        require('boot_continuation' not in plan,'explicit_continuation_admission_required')
    admitted_limits = OperationLimits.from_plan(plan)
    limits = operation_journal_limits(args, admitted_limits)
    checked_rearm = getattr(args, 'hat_checked_rearm', False)
    require(type(checked_rearm) is bool and (not checked_rearm or args.interface == 'hat'),
            'invalid_hat_checked_rearm_option')
    receive_timeline = getattr(args, 'hat_receive_timeline', False)
    require(type(receive_timeline) is bool and (not receive_timeline or args.interface == 'hat'),
            'invalid_hat_receive_timeline_option')
    receive_reasons = getattr(args, 'hat_receive_reasons', False)
    require(type(receive_reasons) is bool and (not receive_reasons or args.interface == 'hat'),
            'invalid_hat_receive_reasons_option')
    spi_options = hat_spi_options(args)
    worker = None
    profile_authority = getattr(args, 'profile_authority', False)
    require(type(profile_authority) is bool, 'invalid_authority_profile_option')
    authority_timing = AuthorityPhaseTimings() if profile_authority else None
    diagnostic_bindings = AuthorityTimingBindings(authority_timing)
    timing = HostPhaseTimings() if getattr(args, 'profile_host', False) else None
    timing_kw = {} if timing is None else dict(host_timing=timing)
    if hardware is None:
        if args.interface == 'hat':
            transport = linux_hat_cls()(**spi_options)
        else:
            transport = ExclusiveSerial(
                args.device, usb_serial=args.usb_serial, **timing_kw)
        owner, cleanup = None, [transport.close]
    else:
        require(type(hardware) is FileHardware, 'example_requires_file_hardware')
        transport, owner = hardware.borrow(args, window, timing)
        cleanup = []
    errors, result = [], None
    try:
        if hardware is None:
            owner = HeldHardware(transport, by_id=args.device if args.interface == 'usb' else None,
                                 usb_serial=args.usb_serial,
                                 event_complete_inventory=getattr(args, 'event_complete_inventory', False))
            cleanup.append(owner.close)
        authority = RunAuthority(args.grant_directory, expected_unit=args.unit,
            host_boot_id=host_boot(), clock=clock, owner_probe=lambda: owner.current() and window.current(), radio_admission=admission)
        cleanup.append(authority.close)
        require(authority.plan_bytes == raw and authority.application_live(), 'example_authority_changed')
        require(authority.operation_limits == admitted_limits, 'example_operation_limits_changed')
        profile = authority.profile
        profile_cls, hat_cls, serial_cls, _ = modem_classes(plan_modem(plan))
        require(type(profile) is profile_cls, 'example_requires_matching_profile')
        policy = authority.data_burst_policy
        require(not policy or not authority.sends or args.interface == 'usb',
                'data_burst_sender_requires_usb')
        worker = ((BurstSerialWorker(transport, policy=policy, **timing_kw) if policy and authority.sends
                   else serial_cls(transport, **timing_kw)) if args.interface == 'usb' else None)
        if worker is not None:
            identity = worker.discover(expected_board_id=1, expected_version=version)
            window.pin_mcu(identity)
            binding = journal_binding(authority.grant.digest, identity, profile)
        else:
            from meshticulum.bench.hat_worker import (
                journal_binding as hat_binding)
            binding = hat_binding(authority.grant.digest, transport.boot_id, profile)
        journal = AttemptJournal(args.grant_directory / 'attempts.db', binding=binding,
            max_attempts=limits.attempts, max_airtime_us=limits.estimated_airtime_us,
            create=True, request_clock=lambda: clock()[0], **timing_kw)
        cleanup.append(journal.close)
        store = SessionStore(args.grant_directory / 'wire.db', authority.grant, authority.local_peer,
                             boot_id=host_boot(), clock=clock, create=True)
        cleanup.extend((store.close, store.retire))
        authorize = authority.application_live
        if worker is not None:
            # Retain containment even when ARM only partially succeeds.
            cleanup.append(worker.disarm)
            continuation_kw={}
            if type(admission) is ContinuationAdmission:
                require(authority.sends,'continuation_native_sender_required')
                record=ContinuationRecord(continuation_canonical(authority.plan['boot_continuation']))
                continuation_kw=dict(continuation=record,continuation_owner=continuation_native_owner(owner,transport,record))
            worker.arm(journal=journal, profile=profile, context_digest=authority.grant.digest,
                       authorize=authorize, authority_deadline=min(authority.deadlines.application_deadline_monotonic, window.deadline_us / 1000000),**continuation_kw)
        else:
            worker = hat_cls(transport, journal=journal, profile=profile,
                context_digest=authority.grant.digest, authorize=authorize,
                authority_deadline=min(authority.deadlines.application_deadline_monotonic, window.deadline_us / 1000000),
                antenna_confirmed=plan['antenna_confirmed'],
                **({'receive_reasons': True} if receive_reasons else {}),
                **({'receive_timeline': True} if receive_timeline else {}),
                **({'checked_rearm': True} if checked_rearm else {}))
            cleanup.append(worker.disarm)
        # Start coverage after worker setup, before session construction.
        for diagnostic_owner in (window, owner, authority, worker):
            diagnostic_bindings.bind(diagnostic_owner)
        session = factory(authority, worker, journal,
            SessionCipher(authority.grant, authority.local_peer, store, turn_end=turn_end))
        cleanup.append(session.close)
        if payload is not None:
            session.send(payload)
        def wait_for_work(timeout):
            wait = getattr(worker, 'wait_for_activity', None)
            if wait is not None and wait(timeout) is not None:
                return
            with phase(timing, Phase.HOST_LOOP_SLEEP):
                time.sleep(timeout)

        endpoint = session.endpoint
        queued = bool(getattr(endpoint, 'data_burst', False))
        run_host_pump(session.step, check=window.check, wait=wait_for_work,
            clock_us=lambda: clock()[1],
            deadline_us=min(window.deadline_us,
                math.floor(authority.deadlines.application_deadline_monotonic * 1_000_000)),
            progress=(lambda: endpoint.counts['tx_QUEUED']) if queued else None,
            can_repump=(lambda: worker.has_capacity and clock()[1] >= endpoint.next_send_us)
                if queued else None)
        window.check()
        result = {'chunk': args.chunk, 'sender_peer_receipt': authority.sends,
                  'receiver_chunk_verified': not authority.sends,
                  'whole_file_verified': False, 'attempt_journal': journal.snapshot(),
                  'operation_limits': dict(attempts=limits.attempts,
                                          estimated_airtime_us=limits.estimated_airtime_us)}
        if session.endpoint.receipt_confirmation_enabled:
            result['receipt_confirmation'] = session.endpoint.receipt_confirmation_snapshot()
    except BaseException as error:
        errors.append(error)
    finally:
        for close in reversed(cleanup):
            try:
                close()
            except BaseException as error:
                errors.append(error)
        if hardware is not None:
            try:
                hardware.release(not errors)
            except BaseException as error:
                errors.append(error)
        diagnostic_bindings.restore(suppress_cancellation=bool(errors))
    receive_snapshot = (worker.receive_reason_snapshot()
                        if receive_reasons and worker is not None else None)
    timeline_snapshot = (worker.receive_timeline_snapshot()
                         if receive_timeline and worker is not None else None)
    if timeline_snapshot is not None:
        timeline_snapshot = {k: v for k, v in timeline_snapshot.items() if k != 'rows'}
        timeline_snapshot['rows_in_flow_snapshot'] = True
    if errors:
        failure = BaseExceptionGroup('File transfer or cleanup failed; retain all run state', errors)
        if timeline_snapshot is not None:
            failure.hat_receive_timeline = timeline_snapshot
        if receive_snapshot is not None:
            failure.hat_receive_reasons = receive_snapshot
        if authority_timing is not None:
            try:
                failure.authority_phase_timings = authority_timing.snapshot()
                if diagnostic_bindings.failed:
                    failure.authority_phase_timings_unavailable = True
            except BaseException:
                failure.authority_phase_timings_unavailable = True
        if timing is not None:
            try:
                failure.host_phase_timings = timing.snapshot()
            except BaseException:
                # Optional diagnostics cannot replace the original failures.
                failure.host_phase_timings_unavailable = True
        raise failure
    if authority_timing is not None:
        try:
            result['authority_phase_timings'] = authority_timing.snapshot()
            if diagnostic_bindings.failed:
                result['authority_phase_timings_unavailable'] = True
        except Exception:
            result['authority_phase_timings_unavailable'] = True
    if timing is not None:
        try:
            result['host_phase_timings'] = timing.snapshot()
        except Exception:
            result['host_phase_timings_unavailable'] = True
    if timeline_snapshot is not None:
        result['hat_receive_timeline'] = timeline_snapshot
    if receive_snapshot is not None:
        result['hat_receive_reasons'] = receive_snapshot
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('manifest', help='describe a local file; no hardware')
    create.add_argument('input', type=Path)
    compact = commands.add_parser('firmware-identity',
        help='write compact identity from a pinned SOURCE.json; no hardware')
    compact.add_argument('--output', required=True, type=Path)
    assemble = commands.add_parser('assemble', help='verify and publish all chunks; no hardware')
    inspect = commands.add_parser('inspect', help='read HELLO/capabilities/initial STATUS after boot; no ARM or TX')
    run = commands.add_parser('transfer', help='consume one preapproved grant; arms radio and transmits DATA or ACK')
    for sub in (assemble, run):
        sub.add_argument('--manifest', required=True, type=Path)
        sub.add_argument('--manifest-sha256', required=True)
        sub.add_argument('--chunks', required=True, type=Path)
    assemble.add_argument('--output', required=True, type=Path)
    run.add_argument('--chunk', required=True, type=int)
    run.add_argument('--grant-directory', required=True, type=Path)
    run.add_argument('--grant-sha256', required=True)
    run.add_argument('--file-expires-epoch-us', required=True, type=int)
    run.add_argument('--file-issued-epoch-us', required=True, type=int)
    run.add_argument('--boot-continuation',action='store_true',help='Explicit application-approved same-boot cumulative extension')
    run.add_argument('--boot-continuation-approval',type=Path)
    run.add_argument('--boot-continuation-approval-sha256')
    run.add_argument('--admission', required=True, type=Path)
    run.add_argument('--admission-sha256', required=True)
    add_operation_limit_arguments(run)
    add_host_timing_argument(run)
    run.add_argument('--receiver-ack-quiet-us', type=int, choices=(150000,),
        help='opt in to 150ms receiver ACK quiet coalescing for SF5 train24')
    run.add_argument('--pace-selective-repeats', action='store_true',
        help='require confirmation; pace repeated early repairs by the accepted flight RTO')
    run.add_argument('--event-complete-inventory', action='store_true',
        help='opt in to fresh inotify inventory proof on bound tmpfs/devtmpfs directories')
    run.add_argument('--confirm-receipt', action='store_true',
        help='opt in on both peers to authenticated receipt confirmation inside the original file window')
    for sub in (run, inspect, compact):
        sub.add_argument('--firmware-source', required=True, type=Path)
        sub.add_argument('--firmware-source-sha256', required=True)
    inspect.add_argument('--device', type=Path, required=True)
    inspect.add_argument('--usb-serial', required=True)
    inspect.add_argument('--modem', choices=tuple(MODEMS), default='gfsk250')
    run.add_argument('--unit', required=True)
    run.add_argument('--interface', choices=('hat', 'usb'), required=True)
    run.add_argument('--device', type=Path)
    run.add_argument('--usb-serial')
    run.add_argument('--input', type=Path, help='sender only; receiver omits it')
    for sub in (create, run, assemble):
        sizes = sub.add_mutually_exclusive_group()
        sizes.add_argument('--file64', action='store_true', help='explicit admitted singleton64KiB file format')
        sizes.add_argument('--file48', action='store_true', help='explicit admitted singleton48KiB file format')
    args = parser.parse_args()
    if args.command == 'manifest':
        value = manifest(read_file(args.input, MAX_FILE_BYTES), file64=args.file64, file48=args.file48)
    elif args.command == 'firmware-identity':
        value = compact_firmware_identity(args)
    elif args.command == 'assemble':
        file = load_manifest(args.manifest, args.manifest_sha256, file64=getattr(args, 'file64', False), file48=getattr(args, 'file48', False))
        data = file_cache(file_mode(file64=args.file64, file48=args.file48))(args.chunks).assemble(file['chunks'])
        require(len(data) == file['bytes'], 'example_assembled_size_mismatch')
        publish(args.output, data)
        value = {'whole_file_verified': True, 'bytes': len(data), 'sha256': sha(data)}
    elif args.command == 'inspect':
        value = inspect_usb(args)
    else:
        require(args.interface != 'usb' or (args.device is not None and args.usb_serial),
                'example_usb_identity_required')
        value = transfer_chunk(args)
    print(json.dumps(value, sort_keys=True))


if __name__ == '__main__':
    main()
