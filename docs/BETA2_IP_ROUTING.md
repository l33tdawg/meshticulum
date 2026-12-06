# Beta.2 IP routing

Beta.1 deliberately stops at a direct, authenticated application fabric. Beta.2
adds packet routing between nodes so the same accepted radio links can carry
ordinary IPv4 and IPv6 traffic.

This is a separate milestone. It does not change or delay the beta.1 fabric
acceptance criteria.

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

Beta.2 will not call this production networking until multi-hop loss, route
recovery, fragmentation, MTU, loop handling, TUN lifecycle, privacy and
physical multi-node acceptance close.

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

The first implementation does not create or configure the Linux TUN interface.
The host application must create it, configure addresses/routes and hand over a
separate descriptor. Platform creation, privilege separation and cleanup are
still beta.2 gates.

## Initial limits

- one complete IP packet per routed envelope;
- maximum IP packet size: 1500 bytes;
- maximum envelope size: 1558 bytes;
- static route installation;
- unicast destination prefixes only;
- no IP fragmentation/reassembly in this first increment;
- direct-neighbour link IDs from the beta.1 authenticated fabric;
- duplicate cache of at most 4,096 packet identities for 60 seconds;
- no transparent relay confidentiality.

IPv6 links should use an interface MTU of 1280 or less after the TUN adapter is
introduced. IPv4 PMTU and optional fragmentation remain beta.2 gates.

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

- three-node A-B-C routing in both directions;
- TUN packets entering from ordinary applications;
- IPv4 and IPv6 address assignment;
- at least two independent TCP connections over routed packets;
- concurrent messaging and HTTP-style traffic;
- duplicate, route-loop, hop-limit and no-route refusal;
- route withdrawal and recovery;
- packet loss, disconnect and restart handling;
- bounded reassembly/MTU behavior;
- exact endpoint firmware and link records;
- clean TUN, worker, journal and grant teardown;
- physical multi-hop tests with retained failures and attempt debt.

## Relationship to beta.1

Beta.1 proves the direct link and named-service connection layer. Beta.2 must
consume that accepted layer rather than creating a second radio ownership model.
