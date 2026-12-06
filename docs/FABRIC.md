# Meshticulum Fabric Protocol

The Meshticulum Fabric Protocol (`MFP1`) is the connection-oriented application
layer above a provisioned `MessageSession`. It provides the API shape an
application needs for messaging, request/response services and HTTP-style
protocols without exposing radio flows, retry state or cryptographic counters.

MFP1 is deliberately narrower than the Internet Protocol. It is not a TUN
device, an IP packet router, DHCP, DNS, NAT or transparent internet access. It
is an authenticated application fabric for explicitly paired nodes.

Run the no-hardware demonstration first:

```sh
PYTHONPATH=src:examples python examples/fabric_loopback.py
```

It opens two named channels over one session, sends different ordered bodies,
closes both directions and prints both responses.

## What the API provides

- named services, so applications call a service such as `http` or
  `message-inbox` instead of a numeric radio flow;
- ordered byte channels with connection IDs;
- multiple interleaved channels over one `MessageSession`;
- bounded receive windows in both directions;
- bounded idle polling, with an immediate continuation when the peer reports
  more queued data;
- separate DATA and FIN semantics for half-close;
- explicit RESET refusal;
- strict sequence, offset, size and state validation;
- the existing worker, attempt journal, replay store and original deadline
  underneath every fabric turn.

Sessions remain finite. The provisioned `max_messages`, total-byte, frame,
boot-attempt and expiry limits still apply. MFP1 does not create authority,
enroll peers or reset radio debt.

## Endpoint API

The client opens one or more named channels:

```python
from meshticulum.fabric import FabricClient

client = FabricClient(session)
http = client.connect("http", content_type="message/http")

while not http.ready:
    client.step()

http.send(http_request_bytes)
http.finish()

while not http.closed:
    client.step()

http_response_bytes = http.recv()
```

The server registers services:

```python
from meshticulum.fabric import FabricServer, FabricService

server = FabricServer(session)
server.listen(
    "http",
    FabricService(
        on_data=lambda connection, data: handle_http(connection, data),
        on_fin=lambda connection: connection.finish(),
    ),
)

while service_is_running:
    server.step()
```

`on_open` is the service-level authorization hook for the already
authenticated peer. Return `False` to send `OPEN_REFUSED`; raising also refuses
the connection without leaking the exception text.

Application callbacks run synchronously inside one bounded fabric turn. A
callback may call `connection.send()`, `connection.finish()` or
`connection.reset()`. Long application work must return or raise before the
original session deadline; it cannot renew the underlying grant.
If `on_data` is present, the bytes passed to it are considered consumed by the
service. If it is omitted, the channel retains them for `connection.recv()`.

## Connection lifecycle

```text
client connect()
    -> OPEN(service, content-type)
    -> OPEN_OK(window) or OPEN_REFUSED(reason)

OPEN
    -> DATA(sequence, offset, bytes)
    -> FIN(sequence, offset)
    -> RESET(reason)

client/server polling
    -> POLL
    -> NOOP, DATA or FIN on the same channel
```

`OPEN` creates only a local channel mapping. The peer's named service decides
whether to accept it. Service names are routing hints inside an already
authenticated pairwise grant; they are not identities or authorization.

Each direction has an independent sequence and byte offset. A duplicate,
foreign channel, out-of-order frame, offset mismatch, malformed body or
receive-window overrun fails closed.

## Flow control

Every MFP1 frame carries the sender's remaining receive window. A peer cannot
send a DATA body larger than the window advertised by the other endpoint.
Application consumption and the next fabric turn replenish the allowance.

The current implementation is intentionally modest:

- 64 channels per node process;
- 4 KiB default frame body budget, configurable up to the MTP1 message limit;
- 64 KiB maximum per-channel receive buffer;
- requests and responses advance sequentially through `MessageSession`;
- many channels can be interleaved, but only one underlying radio exchange is
  active at a time.

This is enough to build multiple messaging, file, RPC or HTTP conversations on
one authenticated peer link without a separate radio worker per service.

## Security boundary

MFP1 frames travel inside the existing authenticated radio frames. The
pairwise grant still identifies the peer, session, profile, expiry and budgets.
A service name is not a password, certificate or authorization by itself; the
server's `on_open` callback is where an application can apply a narrower
per-service policy.

The pairwise secret provides hop authentication and confidentiality. It does
not provide forward secrecy, automated enrollment or recipient-held
confidentiality across relays. Use a reviewed private envelope for those
properties.

## HTTP on top

HTTP/1.x is an application protocol and is not implemented inside MFP1. An
HTTP adapter can:

1. connect to a service such as `http`;
2. send request bytes over one ordered channel;
3. parse response headers and content length;
4. deliver the response body through the same channel.

The source test suite includes a fragmented HTTP-like request/response over a
256-byte fabric frame limit and a 4,000-byte body echoed across both directions.
That proves framing, ordered fragmentation and application adaptation, not a
general browser gateway, HTTPS, transparent routing or field-range performance.

## Qualification boundary

Source tests cover malformed frames, unknown services, multiple interleaved
channels, ordered data, fragmented HTTP-like payloads, receive windows, FIN and
RST. Physical beta acceptance must still prove the exact firmware path,
attempt accounting, bounded cleanup and endpoint disarm under a fresh finite
authorization.
