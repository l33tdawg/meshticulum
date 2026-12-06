# Meshticulum 1.0.0-beta.1

Meshticulum beta.1 is the first application-facing transport release for the
January Lantern deployment target.

The release keeps the existing bounded, authenticated radio flow and adds:

- MTP1 binary request/response messages;
- a carrier-neutral Python client and server API;
- sequential duplex application sessions over approved radio grants;
- explicit message-count, message-size, total-byte, frame and expiry budgets;
- one radio worker and replay/attempt state shared across both directions;
- a create-only paired-endpoint provisioning command;
- read-only grant inspection and durable revocation;
- a hardware-result verifier for the two endpoint records.

## Install

Python 3.11 or later:

```sh
python -m venv .venv
.venv/bin/python -m pip install meshticulum-1.0.0b1-py3-none-any.whl
```

Verify:

```sh
python -I -c "from importlib.metadata import version; import meshticulum; print(version('meshticulum')); print(meshticulum.__file__)"
```

The source archive includes the examples, radio firmware source and pinned
build recipe. Alpha.6 r2 separately publishes one experimental Heltec V4
sender image and its rollback, but beta.1 does not claim a matched
two-endpoint firmware bundle or include the exact Alpha.6 receiver image.

## First application

The generic API accepts a bounded exchange callable:

```python
from meshticulum.transport import MessageClient

response = MessageClient(exchange).request(
    request_bytes,
    content_type="application/json",
    deadline=monotonic_deadline,
)
```

For radio, use `MessageSession` with an approved
`meshticulum.transport-session.v1` grant. Create paired endpoint grants with:

```sh
meshticulum-transport-provision create --help
```

See the [transport guide](BETA1_TRANSPORT.md),
[provisioning guide](TRANSPORT_PROVISIONING.md) and
[hardware acceptance procedure](TRANSPORT_ACCEPTANCE.md). The
[two-node deployment runbook](BETA1_DEPLOYMENT.md) consolidates installation,
firmware identity, provisioning, message exchange and acceptance.

## Current boundaries

Beta.1 is message-oriented. It is not yet a general byte-stream TCP socket and
does not provide concurrent streams, half-close, autonomous discovery,
multi-hop routing or MeshCore/Reticulum wire compatibility.

The native RF transport remains mandatory and encrypted. MTP1 adds message
identity and correlation, not a second end-to-end application encryption
layer. Applications requiring relay-safe content confidentiality must use an
appropriate private envelope above MTP1.

Raspberry Pi/E22 support remains an unsupported port until an exact board
profile, wiring/overlay, driver and physical acceptance are complete.

## Release status

Publication remains blocked until two supported endpoint records pass the
hardware acceptance verifier and the owner approves the exact tagged source
and artifact hashes.
