# Beta.3 multi-radio mesh relay

Beta.2 proved direct routed IPv4/IPv6 over one authenticated A-B radio link.
Beta.3 adds the relay runtime needed for a physical A-B-C path: one Meshticulum
node can now forward packets and route advertisements between multiple admitted
radio peers.

## Why the relay needs more than software

The current radio transport owns one exclusive radio/session grant at a time.
A relay with two neighbours therefore needs two independent radio devices, for
example two USB radios or one qualified HAT plus one USB radio. Beta.3 does not
pretend that one radio can run two concurrent pairwise sessions.

This is the immediate hardware gate: Units A and B currently expose one radio
each, Unit C is not reachable for management, and no third radio is attached to
the management host.

## Multi-peer runtime

`MeshRouteRuntime` coordinates:

- any number of registered `FabricPacketLink` peers, up to the radio manifest
  bound;
- one packet router and one dynamic FIB for the node;
- split-horizon MRTA advertisements independently for each peer;
- learned-prefix expiry and withdrawal;
- MRTA v2 path-MTU propagation, clamped to the minimum MTU of every traversed
  link;
- Linux kernel route synchronization for the selected learned prefixes;
- link removal when a fabric channel closes, including withdrawal of routes
  learned through that link.

The live entry point is `examples/ip_radio_multi_service.py`. It consumes one
owner-private JSON manifest describing each radio, grant, admission and
firmware identity.

## Relay manifest

Start from
[`examples/beta3/peers-relay-b.example.json`](../examples/beta3/peers-relay-b.example.json).
Replace every path, digest, device and serial. The two peers must use distinct
physical radio identities.

Each peer may declare `mtu` from 1280 through 1500. The default is 1500.
Advertised leaf routes are clamped at each relay hop, and the selected path
MTU is installed with the Linux route so local PMTU behavior sees the narrower
link before sending. The example deliberately uses a 1500-byte A-B link and a
1280-byte B-C link.

The manifest digest is an explicit input:

```sh
chmod 600 peers-relay-b.json
sha256sum peers-relay-b.json
```

Use the node config in
[`examples/beta3/relay-b.json`](../examples/beta3/relay-b.json) as the shape for
the relay. The relay keeps no static route to either leaf; it learns both leaf
prefixes from MRTA.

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
the opposite leaf prefix, run:

```sh
ping -c 5 "$NODE_C_IPV4"
ping -6 -c 5 "$NODE_C_IPV6"
```

Reverse pings, a TCP transfer, an HTTP request and a messaging exchange should
be run inside the same bounded window.

## Verify the three records

```sh
python tools/verify_mesh_radio_acceptance.py \
  /secure/mesh/evidence/a.json \
  /secure/mesh/evidence/relay-b.json \
  /secure/mesh/evidence/c.json \
  --source-commit "$MESHTICULUM_COMMIT" \
  --output /secure/mesh/evidence/acceptance.json
```

The verifier correlates both grant/session identities, direct-link packet
counters, learned prefixes, kernel-installed prefixes, relay forwarding and
clean closure. It is a local consistency check; it does not independently
prove that the paths used RF rather than a test adapter.

## Source-only reproduction before hardware

```sh
PYTHONPATH=src:examples python examples/mesh_runtime_loopback.py
```

The demo builds a dynamic A-B-C topology, performs IPv4 and IPv6 echo
request/reply exchanges through B, removes B-C, verifies withdrawal, reconnects
with new link IDs, verifies route restoration and reports a 1280-byte path MTU
for both families.

The retained source preflight and exact current hardware audit are in
[`BETA3_SOURCE_PREFLIGHT.json`](../provenance/BETA3_SOURCE_PREFLIGHT.json).

## Still required for beta.3 acceptance

- physical three-radio A-B-C forwarding over authenticated LoRa;
- A→C and C→A IPv4 and IPv6 kernel ping;
- TCP, messaging and HTTP through the complete route;
- physical link loss, route withdrawal, restart and recovery;
- sustained packet-loss behavior;
- physical fragmentation/reassembly and ICMP PMTU behavior for mixed-MTU paths;
- exact endpoint firmware, attempt debt and teardown records;
- reproducible release artifacts and an acceptance receipt.

Passing the source runtime or three synthetic endpoint records does not close
the physical gate.
