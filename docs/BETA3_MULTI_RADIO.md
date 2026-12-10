# Beta.3 shared-radio mesh relay

Beta.2 proved direct routed IPv4/IPv6 over one authenticated A-B radio link.
Beta.3 adds the relay runtime needed for a physical A-B-C path: one Meshticulum
node can now forward packets and route advertisements between multiple admitted
radio peers.

## One radio, multiple authenticated peers

A relay does not require two physical radios. The radio is half-duplex, so a
shared-radio relay time-shares its one radio between authenticated neighbours:
the host keeps a separate authority, journal and replay store for each pairwise
session, and the shared worker switches transmit context between links. Incoming
frames are demultiplexed by their pairwise session ID before any session-specific
authentication or replay state runs.

This is time-division sharing, not simultaneous radio operation. Two sessions
cannot transmit at once, and every peer consumes the same half-duplex airtime.
The relay therefore trades aggregate concurrency for shared deployment: packets
remain separately authenticated and replay-protected, but added peers can
increase latency and queueing pressure.

The source candidate still supports manifests with independent radio devices
when that hardware is available, but one shared USB radio is the intended
single-radio mesh path. Units A and B currently expose one radio each; Unit C is
still not reachable for management. Physical time-sharing has not yet passed
acceptance. The missing physical node remains the hardware gate, not a second
radio on B.

## Multi-peer runtime

`MeshRouteRuntime` coordinates:

- any number of registered `FabricPacketLink` peers, up to the radio manifest
  bound;
- one packet router and one dynamic FIB for the node;
- split-horizon MRTA advertisements independently for each peer;
- learned-prefix expiry and withdrawal;
- MRTA v2 path-MTU propagation, clamped to the minimum MTU of every traversed
  link;
- bounded ICMPv4 Fragmentation Needed and ICMPv6 Packet Too Big responses for
  oversized forwarded traffic, with per-source rate limiting and a bounded
  quote of the invoking packet;
- Linux kernel route synchronization for the selected learned prefixes;
- link removal when a fabric channel closes, including withdrawal of routes
  learned through that link.

The live entry point is `examples/ip_radio_multi_service.py`. It consumes one
owner-private JSON manifest describing each radio, grant, admission and
firmware identity.

## Relay manifest

Start from
[`examples/beta3/peers-relay-b.example.json`](../examples/beta3/peers-relay-b.example.json).
Replace every path and digest. For a single-radio relay, both peers use the same
USB device and serial identity; for an optional multi-radio relay, use distinct
radio identities. All peers sharing one radio must also use the same firmware
and radio profile.

Each peer may declare `mtu` from 1280 through 1500. The default is 1500.
Advertised leaf routes are clamped at each relay hop, and the selected path
MTU is installed with the Linux route so local PMTU behavior sees the narrower
link before sending. The example deliberately uses a 1500-byte A-B link and a
1280-byte B-C link.

If a peer still sends a forwarded packet above the next-hop MTU, the relay
drops it before transmit and returns the appropriate bounded ICMP MTU error to
that peer when a local source address and return route are configured. This
lets Linux perform normal PMTU recovery instead of black-holing an oversized
flow. The router emits at most one error per source in 100 ms by default,
refuses errors for multicast, unspecified or ICMP-error traffic, and never
generates a self-directed error for a locally originated oversize packet.

The manifest digest is an explicit input:

```sh
chmod 600 peers-relay-b.json
sha256sum peers-relay-b.json
```

Use the node config in
[`examples/beta3/relay-b.json`](../examples/beta3/relay-b.json) as the shape for
the relay. The relay keeps no static route to either leaf; it learns both leaf
prefixes from MRTA.

The checked-in leaf shapes
[`node-a.example.json`](../examples/beta3/node-a.example.json) and
[`node-c.example.json`](../examples/beta3/node-c.example.json) carry normal
leaf addresses plus separate PMTU-probe addresses. The probe addresses have an
operator-pinned 1500-byte route to the opposite leaf, while the normal leaf
addresses remain dynamic. Replace every example node ID, link ID, next hop and
address before use.

## Physical run

Start the relay first:

```sh
sudo env PYTHONPATH=src:examples "$BETA3_ROOT/venv/bin/python" \
  examples/ip_radio_multi_service.py \
  --config /secure/mesh/b/relay-b.json \
  --peers-manifest /secure/mesh/b/peers-relay-b.json \
  --peers-manifest-sha256 "$PEERS_SHA256" \
  --tun-name mtc0 --configure-tun --mtu 1500 \
  --dynamic-routes --install-learned-routes \
  --duration-seconds 120 \
  > /secure/mesh/evidence/relay-b.json
```

Start A and C with the beta.2 single-peer service, each with no static route to
the opposite leaf:

```sh
sudo env PYTHONPATH=src:examples "$BETA3_ROOT/venv/bin/python" \
  examples/ip_radio_service.py \
  --config /secure/mesh/a/node-a.json \
  --tun-name mtc0 --configure-tun --mtu 1500 \
  --link-id a-b --dynamic-routes --install-learned-routes \
  --duration-seconds 120 \
  ... the A grant/admission/firmware/USB arguments ...
```

Use the corresponding C arguments and `--link-id c-b`. Once A and C each learn
the opposite leaf prefix, run the kernel ping controls:

