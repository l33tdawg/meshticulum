# Meshticulum beta.2 — routed mesh foundation

Beta.2 adds a usable IPv4/IPv6 packet layer above authenticated Meshticulum
LoRa links. It is intended for direct two-node deployments now and for
applications that will grow into routed multi-node fabrics as the remaining
physical gates close.

**Steve-ready scope:** this release is sufficient for a real direct two-radio
implementation. Steve can deploy Linux IPv4/IPv6 routing, dynamic learned
routes, kernel ping, TCP and HTTP over an authenticated LoRa pair now. Use the
[direct deployment runbook](BETA2_DEPLOYMENT.md). Do not describe beta.2 as a
proven multi-hop mesh: physical A-B-C forwarding remains open.

## What is included

- A Linux TUN application boundary with an explicit 1280-1500 byte MTU.
- Overlay IPv4 and IPv6 host-address assignment.
- Longest-prefix routing with peer-bound next hops.
- `meshticulum-ip` config/address/static-route management.
- `meshticulum-ping` topology diagnostics and `--system-ping` for a live kernel
  path.
- Strict bounded `MRT1` IPv4/IPv6 packet envelopes.
- IPv4 TTL and IPv6 Hop Limit forwarding, checksum repair and duplicate/loop
  refusal.
- Periodic `MRTA` advertisements over a separate authenticated fabric channel.
- Learned-route expiry, withdrawal, split horizon, operator-pinned route
  protection and Linux kernel route synchronization.
- A runnable TUN-over-radio service and acceptance verifier.

## Physical acceptance retained

Unit A and Unit B completed a direct USB/LoRa run at the declared SF5/BW500
profile. Unit B started without an overlay route to A, received 23 MRTA
advertisements, learned `10.44.0.1/32` and `fd44::a/128`, and installed both
prefixes on its live TUN.

| Test | Result |
| --- | --- |
| A to B IPv4 kernel ping | 5/5, 0% loss |
| A to B IPv6 kernel ping | 5/5, 0% loss |
| B to A IPv4 kernel ping | 3/3, 0% loss |
| B to A IPv6 kernel ping | 3/3, 0% loss |
| Data/control channel closure | Passed |
| TUN and worker cleanup | Passed |

The exact source, wheel, firmware, packet counters, attempt totals, evidence
hashes and retained failed starts are in
[`BETA2_DYNAMIC_ROUTES_AB.json`](../provenance/BETA2_DYNAMIC_ROUTES_AB.json).

## Limits

Beta.2 does not yet claim:

- three-node A-B-C forwarding over physical radios;
- sustained loss, disconnect, route withdrawal or restart recovery;
- IP fragmentation/reassembly or ICMP Path MTU discovery;
- internet egress, NAT, DHCP or DNS;
- multicast/broadcast forwarding;
- multi-access radio shared-medium scheduling;
- field range, sustained throughput or energy qualification;
- HAT physical qualification;
- end-to-end relay confidentiality.

The direct A/B path is real and reproducible. The multi-hop mesh remains the
next physical acceptance milestone.

## Install

```sh
python3 -m venv meshticulum-beta2
meshticulum-beta2/bin/python -m pip install \
  meshticulum-1.0.0b2-py3-none-any.whl
```

See [Beta.2 IP routing](BETA2_IP_ROUTING.md) for address, route, ping, TUN and
radio-service commands, or follow the [direct deployment runbook](BETA2_DEPLOYMENT.md)
from installation through acceptance.
