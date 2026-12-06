# Beta.2 IP routing

Beta.1 deliberately stops at a direct, authenticated application fabric. Beta.2
adds packet routing between nodes so the same accepted radio links can carry
ordinary IPv4 and IPv6 traffic.

This is a separate milestone. It does not change or delay the beta.1 fabric
acceptance criteria.

The supported deployment scope is one direct authenticated A-B pair. For the
complete installation and operator sequence, use the
[beta.2 direct deployment runbook](BETA2_DEPLOYMENT.md). Physical A-B-C
forwarding, sustained loss/restart recovery, fragmentation/PMTU discovery and
field qualification remain open.

## Target

An application should be able to:

1. bring up one Meshticulum link to each adjacent peer;
2. assign one overlay IPv6 address and, optionally, one IPv4 address per node;
3. install direct and static routes;
4. attach a Linux TUN interface with an MTU no larger than 1500;
5. run ordinary TCP, UDP, messaging or HTTP applications over the resulting
   routed overlay;
6. preserve explicit link ownership, expiry, replay, attempt accounting and
   hop limits across every packet.

Beta.2 supports a direct two-node routed deployment. It does not claim a
production multi-hop mesh until multi-hop loss, route recovery, loop handling,
TUN lifecycle, privacy and physical three-node acceptance close.

## Packet path

```text
Linux route
  -> TUN adapter
  -> MRT1 packet envelope
  -> IPv4/IPv6 prefix lookup
  -> authenticated point-to-point link
  -> next node
  -> local delivery or next hop
```

Run the source-only three-node demonstration:

```sh
PYTHONPATH=src:examples python examples/ip_routing_loopback.py
```

It sends one IPv6 packet from A through B to C and checks the delivered payload
and decremented hop limit without opening a radio, TUN or kernel socket.

Create and inspect a node's overlay addresses and static routes:

```sh
meshticulum-ip init --config node-a.json --node-id "$NODE_A_ID"
meshticulum-ip address add --config node-a.json fd00::a
meshticulum-ip address add --config node-a.json 10.42.0.1
meshticulum-ip route add --config node-a.json fd00::c/128 \
  --link a-b --next-hop "$NODE_B_ID"
meshticulum-ip show --config node-a.json
```

The config uses exact host addresses (`/32` or `/128` for the overlay node).
Connected-prefix and broadcast semantics belong to the future TUN integration;
the mesh address identifies the node, not an entire LAN behind it.

Run a bounded ICMP echo through the checked A–B–C local topology:

```sh
meshticulum-ping \
  --topology examples/beta2/topology-loopback.json \
  --source fd00::a --destination fd00::c \
  --payload "hello mesh" --json
```

The output includes the request/reply link trace and an in-process RTT. It
demonstrates ordinary IPv4 or IPv6 ICMP echo semantics through the MRT1 router.
It opens no socket, TUN or radio and is not physical RTT or reachability
evidence.

Once the live TUN and routes are up, use the system-path mode:

```sh
meshticulum-ping --system-ping \
  --source fd44::a --destination fd44::b --count 5 --json
```

This delegates to the platform `ping` command and requires a live kernel route,
normally the running TUN service. Its JSON includes the exact command, return
code, stdout, stderr and an explicit `live_kernel_route_tun_or_other_system_path`
scope.

The initial source implementation includes:

- strict IPv4 and IPv6 packet validation;
- strict `MRT1` envelope parsing;
- longest-prefix IPv4/IPv6 routing;
- explicit local and point-to-point link routes;
- a configured next-hop node identity that must match the registered link peer;
- IPv4 TTL and IPv6 Hop Limit decrement with IPv4 checksum repair;
- same-link loop refusal;
- bounded expiring duplicate suppression;
- deterministic route and counter snapshots.
- a caller-owned TUN-like descriptor adapter for complete IP packet reads and
  writes.
- validated node address/static-route config and the `meshticulum-ip` CLI;
- canonical ICMPv4 and ICMPv6 echo request/reply helpers;
- bounded ping tracking and an A–B–C `meshticulum-ping` topology diagnostic.
- explicit non-persistent Linux TUN creation and process-owned cleanup;
- explicit TUN address/static-route setup;
- a length-prefixed MRT1 stream adapter over one admitted fabric channel and a
  direct TUN/radio service example.
- strict `MRTA` route advertisements with monotonic sequence numbers and bounded
  hold times;
- learned-route replacement, explicit withdrawal and expiry, restricted to the
  exact authenticated direct next hop;

`LinuxTun` creates one non-persistent Linux TUN owned by the calling process.
`configure_linux_tun` explicitly assigns a 1280-1500 byte interface MTU, the
configured host addresses and static kernel routes. Closing the descriptor
removes the non-persistent interface; a crash therefore fails closed instead
of leaving a detached mesh interface behind.

`FabricPacketLink` carries bounded length-prefixed MRT1 frames over one admitted
fabric channel. The source example below combines the TUN, router, fabric
client/server and link adapter:

```sh
sudo env PYTHONPATH=examples "$BETA2_ROOT/venv/bin/python" \
  examples/ip_radio_service.py \
  --config /secure/node.json \
  --tun-name mtc0 --configure-tun --mtu 1500 \
  --link-id a-b --dynamic-routes --duration-seconds 30 \
  ... the same grant/admission/firmware/USB arguments as fabric_service.py
```

Start the responder first, then the initiator. The process owns the TUN until
exit and must already have one direct fabric link matching the node config. The
optional dynamic control opens a second `mrta` fabric channel on the same
admitted session. Both endpoints must select `--dynamic-routes` for a run. The
initiator can omit a static route to the responder and learn it from the
neighbour advertisement; an explicit operator-pinned route always wins.

The direct Linux TUN path has passed physical A/B kernel IPv4 and IPv6 ping,
dynamic MRTA learning, kernel route installation, TCP/HTTP traffic and clean
teardown. In the retained dynamic run, B began with no route to A, learned both
A prefixes from the authenticated control channel and pinged A in both address
families. Three-node forwarding and physical route withdrawal/recovery still
require their own acceptance records.

After both processes exit, verify their JSON records:

```sh
python tools/verify_ip_radio_acceptance.py \
  initiator-result.json responder-result.json \
  --source-commit "$MESHTICULUM_COMMIT" --output acceptance.json
```

The verifier requires closed channels, complete transports, clean endpoint
cleanup, non-fenced positive attempt journals, matching sessions/profile/TUN
configuration and crossed packet-accounting equality in both directions.

The route-control core can replace or withdraw learned prefixes from one
authenticated neighbor without editing the static config. The live service
sends bounded advertisements from a separate ordered fabric channel, expires
silent routes, applies split horizon, and refuses to let a neighbour replace a
statically pinned route. Physical multi-hop withdrawal and recovery remain
open.

Exercise advertisement propagation and withdrawal without hardware:

```sh
PYTHONPATH=src:examples python examples/route_advertisement_loopback.py
```

The demo builds mutually reachable A–B–C routes from advertisements, completes
an end-to-end ICMP exchange, withdraws C from B, then verifies A no longer has a
route.

## Initial limits

- one complete IP packet per routed envelope;
- maximum IP packet size: 1500 bytes;
- maximum envelope size: 1558 bytes;
- explicit Linux TUN MTU: 1280-1500 bytes;
- static route installation;
- unicast destination prefixes only;
- no IP fragmentation/reassembly in this first increment; applications and
  the kernel must stay within the explicit TUN MTU;
- direct-neighbour link IDs from the beta.1 authenticated fabric;
- duplicate cache of at most 4,096 packet identities for 60 seconds;
- no transparent relay confidentiality.

The service defaults to a 1500-byte TUN MTU, which fits the complete MRT1
envelope limit exactly. A 1280-byte MTU is available for conservative IPv6 or
field profiles. Oversize TUN input and oversize MRT1 data fail closed. ICMP
Path MTU discovery and optional fragmentation/reassembly remain future work.

## Security

Each physical hop remains protected by the beta.1 peer/session authentication
and link AEAD. Intermediate routers can read the IP header and payload unless
an end-to-end mechanism protects them.

Use WireGuard, IPsec or an appropriate Meshticulum private envelope above the
overlay when relay confidentiality is required. The origin node field in
`MRT1` is not an authorization claim; it exists for duplicate suppression and
diagnostics. A compromised authenticated neighbour must not be treated as
proof of the original sender.

## Required beta.2 acceptance

- three-node A-B-C routing in both directions **open**;
- direct A/B IPv4 and IPv6 kernel ping **passed**;
- direct A/B TCP and HTTP-style application traffic **passed**;
- TUN packets entering from ordinary applications;
- IPv4 and IPv6 address assignment;
- at least two independent TCP connections over routed packets;
- concurrent messaging and HTTP-style traffic;
- duplicate, route-loop, hop-limit and no-route refusal;
- physical route withdrawal and recovery **open**;
- packet loss, disconnect and restart handling **open**;
- bounded MTU behavior **passed on the direct physical A/B path**;
- exact endpoint firmware and link records;
- clean TUN, worker, journal and grant teardown;
- physical multi-hop tests with retained failures and attempt debt **open**.

The current ping command validates the routing and ICMP implementation over an
in-process topology and can target the live kernel TUN. `FabricPacketLink`
pumps the same `RoutedPacket` bytes through an admitted fabric channel while
`LinuxTun` attaches complete kernel packets. The
[physical A–B dynamic-route record](../provenance/BETA2_DYNAMIC_ROUTES_AB.json)
is retained; the three-node A–B–C routing record remains required before the
multi-hop fabric is presented as accepted.

## Relationship to beta.1

Beta.1 proves the direct link and named-service connection layer. Beta.2 must
consume that accepted layer rather than creating a second radio ownership model.