```sh
ping -c 5 "$NODE_C_IPV4"
ping -6 -c 5 "$NODE_C_IPV6"
```

### Application services and probe

Run the bounded test services on A and C while the radio services remain live:

```sh
sudo env PYTHONPATH=src:examples "$BETA3_ROOT/venv/bin/python" \
  examples/ip_radio_service.py ... &

sudo "$BETA3_ROOT/venv/bin/meshticulum-mesh-app" serve \
  --unit unit-a \
  --bind 10.44.0.1 --bind fd44::a \
  --duration-seconds 300 \
  --output /secure/mesh/evidence/a-app-server.json &

sudo "$BETA3_ROOT/venv/bin/meshticulum-mesh-app" serve \
  --unit unit-c \
  --bind 10.44.0.3 --bind fd44::c \
  --duration-seconds 300 \
  --output /secure/mesh/evidence/c-app-server.json &
```

Run one probe from each leaf. The selected source and destination addresses are
the normal dynamic leaf addresses, not the pinned PMTU-probe addresses:

```sh
sudo "$BETA3_ROOT/venv/bin/meshticulum-mesh-app" probe \
  --unit unit-a --peer-unit unit-c \
  --source-ipv4 10.44.0.1 --source-ipv6 fd44::a \
  --destination-ipv4 10.44.0.3 --destination-ipv6 fd44::c \
  --output /secure/mesh/evidence/a-to-c-app.json

sudo "$BETA3_ROOT/venv/bin/meshticulum-mesh-app" probe \
  --unit unit-c --peer-unit unit-a \
  --source-ipv4 10.44.0.3 --source-ipv6 fd44::c \
  --destination-ipv4 10.44.0.1 --destination-ipv6 fd44::a \
  --output /secure/mesh/evidence/c-to-a-app.json
```

Each probe performs two kernel pings, a TCP echo, a bounded HTTP GET and a
nonce-correlated message request/reply for both IPv4 and IPv6. The command only
runs after the TUN route is usable; its output is application-path evidence,
not proof by itself that radio carried the packets.

### PMTU probes

The A-B link is 1500 bytes and the relay's B-C link is 1280 bytes in the
checked-in shape. With the two leaves running the pinned PMTU-probe routes,
send one deliberately oversized request from each leaf to the other:

```sh
# A -> C, then C -> A
ping -M do -c 1 -s 1253 10.45.0.3
ping -6 -M do -c 1 -s 1233 fd45::c

ping -M do -c 1 -s 1253 10.45.0.1
ping -6 -M do -c 1 -s 1233 fd45::a
```

The first probe in each direction should fail above the 1280-byte relay path,
while the relay records a bounded ICMPv4 Fragmentation Needed or ICMPv6 Packet
Too Big response back to the originating PMTU-probe address. A subsequent
normal-size connection should remain usable. Retain the kernel output, relay
record and PMTU cache or socket behavior as part of the acceptance evidence.

## Verify the three records

```sh
python tools/verify_mesh_radio_acceptance.py \
  /secure/mesh/evidence/a.json \
  /secure/mesh/evidence/relay-b.json \
  /secure/mesh/evidence/c.json \
  --left-application /secure/mesh/evidence/a-to-c-app.json \
  --right-application /secure/mesh/evidence/c-to-a-app.json \
  --source-commit "$MESHTICULUM_COMMIT" \
  --output /secure/mesh/evidence/acceptance.json
```

The verifier requires three distinct units, IPv4 and IPv6 leaf addresses,
distinct 1500/1280 link MTUs, dynamic learned prefixes in both directions,
kernel route MTUs matching the relay path, PMTU errors from each leaf in both
families, successful bidirectional ping/TCP/HTTP/message probes in both
families, direct-link packet counters, relay forwarding and clean closure. A
`shared_usb` record must also show the same hashed USB identity for both
authenticated peers; `independent_usb` must show two distinct identities. It is
a local consistency check; it does not independently prove that the paths used
RF rather than a test adapter.

## Source-only reproduction before hardware

```sh
PYTHONPATH=src:examples python examples/mesh_runtime_loopback.py
```

The demo builds a dynamic A-B-C topology, performs IPv4 and IPv6 echo
request/reply exchanges through B, removes B-C, verifies withdrawal, reconnects
with new link IDs, verifies route restoration and reports a 1280-byte path MTU
for both families. The routing controls separately verify bounded ICMPv4 and
ICMPv6 MTU errors, ingress-link enforcement and per-source rate limiting.

The retained source preflight and exact current hardware audit are in
[`BETA3_SOURCE_PREFLIGHT.json`](../provenance/BETA3_SOURCE_PREFLIGHT.json).

## Still required for beta.3 acceptance

- physical three-radio A-B-C forwarding over authenticated LoRa;
- A→C and C→A IPv4 and IPv6 kernel ping;
- retained bidirectional TCP, messaging and HTTP probe evidence through the
  complete route;
- physical link loss, route withdrawal, restart and recovery;
- sustained packet-loss behavior;
- physical ICMP PMTU error delivery, Linux PMTU recovery and TCP MSS behavior
  for mixed-MTU paths, plus fragmentation/reassembly where required;
- exact endpoint firmware, attempt debt and teardown records;
- reproducible release artifacts and an acceptance receipt.

Passing the source runtime or three synthetic endpoint records does not close
the physical gate.
