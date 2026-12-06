# Beta.1 application transport

Beta.1 adds a public request/reply transport and the MFP1 connection fabric
above the unchanged MT05 reliable flow. The goal is to let an application
exchange useful messages and run named, multiplexed service channels without
reimplementing radio framing, ACK/selective-ACK recovery, replay protection or
attempt accounting.

This is an integration candidate, not a claim that every prerequisite for a
tagged release or physical product acceptance has closed.

For the complete two-node operator path, use the
[beta.1 deployment runbook](BETA1_DEPLOYMENT.md).

## What the transport provides

- A strict binary MTP1 message frame with bounded body and content-type bytes.
- Request/response correlation through message IDs.
- Sequential request/reply exchanges over one provisioned radio session.
- Fresh flow IDs for each direction:
  - request: `2 * exchange_sequence - 1`
  - response: `2 * exchange_sequence`
- The frozen MT05 flow for fragmentation, cumulative and selective ACK,
  receiver credit, retries and bounded failure.
- Mandatory ChaCha20-Poly1305 link protection, durable nonce/replay state and
  the existing attempt/airtime journal.
- Explicit message, flow, total-byte, frame and original-time limits.
- One exclusively owned worker across both directions of a session.

The [MFP1 connection fabric](FABRIC.md) adds named services, multiplexed
ordered byte channels, receive windows, half-close and reset over that same
session. Applications can build messaging or HTTP/1.x-style services on the
channel API. The channels still advance through one sequential radio exchange
at a time.

The firmware protocol and radio waveform do not change for this layer. Beta.1
packages the existing radio source and build recipe with a host API that can
use it.

## Application API

Run the offline example first:

```sh
python examples/message_service_loopback.py
```

It exercises message identity, correlation, content type and handler output
without importing a radio driver or opening a device.

The carrier-neutral API accepts any caller-supplied exchange implementing:

```python
exchange(request_bytes, response_limit, deadline) -> response_bytes
```

```python
from meshticulum.transport import MessageClient, MessageServer

client = MessageClient(exchange)
response = client.request(
    b'{"station_id":"EHN-DEMO-01"}',
    content_type="application/json",
    deadline=monotonic_deadline,
)
print(response.body)

server = MessageServer()
reply = server.handle(
    raw_request,
    lambda request: ("application/json", b'{"state":"operational"}'),
    deadline=monotonic_deadline,
)
```

The exchange is responsible for authenticated carrier delivery. The client and
server wrappers never create authority, open a device, enroll a peer or infer
that a carrier write is a peer receipt.

## Radio session API

`MessageSession` composes the same message contract over one approved
`meshticulum.transport-session.v1` grant:

```python
session = MessageSession(authority, worker, cipher, journal, clock=clock)

# Initiating endpoint
session.request(request_body, content_type="application/json")
while not session.step():
    wait_for_radio_or_scheduler()
response = session.result.message
```

```python
# Responding endpoint
session.serve(lambda request: ("application/json", response_body))
while not session.step():
    wait_for_radio_or_scheduler()
```

Both endpoints advance their local session state. A completed exchange
increments the sequence, so another `request()`/`serve()` pair uses the next
two admitted flow IDs. Only one exchange is active at a time in beta.1.

## Connection and service fabric

`FabricClient` and `FabricServer` turn repeated MTP1 exchanges into a
connection-oriented application API:

```python
from meshticulum.fabric import FabricClient

client = FabricClient(session)
channel = client.connect("message-inbox", content_type="application/json")

while not channel.ready:
    client.step()

channel.send(message_bytes)
channel.finish()
while not channel.closed:
    client.step()
response = channel.recv()
```

The server registers a named service and receives channel callbacks. Multiple
connections are interleaved round-robin over the same session and worker.
Each channel has independent sequence and byte-offset state, bounded send and
receive buffers, an advertised receive window, DATA, FIN and RESET controls,
and a finite mapping to the parent grant.

See [Meshticulum Fabric Protocol](FABRIC.md) and the machine-readable
[`fabric/SPEC.json`](../src/meshticulum/fabric/SPEC.json) for exact semantics.

## Session grant

An operator provisions the same session policy on both endpoints. The local
`unit` and `local_peer` values differ; the peer IDs, session nonce, expiry,
profile, radio admission and transport policy must agree.

