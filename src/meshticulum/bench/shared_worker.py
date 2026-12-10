"""Coordinate multiple authenticated session workers over one physical radio."""

from collections import deque
from dataclasses import dataclass
import threading
import time

from .linux_hat import HardwareError, require
from .wire import HEADER, MAGIC, VERSION


@dataclass(slots=True)
class _Session:
    proxy: "SharedSessionWorker"
    journal: object
    authorize: object
    deadline: float
    profile: object


class SharedRadioMedium:
    """Serialize one radio worker while retaining per-session authority and journals.

    A packet is admitted to a session only by its public pairwise session ID;
    the session cipher still authenticates the complete frame. A bad or unknown
    ID is never decrypted under another session.
    """

    def __init__(self, physical):
        require(
            callable(getattr(physical, "receive", None))
            and callable(getattr(physical, "transmit", None))
            and callable(getattr(physical, "arm", None))
            and callable(getattr(physical, "disarm", None)),
            "invalid_shared_radio_worker",
        )
        self.physical = physical
        self._lock = threading.RLock()
        self._sessions = {}
        self._queues = {}
        self._activated = False
        self._owner_journal = None
        self._owner_authorize = None
        self._owner_deadline = None
        self.unknown_packets = 0
        self.dropped_packets = 0

    def attach(self, *, session_id, journal, profile, authorize, deadline):
        require(
            type(session_id) is bytes
            and len(session_id) == 16
            and session_id != bytes(16),
            "invalid_shared_session_id",
        )
        require(session_id not in self._sessions, "duplicate_shared_session")
        require(callable(authorize), "invalid_shared_session_authority")
        require(type(deadline) in (int, float), "invalid_shared_session_deadline")
        proxy = SharedSessionWorker(self, session_id, journal, profile, authorize, deadline)
        self._sessions[session_id] = _Session(
            proxy,
            journal,
            authorize,
            float(deadline),
            profile,
        )
        self._queues[session_id] = deque()
        return proxy

    def activate(self, *, profile, context_digest, journal, authorize, deadline):
        """Arm the physical worker once for all attached sessions."""
        require(
            not self._activated
            and self._sessions
            and all(session.profile.encode(board_id=1) == profile.encode(board_id=1)
                    for session in self._sessions.values()),
            "shared_sessions_require_identical_profile",
        )
        require(callable(authorize), "invalid_shared_medium_authority")
        self._owner_journal = journal
        self._owner_authorize = authorize
        self._owner_deadline = max(
            float(deadline),
            *(session.deadline for session in self._sessions.values()),
        )
        self.physical.arm(
            journal=journal,
            profile=profile,
            context_digest=context_digest,
            authorize=self._any_session_live,
            authority_deadline=self._owner_deadline,
        )
        self._activated = True

    def _any_session_live(self):
        if self._owner_authorize is None or not self._owner_authorize():
            return False
        return any(
            session.authorize()
            and session.proxy.channel.monotonic() < session.deadline
            for session in self._sessions.values()
        )

    def _context(self, session):
        return (
            self.physical.journal,
            self.physical.authorize,
            self.physical.deadline,
            self.physical.profile,
        )

    def _set_context(self, session):
        self.physical.journal = session.journal
        self.physical.authorize = session.authorize
        self.physical.deadline = session.deadline
        self.physical.profile = session.profile

    def _restore_context(self, value):
        (
            self.physical.journal,
            self.physical.authorize,
            self.physical.deadline,
            self.physical.profile,
        ) = value

    @staticmethod
    def session_id(packet):
        require(type(packet) is bytes and len(packet) >= HEADER.size, "invalid_shared_packet")
        magic, version, _kind, _direction, session_id, _counter, _length = HEADER.unpack_from(packet)
        require(magic == MAGIC and version == VERSION, "unsupported_shared_packet")
        return session_id

    def _queue_or_return(self, target, item):
        timestamp, received = item
        try:
            session_id = self.session_id(received.packet)
        except (HardwareError, ValueError, TypeError):
            self.unknown_packets += 1
            return None
        if session_id == target:
            return timestamp, received
        queue = self._queues.get(session_id)
        if queue is None:
            self.unknown_packets += 1
            return None
        if len(queue) >= 32:
            self.dropped_packets += 1
            return None
        queue.append((timestamp, received))
        return None

    def receive_for(self, proxy, timeout=0.0):
        require(type(timeout) in (int, float) and 0 <= timeout <= 0.1, "invalid_shared_receive_timeout")
        with self._lock:
            queue = self._queues[proxy.session_id]
            if queue:
                return queue.popleft()
            target = self._sessions[proxy.session_id]
            started = target.proxy.channel.monotonic()
            finish = started + timeout
            while True:
                remaining = max(0.0, finish - target.proxy.channel.monotonic())
                context = self._context(target)
                try:
                    self._set_context(target)
                    item = self.physical.receive(remaining)
                finally:
                    self._restore_context(context)
                if item is None:
                    if timeout == 0 or queue:
                        return queue.popleft() if queue else None
                    if target.proxy.channel.monotonic() >= finish:
                        return None
                    continue
                result = self._queue_or_return(proxy.session_id, item)
                if result is not None:
                    return result
                if target.proxy.channel.monotonic() >= finish:
                    return None

    def transmit_for(self, proxy, packet):
        with self._lock:
            session = self._sessions[proxy.session_id]
            context = self._context(session)
            try:
                self._set_context(session)
                return self.physical.transmit(packet)
            finally:
                self._restore_context(context)

    def wait_for_activity(self, proxy, timeout):
        with self._lock:
            if self._queues[proxy.session_id]:
                return True
            wait = getattr(self.physical, "wait_for_activity", None)
            if not callable(wait):
                return None
            session = self._sessions[proxy.session_id]
            context = self._context(session)
            try:
                self._set_context(session)
                return wait(timeout)
            finally:
                self._restore_context(context)

    def has_buffered_activity(self, proxy):
        with self._lock:
            return (
                bool(self._queues[proxy.session_id])
                or bool(getattr(self.physical, "has_buffered_activity", False))
            )

    def close(self):
        if not self._activated:
            return
        context = self._context(self._sessions[next(iter(self._sessions))])
        try:
            self._set_context(self._sessions[next(iter(self._sessions))])
            self.physical.disarm()
        finally:
            self._restore_context(context)
            self._activated = False

    def snapshot(self):
        return {
            "sessions": len(self._sessions),
            "activated": self._activated,
            "unknown_packets": self.unknown_packets,
            "dropped_packets": self.dropped_packets,
            "buffered": {
                session_id.hex(): len(queue)
                for session_id, queue in self._queues.items()
            },
        }


class SharedSessionWorker:
    """Per-session view of one :class:`SharedRadioMedium`."""

    def __init__(self, medium, session_id, journal, profile, authorize, deadline):
        self.medium = medium
        self.session_id = session_id
        self.journal = journal
        self.profile = profile
        self.authorize = authorize
        self.deadline = float(deadline)

    @property
    def channel(self):
        return self.medium.physical.channel

    @property
    def fenced(self):
        return self.medium.physical.fenced

    @property
    def identity(self):
        return self.medium.physical.identity

    def transmit(self, packet):
        return self.medium.transmit_for(self, packet)

    def receive(self, timeout=0.0):
        return self.medium.receive_for(self, timeout)

    def wait_for_activity(self, timeout):
        return self.medium.wait_for_activity(self, timeout)

    @property
    def has_buffered_activity(self):
        return self.medium.has_buffered_activity(self)

    def close(self):
        self.medium.close()

    def __getattr__(self, name):
        return getattr(self.medium.physical, name)
