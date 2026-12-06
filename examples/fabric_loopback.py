#!/usr/bin/env python3
"""Exercise MFP1 named-service channels without opening a radio or socket."""

import hashlib
import json
import time
from types import SimpleNamespace

from meshticulum.fabric import FabricClient, FabricServer, FabricService
from meshticulum.transport import Message


class Clock:
    def __init__(self):
        self.epoch_us = time.time_ns() // 1000
        self.monotonic_us = time.monotonic_ns() // 1000

    def __call__(self):
        return self.epoch_us, self.monotonic_us

    def advance(self, microseconds):
        self.epoch_us += microseconds
        self.monotonic_us += microseconds


class LoopbackSession:
    """Small synchronous session implementing the fabric's carrier contract."""

    def __init__(self, *, initiator, clock):
        self.initiator = initiator
        self.clock = clock
        self.authority = SimpleNamespace(
            transport={"max_message_bytes": 4096}
        )
        self.peer = None
        self.state = "idle"
        self.sequence = 1
        self.result = None
        self._request = None
        self._handler = None

    def request(self, body, *, content_type):
        assert self.initiator and self.state in ("idle", "complete")
        self._request = Message.request(body, content_type=content_type)
        self.state = "requesting"

    def serve(self, handler):
        assert not self.initiator and self.state in ("idle", "complete")
        self._handler = handler
        self.state = "waiting"

    def step(self):
        if self.initiator and self.state == "requesting":
            return False
        if not self.initiator and self.state == "waiting" and self.peer._request is not None:
            response = self._handler(self.peer._request)
            self.peer.result = SimpleNamespace(
                message=Message.response(
                    self.peer._request,
                    response[1],
                    content_type=response[0],
                )
            )
            self.peer._request = None
            self.state = self.peer.state = "complete"
            self.sequence += 1
            return True
        return False

    def snapshot(self):
        return {
            "initiator": self.initiator,
            "state": self.state,
            "sequence": self.sequence,
        }


def drive(clock, client, server, predicate):
    for _ in range(20_000):
        client.step()
        server.step()
        clock.advance(50_000)
        if predicate():
            return
    raise RuntimeError("fabric loopback did not complete")


def main():
    clock = Clock()
    initiator = LoopbackSession(initiator=True, clock=clock)
    responder = LoopbackSession(initiator=False, clock=clock)
    initiator.peer, responder.peer = responder, initiator
    client = FabricClient(initiator, max_frame_bytes=256)
    server = FabricServer(responder, max_frame_bytes=256)
    server.listen(
        "echo",
        FabricService(
            on_data=lambda channel, data: channel.send(data),
            on_fin=lambda channel: channel.finish(),
        ),
    )

    first = client.connect("echo", content_type="application/json")
    second = client.connect("echo", content_type="application/octet-stream")
    drive(clock, client, server, lambda: first.ready and second.ready)

    first_request = b'{"station":"EHN-DEMO-01","state":"ready"}'
    first.send(first_request)
    second.send(bytes(range(64)))
    first.finish()
    second.finish()
    drive(clock, client, server, lambda: first.closed and second.closed)

    print(json.dumps({
        "service": "echo",
        "channels": [
            {
                "channel_id": first.channel_id,
                "request_bytes": len(first_request),
                "response": json.loads(first.recv()),
            },
            {
                "channel_id": second.channel_id,
                "request_bytes": 64,
                "response_sha256": hashlib.sha256(second.recv()).hexdigest(),
            },
        ],
    }, sort_keys=True))


if __name__ == "__main__":
    main()