```json
{
  "schema": "meshticulum.transport-session.v1",
  "unit": "unit-a",
  "host_boot_id": "UUID-FROM-THE-HOST",
  "local_peer": {
    "chain_id": "ehn-private",
    "agent_id": "64-lowercase-hex-characters"
  },
  "initiator": {
    "chain_id": "ehn-private",
    "agent_id": "64-lowercase-hex-characters"
  },
  "responder": {
    "chain_id": "ehn-private",
    "agent_id": "64-lowercase-hex-characters"
  },
  "session_id": "32-lowercase-hex-characters",
  "generation": "32-lowercase-hex-characters",
  "issued_epoch_us": 0,
  "expires_epoch_us": 0,
  "profile": {},
  "country": "MY",
  "antenna_confirmed": true,
  "max_frames": 512,
  "transport": {
    "protocol": "MTP1",
    "max_message_bytes": 4096,
    "max_messages": 8,
    "max_total_bytes": 32768
  }
}
```

The `profile` field uses the selected active radio profile representation.
Grants, session secrets, firmware identity and radio admission remain
operator-managed. Do not place the shared secret in a plan or repository.

`max_message_bytes` must be at least 208 bytes, matching one authenticated
inner flow frame, and may not exceed 16,384 bytes.

The complete machine-readable contract is
[`src/meshticulum/transport/SPEC.json`](../src/meshticulum/transport/SPEC.json).

Use the create-only [transport provisioning tool](TRANSPORT_PROVISIONING.md) to
generate paired endpoint grant directories, verify private permissions and
retire grants without deleting audit evidence.

## Radio example

[`examples/message_service.py`](../examples/message_service.py) runs one
request/reply exchange over an approved session:

```sh
.venv/bin/python examples/message_service.py \
  --grant-directory "$GRANT_DIRECTORY" \
  --grant-sha256 "$GRANT_SHA256" \
  --admission "$ADMISSION" \
  --admission-sha256 "$ADMISSION_SHA256" \
  --firmware-source "$FIRMWARE_IDENTITY" \
  --firmware-source-sha256 "$FIRMWARE_IDENTITY_SHA256" \
  --unit unit-a --interface usb \
  --device /dev/serial/by-id/... --usb-serial "$USB_SERIAL" \
  --request request.json --response-output response.json
```

The responder uses `--response` and `--request-output` instead. Both sides are
bounded by the original grant expiry. The example opens no listener, performs
no discovery and creates no grants.

[`examples/fabric_service.py`](../examples/fabric_service.py) uses the same
shared radio lifecycle and runs one MFP1 service connection. The responder
exposes a named echo service and the initiator opens that service, sends an
ordered byte stream and receives the echoed response. `verify_fabric_acceptance.py`
checks both endpoint records.

## Security and failure boundaries

- An authenticated flow ACK means peer receipt. It does not prove application
  processing or durable publication.
- An `UNKNOWN` worker outcome fences further dispatch. It is never mapped to a
  successful response.
- A response must carry the exact request message ID in its correlation field.
- All messages and state are bounded before allocation or transmit.
- Reopening a consumed session plan, changing boot/session/profile/policy or
  restoring an older replay database is refused.
- MTP1 provides application message correlation, not a second end-to-end
  encryption envelope. The mandatory link AEAD protects each admitted hop.
  Applications that need recipient-held content protection or relay-safe
  confidentiality must use a suitable private envelope above MTP1.

## Not yet claimed

- Kernel socket compatibility, transparent IP packets, TUN, DHCP, DNS, NAT or
  internet routing.
- Concurrent radio transmissions. MFP1 multiplexes logical channels over one
  sequential session turn at a time.
- Unbounded sessions. Every fabric turn remains inside the finite grant,
  message, byte, frame, expiry and attempt limits.
- Autonomous peer discovery, route selection, relaying or Internet bridging.
- MeshCore or Reticulum wire compatibility.
- Raspberry Pi/E22 support without a pinned board profile, wiring/overlay,
  driver validation and physical qualification.
- A published beta tag, artifact manifest, signing-key ceremony or formal
  physical acceptance.

## Good beta.1 contributions

- Implement another carrier behind the same exchange contract.
- Add a bounded MTP1 request/reply client for an application such as EHN.
- Review the session grant schema and negative controls.
- Add a new Linux SX1262 board profile with exact pin, SPI, GPIO, RF-switch and
  profile evidence.
- Add state-machine fault injection for crash, lost final ACK, response
  mismatch, expiry and revocation.
- Build a provisioning tool that creates fresh grants without embedding
  secrets, credentials or private deployment state in a public repository.
