# Shipping Meshticulum and Lantern

The project is out of open-ended alpha exploration. From December onward,
changes must close a concrete shipping gate or fix a demonstrated release
blocker.

## Release position

The current published release is **Meshticulum 1.0.0b2**
(`v1.0.0-beta.2`). It provides a real direct two-radio deployment with Linux
IPv4/IPv6 TUN routing, dynamic learned routes, kernel route installation, ping
diagnostics, TCP/HTTP traffic and clean teardown over authenticated LoRa. The
[direct deployment runbook](BETA2_DEPLOYMENT.md) is the supported operator
path. Physical A-B-C forwarding is not part of the beta.2 claim.

The unreleased **Meshticulum 1.0.0b3** source candidate adds the multi-peer
shared-radio relay runtime, owner-private peer manifests, withdrawal/reconnect handling and
mixed-link path-MTU propagation needed for physical A-B-C work. It is not the
current package release. Publication requires three reachable nodes, working
management access to the third node, physical
bidirectional forwarding and retained application evidence through the complete
route. Synthetic endpoint records do not close that gate.

The January Lantern target is a product deadline, not a reason to relabel
source controls as physical acceptance. Meshticulum is ready to freeze only
when both endpoints prove the exact candidate on supported hardware and the
release artifact set is reproducible.

The beta.1 release gates retained below document the direct transport and
application-fabric work that beta.2 builds on. Where a later beta.2 or beta.3
record supersedes their current-status wording, the later record controls.

## January critical path

### 1. Freeze the transport API — complete

- MTP1 request and response wire format.
- `MessageClient`, `MessageServer` and sequential `MessageSession`.
- MFP1 named services, multiplexed ordered channels, receive windows,
  half-close and reset.
- Bounded message count, size, total bytes, frames and original expiry.
- One radio worker and replay/attempt state across both directions.
- No transparent IP, kernel socket, concurrent radio transmission or discovery
  claim in beta.1.

### 2. Prove one real message exchange — direct A/B passed; wider hardware open

Run the exact beta source on two supported endpoints. The minimum accepted
campaign is:

1. Heltec V4 USB to Heltec V4 USB, one named-service connection with ordered
   DATA and clean FIN.
2. Orange Pi 5 Plus SX1262 HAT to Heltec V4, one named-service connection.
3. Retain exact endpoint firmware identities, service/channel IDs,
   request/response hashes, fabric snapshots, attempt journals, delivery
   receipts, deadline and cleanup evidence.
4. Run one loss/retry case and one expired/revoked refusal.
5. Prove both radios disarm and all owned descriptors close.

A source-model test, a single authenticated ACK or a carrier success string is
not physical acceptance.

Use the [fabric hardware acceptance procedure](TRANSPORT_ACCEPTANCE.md) and
retain the verifier receipt with both endpoint records.

Beta.2 has since passed the retained direct A/B routed-IP path. The SX1262 HAT
and three-node physical routes remain separate requirements; see
[the current multi-hop release gate](#7-physical-multi-hop-routing--next-release-blocker).

### 3. Provisioning and recovery — release blocker

Provide a documented operator flow that:

- generates fresh peer/session IDs and pairwise secrets;
- writes owner-private `0700` grant directories and `0600` files;
- refuses reuse and never prints the secret;
- records firmware identity, admission policy and host boot;
- supports revocation and recovery from `UNKNOWN`;
- explains update and rollback without claiming live-service safety.

The source candidate now includes the create-only
[transport provisioning tool](TRANSPORT_PROVISIONING.md), paired endpoint
layout, exact grant hashes, hidden secret generation, durable revocation and
create-only publishing. It still needs an end-to-end operator rehearsal on the
supported hardware before this gate closes.

### 4. Release artifacts — release blocker

Run the manual **Release candidate** workflow or:

```sh
python -m pip install '.[dev]' build
python tools/build_release.py --output release-candidate
```

The builder requires a clean source commit, runs the source suite and release
checks, creates a wheel and normalized source archive, validates package
boundaries, and writes `RELEASE_MANIFEST.json` plus `SHA256SUMS`.

The source archive includes the radio firmware source and pinned build recipe.
The beta distribution does not include prebuilt MCU binaries unless their
source/object/relink/notice review is completed separately.

### 5. Clean installation — release blocker

Install the exact wheel in a fresh Python 3.11 and 3.12 environment, verify:

```sh
python -I -c "from importlib.metadata import version; import meshticulum; print(version('meshticulum')); print(meshticulum.__file__)"
python examples/message_service_loopback.py
python -I -c "from meshticulum.fabric import FabricClient, FabricServer, FabricService; print('fabric imports ok')"
```

Then confirm the installed package does not import Lantern or the SAGE SDK.

### 6. Documentation and go/no-go

The public quickstart must get a new user from a supported radio and approved
grant files to one named-service connection without reading internal
qualification history. Retain a compatibility table and an explicit unsupported
list.

The January go/no-go review requires:

- physical A/B message evidence on the exact candidate;
- clean installed-wheel evidence;
- reproducible wheel/source hashes;
- firmware inputs and notices;
- provisioning, revocation and rollback runbooks;
- no unresolved P0 transport defect;
- owner approval for the tag and release publication.

Use the [beta.1 release notes](BETA1_RELEASE_NOTES.md) for public copy and the
[publication handoff](BETA1_PUBLICATION.md) for the exact tag, draft release,
checksum and owner-approval sequence.

### 7. Physical multi-hop routing — next release blocker

Prove the beta.3 relay on three reachable nodes using either one shared radio
or multiple independent radios on the relay:

- authenticated IPv4 and IPv6 forwarding in both directions;
- kernel ping, TCP, messaging and HTTP through the complete route;
- sustained loss, link withdrawal, restart and reconnect recovery;
- mixed 1280-1500 byte paths, oversize refusal and ICMP PMTU behavior;
- exact endpoint source/firmware identities, retained attempt debt and clean
  radio/TUN/descriptor closure;
- reproducible wheel, source archive and acceptance record before a beta.3 tag.

The physical topology cannot be replaced by the loopback source harness or the
three-record consistency verifier. See
[Beta.3 shared-radio relay](BETA3_MULTI_RADIO.md).

## Stop doing

- Do not expand the transport API merely because another abstraction is
  interesting.
- Do not call alpha experiments “shipping” features.
- Do not infer field readiness from near-bench or source-model results.
- Do not bundle unreviewed prebuilt firmware.
- Do not tag or publish from a dirty or unreproducible tree.
- Do not make a Lantern January date override an unmet transport gate.

## Allowed beta.1 work

- Physical validation fixes with an exact failing reproduction.
- Provisioning and recovery tooling.
- Supported-board integration.
- Installation, upgrade, rollback and diagnostics.
- Release automation, checksums, manifests and documentation.
- Security review of the transport-session authority.

Anything else waits until after the shipping candidate is qualified.
