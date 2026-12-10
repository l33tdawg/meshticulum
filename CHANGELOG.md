# Release notes

## 1.0.0-beta.3 — shared-radio relay source candidate

- `MeshRouteRuntime` coordinates forwarding and route advertisement across
  multiple authenticated peers on one shared half-duplex USB radio or across
  independent radio links;
- an owner-private peer manifest binds each link to its grant, admission,
  firmware identity and USB/HAT radio, including managed reuse of one USB
  device when every peer uses the same profile and firmware;
- `examples/ip_radio_multi_service.py` runs a multi-peer TUN relay and
  time-shares one USB worker across its pairwise authenticated sessions;
- link removal withdraws routes learned through that link and republishes
  surviving routes to other peers;
- MRTA v2 carries path MTU across relay hops, with v1 read compatibility;
- oversized forwarded packets produce bounded, rate-limited ICMPv4
  Fragmentation Needed or ICMPv6 Packet Too Big responses;
- `meshticulum-mesh-app` runs bounded IPv4/IPv6 TCP, HTTP and nonce-correlated
  message probes over the routed interface and emits acceptance evidence;
- Linux learned and static routes retain the selected MTU, and oversized
  packets fail closed at the router boundary;
- the source A-B-C demo performs IPv4 and IPv6 forwarding, withdrawal and
  reconnect recovery;
- `tools/verify_mesh_radio_acceptance.py` correlates A, relay and C records,
  including the expected shared or independent hashed radio identities.

This remains a source candidate. Physical A-B-C forwarding, sustained
loss/restart, fragmentation/PMTU behavior, physical single-radio sharing and a
third reachable node remain open.

## 1.0.0-beta.2 (`1.0.0b2`) — 2026-12-06

- strict `MRT1` routed IP envelopes for complete IPv4 and IPv6 packets;
- longest-prefix route table with local routes and peer-bound link next hops;
- IPv4 TTL and IPv6 Hop Limit decrement with IPv4 checksum repair;
- bounded expiring duplicate suppression and loop refusal;
- a non-persistent Linux TUN boundary with explicit 1280-1500 byte MTU;
- periodic MRTA route advertisements, learned-route expiry and withdrawal;
- Linux kernel synchronization for dynamically learned prefixes;
- `meshticulum-ip` and topology/live-kernel `meshticulum-ping`;
- physical A/B IPv4 and IPv6 kernel routing, TCP/HTTP traffic and clean
  teardown;
- reproducible public wheel/source artifacts and retained acceptance evidence.

Physical three-node forwarding, sustained loss/restart recovery,
fragmentation/PMTU discovery and field qualification remain open.

## 1.0.0-beta.1 (`1.0.0b1`) — unreleased candidate

Beta.1 introduces the first application-facing Meshticulum transport:

- strict MTP1 request and response messages with bounded binary bodies,
  content-type metadata and request/response correlation;
- carrier-neutral `MessageClient` and `MessageServer` APIs;
- sequential request/reply sessions over the unchanged frozen MT05 flow;
- MFP1 named services, multiplexed ordered connections, receive windows,
  half-close and reset;
- a fresh odd/even flow pair for each application exchange;
- one `meshticulum.transport-session.v1` grant covering bounded message count,
  message size and total bytes without pinning every later message digest;
- a create-only paired-endpoint provisioning CLI with private output modes,
  hidden shared-secret generation, exact grant hashes and durable revocation;
- release of the shared radio worker, attempt journal and authenticated replay
  store across both directions of one session;
- a runnable radio example and machine-readable transport specification.

The radio firmware protocol is unchanged. The beta still requires
operator-provisioned grants and does not claim a byte-stream socket, concurrent
streams, discovery, routing, Raspberry Pi/E22 support or physical acceptance.

## 1.0.0-alpha.6 (`1.0.0a6`) — 2026-12-06

Adds an opt-in authenticated fast turn-end implementation. A distinct v12
policy, v2 route capability and `MBT4` firmware capability select a 20 ms
reverse guard only after the exact final DATA request already marked as the
train tail. Non-marker, non-tail, retry, refusal and uncertain paths retain the
100 ms floor. Queue depth, host-pending depth, deadline, crypto, flow, debt and
replay behavior are unchanged.
The firmware feature is a separately hash-checked build patch enabled only by
`--fast-turn-end`; the default installed `mtb1-9179828658` application identity
remains unchanged.

The MCU service loop now waits to an already committed burst start boundary
with microsecond precision when less than one scheduler tick remains. The
one-millisecond maximum service interval and every 5 ms receive, 20/100 ms
reverse, queue and deadline guard remain unchanged.

Two independent physical 65,536-byte Unit B -> Unit A transfers used the exact
source and firmware identities in the [Alpha.6 benchmark](benchmarks/2026-12-06-alpha6-fast-turn/README.md).
They completed at **4,003.905** and **4,059.722 useful B/s from sender process
startup through authenticated receipt**, with independent whole-file
verification, zero retransmissions or duplicate flow events, and clean endpoint
closure. This is a finite near-bench distribution, not sustained, field-range,
energy or EIRP qualification.

## 1.0.0-alpha.5 (`1.0.0a5`) — 2026-11-13

Alpha.5 adds opt-in authenticated DATA end-of-turn markers, bounded train32
and larger-file bench modes, checked HAT receive rearm, and precise handling
of proven host-budget refusal. Experimental capabilities remain opt-in, and frozen reliable-flow bytes
remain unchanged. Existing burst paths now classify proven pre-admission
budget exhaustion explicitly and bound cleanup of already admitted work.
Explicit capabilities, original deadlines, replay decisions, owner checks
and paid debt still govern experimental paths.

One 65,536-byte LoRa file using measured source
`794ea7111aa51aa9c91867bc6f28b610f3ae79af` completed in **17.439448 seconds**
from sender startup to authenticated receipt: **3,757.917 useful B/s**.
Queue-submission-only goodput was **3,920.427 B/s**, a separate boundary.
Six DATA retries and 14 accepted end markers were observed. Both endpoints
closed with no new native receive drops; independent whole-file verification
and original-scope expiry were checked. This single bench sample does not
establish sustained or general 4 kB/s performance, field range or a causal
comparison. Prior failed attempts, unknown outcomes and paid debt remain
retained, including across separately authorized recovery.

[Benchmark and retained failure](benchmarks/2026-11-13-alpha5-file64/README.md).

## 1.0.0-alpha.4 (`1.0.0a4`) — 2026-10-30

This update repairs a saturated train12 recovery stall. When a logical DATA
window is fully occupied but the physical DATA queue has drained, a fresh,
authenticated later SACK can now trigger the existing bounded selective-repair
train. The path requires live authority, a saturated peer window, exact drained
native inventory and no due ordinary retry timer. Ordinary flows retain their
three-later-SACK threshold, and every repair still uses the existing owner,
cipher, durable journal, native queue, scheduler and original-deadline path.
No byte, sequence, credit, timer or debt state is manufactured or refunded.

The paired source model reduced elapsed time by **1.269100 seconds / 15.35%**
across seven injected holes and **1.079100 seconds / 12.98%** across nine holes,
with identical attempt counts. These are source-model timings, not physical
throughput.

### Alpha.4 hardware evidence

Three independent physical B-to-A USB-SF5 files used the exact Alpha 4 wheel
SHA-256
`f40ef1947bfc53208b711546e7a195e5932f6ac7d745a001b158c012f8f9c64c`,
firmware `mtb1-e2eaa9f94c`, a 32-symbol preamble, sync word 18, 921.375 MHz,
500 kHz bandwidth and the repaired explicit train12 policy. Each transferred
the same 23,900-byte signed fixture and achieved:

| Sender startup to authenticated receipt | Useful goodput | DATA retransmissions |
| ---: | ---: | ---: |
| 7.496496 s | 3,188.156 B/s | 1 |
| 7.487278 s | 3,192.081 B/s | 1 |
| 7.589117 s | 3,149.246 B/s | 1 |

All three clear the **2.8 kB/s required checkpoint** and the **3.0 kB/s stretch
target**. Every receiver reconstructed the complete file, every endpoint child
exited zero without forced cleanup, and each expired-scope post-run probe
matched the final native counters with no new RF, reset or grant command. The
[repeat qualification](benchmarks/2026-10-30-sf5-alpha4-repeat-profile/README.md)
retains timing boundaries, native deltas, evidence hashes and limitations. The
run11 13-retransmission diagnostic remains retained separately.

The result is three finite near-bench samples. It does not establish sustained
throughput, field range, LoRa-profile behavior, another installation, global
quiescence or overall superiority. The frozen flow/port ownership, bounded
deadlines, replay decisions and charged attempt debt remain unchanged.

## 1.0.0-alpha.3 (`1.0.0a3`) — 2026-10-30

This update reduces repeated host accounting work and adds optional phase
timings for investigating queue refill, USB dispatch and cleanup. Release
artifacts are listed at the [alpha.3 prerelease](https://github.com/l33tdawg/meshticulum/releases/tag/v1.0.0-alpha.3);
the [release status](docs/RELEASE_READINESS.md) keeps artifact and hardware evidence separate.

The file and signed-bundle checkout examples accept `--profile-host` for bounded
[host phase timings](docs/HOST_PROFILING.md). The opt-in report separates queue,
journal, serial wait/write/pacing, physical release and flow-loop intervals.
Diagnostic failures preserve transport outcomes. Serial writes also recheck the
original deadline after readiness returns, preventing a late-ready write.

Attempt-journal accounting reads and reservation budget checks now use durable
aggregate totals instead of repeatedly scanning retained history. The totals
rebuild from original attempt records on open and update atomically with each
reservation; FULL durability, charged debt, recovery fencing and the public
snapshot format remain unchanged. New offline tools profile journal scaling
and summarize retained MCU queue traces with separate host/MCU clocks.
The [local profile](benchmarks/2026-10-30-host-journal/README.md) records the measured
host cost and its limits. At 10,000 retained synthetic attempts, the local
snapshot median changed from 166.250 to 3.334 microseconds. This is one fixed-order
macOS comparison, not a radio throughput result. Small-history reservations can
cost more because they also maintain the aggregate.

### Alpha.3 hardware evidence

The isolated C-host installation passed: 72 runtime files and pinned dependencies
verified, offline signed-resource and synthetic journal-recovery controls passed,
20 tracked service states and lifetimes unchanged, all children joined, and no
radio opened. The [release status](docs/RELEASE_READINESS.md#alpha3-hardware-evidence)
identifies the tested candidate. A/B completed four fresh 8,164-byte files in two
opposite-order synchronous/queued pairs and one queued 100,000-byte file in five
parts, all with host profiling enabled. The larger file reached **1.0111 kB/s**
including sender startup and between-part management. All five files verified,
with zero DATA retries, receive-drop increases or new UNKNOWN outcomes. The
[qualification record](benchmarks/2026-10-30-alpha3-qualification/README.md)
keeps receipt, physical drain and endpoint closure separate. Current distance
was not reconfirmed; this is a finite candidate result, not a comparison with
alpha.2 or a sustained-capacity claim.

## 1.0.0-alpha.2 (`1.0.0a2`) — 2026-10-24

[Published GitHub prerelease](https://github.com/l33tdawg/meshticulum/releases/tag/v1.0.0-alpha.2), source
`62007e219ff7de1db6e0caf1db3066a8b56fb568`.

This release adds a bounded MCU DATA ciphertext queue connected to
the serial worker, durable attempt journal and authenticated flow runtime.
Queue mode requires an immutable opt-in grant; the default path stays
synchronous. Linux retains keys, AEAD, peer ACK authentication, credit and
retries. Queue acceptance, local RF_DONE, authenticated peer receipt and final
physical drain remain separate evidence.

The release also adds request-keyed physical-event routing, clock-bound
burst deadlines, exact replay/release checks and recovery fencing. Per-role
operation journal limits are now bound into the grant independently of absolute
MCU boot-counter limits. An exhausted frozen scheduler budget reports a bounded
failure instead of repeatedly admitting refused handles; its conservative
accounting and retained debt are unchanged.

One fixed-order baseline-then-queue comparison sent two fresh **8,164-byte**
signed files between Heltec V4 radios about **20 m apart**. Both used firmware
`mtb1-6cfde1fdd4`, SF7/BW500/CR4:5, sync `0x42`, 921.375 MHz and 0 dBm.
Startup to authenticated receipt improved from **8.766668 s / 931.254611 B/s**
to **7.526076 s / 1,084.761833 B/s**, a **16.483915% goodput gain**.
Both files and publishers verified with zero DATA retries, receive-drop
increases or new UNKNOWN outcomes. Queue mode settled and released all 46 DATA
physical records; drained endpoint completion followed receipt by **27.456 ms**.
This is one paired sample, not sustained-capacity, field-range or production
qualification. See the [sanitized comparison](benchmarks/2026-10-24-mcu-queue-lora/results.json).

The failed rollout and verified restoration are retained. A later baseline
exhausted an undersized pacing budget before the final DATA frame; it remains
failed and fenced. Its diagnostics led to cold-transfer feasibility checks and
separate journal/native limits. The successful pair used fresh finite scopes
while preserving the original paid costs and unresolved historical references.

The measured SDK source is `f06ebeb3e687da4688657311830e95326a0107d2`; its
wheel SHA-256 is
`7998a705ab6a5641ecb9191f08e9b63ba7a676612dcfa7455e291e6177149ad0`.
That measured wheel identifies as `1.0.0a1`. The published `1.0.0a2` assets
passed independent builds, normalized source-distribution reproduction, a third
wheel rebuild and clean installation. Measured-code comparison found 70 unchanged
runtime files, one version-literal change and two unchanged examples. This is
not fresh RF execution of the rebuilt wheel. The [alpha.2 release record](provenance/ALPHA2_RELEASE.json)
binds the published assets and validation. The original `v1.0.0-alpha` tag and
assets remain unchanged.

## Post-alpha cross-room A/B test — 2026-10-22

The published installed wheel from source
`673eb60d24dc60f67371e24bc5c9caeec3a68508` completed one GFSK250 A/B transfer
with Heltec V4 endpoints approximately **20 metres apart in separate rooms**.
Unit B sent a five-part **100,000-byte signed file to Unit A at 1.776 kB/s
including sender startup**. All five authenticated peer receipts and the exact
whole-file SHA-256 passed. Receiver DATA RSSI was **-57.5 to -56.5 dBm**, both
MCU receive-drop deltas were zero, every endpoint process exited zero and no
forced cleanup occurred.

Unit B was first updated app-only from `mtb1-9816f92488` to the current
`mtb1-020e287255` image after its exact 393,216-byte application range was
pinned for rollback. The image was reproduced from source
`c8957e56b017ecd42486acc2c8a46c24cb238d2d`; the SDK wheel remains from
source `673eb60`. One earlier A/B scope failed before DATA because
endpoint-specific boot limits produced different authenticated wire profiles;
that failure remains retained and is not counted as a pass.

Distance is operator-reported. This single cross-room sample does not establish
field range, sustained-capacity distribution, LoRa-profile behavior,
MeshCore/Reticulum interoperability or production readiness. See the
[sanitized result](benchmarks/2026-10-22-ab-cross-room/results.json) and
[issue #43 report](https://github.com/l33tdawg/meshticulum/issues/43#issuecomment-6333261599).

## 1.0.0-alpha (`1.0.0a1`) — 2026-10-17

[Download the GitHub prerelease](https://github.com/l33tdawg/meshticulum/releases/tag/v1.0.0-alpha). It is published from source `673eb60d24dc60f67371e24bc5c9caeec3a68508` and contains the tested SDK wheel, normalized source distribution, firmware source-build guide, project notices, public proof records, release manifest and checksums. No prebuilt firmware or third-party dependency wheels are included.

## Post-alpha measurement update — 2026-10-18

Source `1f85608e2c5e543130673529e21d838917094c11` completed fresh
**250,000-, 500,000- and 1,000,000-byte files at 2.111, 2.216 and 2.230 kB/s
(16.889, 17.725 and 17.838 kbit/s) including sender startup** on the near-bench
GFSK250 path. All three clear 2.0 kB/s. The original 1 MB sample measured
1.750 kB/s while its production LLM engine held CPU4; the CPU-isolated repeat
reduced mean part time from 10.97 to 8.66 seconds and raised the whole-file rate
to 2.230 kB/s. The [larger-file
record](benchmarks/2026-10-18-public-sdk-large-files/results.json) retains both
samples, all parts, confirmations, endpoint exits and timing arithmetic.

Two complete matched LoRa campaigns at source `f895215` produced six pairs at
SF7/BW500 and SF8/BW500. Median sender-ARM-to-receipt rates across all six were
**1.103 and 0.720 kB/s (8.820 and 5.759 kbit/s)**, making SF8 **1.531×** slower
on this near-bench link. All 12 chunks and authenticated receipts verified. The
MCU's 1,024-attempt cumulative cap stood at 380 after both campaigns, leaving
**644 attempts of headroom**, with the same boot generation disarmed and zero
receive drops. The [profile
record](benchmarks/2026-10-18-lora-sf7-sf8/results.json) retains the final and
control medians, individual timings and debt accounting.

Three consecutive HTTP gateway requests now complete inside the normal
**30-second** browser timeout. `links` rendered `example.com` and `example.org`
in **17.77–17.99 seconds** wall time, with gateway completion at
**16.81–17.08 seconds**; both radio directions verified on every run. The
pre-fix 52.8-second startup-race failure remains as the control. See the
[HTTP gateway record](docs/HTTP_GATEWAY.md). None of these results changes the
immutable `v1.0.0-alpha` tag or its checksummed assets.

An interactive `links` session also submitted a real Wiby search and opened a
small result page in about 20 seconds. Google browsing remains outside the
plain-HTTP gateway: `google.com` redirects to HTTPS and the Google search page
is about 92 KB, above the 16 KiB response cap.

## Alpha contents and measured scope

Meshticulum is a SAGE Foundation project created and maintained by Dhillon Andrew
Kannabhiran (@l33tdawg). It brings bounded authenticated transfers and verified
resources to a design intended to span LoRa and IP. It is independent of SAGE
services and the [SAGE Lantern application](https://github.com/l33tdawg/sage-lantern).
Lantern consumes Meshticulum as a one-way dependency and owns private integration
and native deployment. See [the project family](docs/PROJECT_FAMILY.md).

The candidate includes:

- A standalone Python package with the accepted reliable flow, explicit peer,
  session and deadline contracts, and durable attempt and replay accounting.
- An authenticated TCP prototype with original-deadline checks, single-use
  admission, held revocation, stream-byte budgets and uncertain-write fencing.
- Reusable public MR1 radio/TCP service composition and resource codecs, with
  explicit request/response bindings and application-supplied authority.
- Publisher-signed manifests, content-addressed chunks and verified-piece
  resume, independent of any product's protected application storage.
- Recipient-encrypted envelopes and a compact binary carrier preserving sealed
  content.
- An opt-in [experimental v2 forward-session primitive](docs/FORWARD_SECRECY.md)
  requiring caller-owned, independently generated Noise X25519 statics and pinned Ed25519
  identities. The full exchange and signed confirmations bind both key types and
  context around unchanged LM1/LM2 records. Known converted legacy recipient keys
  and MPF1 are refused; retained v1 ID/role claims stay fenced. Caller key purpose,
  protected lifecycle, full composition, native transport/key erasure and
  performance remain unqualified, with no native/private wiring or automatic
  legacy upgrade.
- A strict repository boundary: Lantern owns its SAGE capture/inbox/policy,
  native resource contexts, grant preparation, Linux node/pilot entry points
  and device/fleet deployment tools. Meshticulum has no reverse dependency.
- Architecture diagrams, upstream comparisons, source provenance and historical
  RF results with their conditions and unavailable measurements preserved.

Lantern recorded finite native public C→A LoRa→B IP request/reply and a separate
loss/LoRa-resume/measured-IP-return campaign. The latter independently verified
four 977-byte pieces under one unchanged expiry; see the [exact execution pins
and scope](docs/IP_TRANSPORT.md#recorded-native-public-resume-and-ip-return).
These service results do not establish sustained capacity or matched upstream
performance. Historical LoRa RF medians are about **1.2 kB/s** useful payload;
they retain their original runtime and conditions. See [performance](docs/PERFORMANCE.md).

On 17 October, the public SDK at `da247a1bb74601973f0bb72f51c268a412714719`
completed two fresh five-part 100 kB files at **2.03 and 1.95 kB/s
(16.24 and 15.59 kbit/s) including sender startup**, or **1.86 and 1.76 kB/s
(14.85 and 14.05 kbit/s) through endpoint closure**.
A separate fresh 23,900-byte file reached **2.53 kB/s (20.28 kbit/s)** through authenticated
receipt. These are near-bench GFSK250 samples at about one metre. This initial
repeat does not establish sustained capacity or field range. See
[the exact measurement scope](docs/RADIO_SDK_MEASUREMENTS.md).

A separate installed-wheel check at `673eb60` completed a fresh 100 kB file
at **1.74 kB/s (13.92 kbit/s) including sender startup and a five-second pause between verified
parts**, or **1.61 kB/s (12.91 kbit/s) through endpoint closure**. Both normal virtual environments
matched all 67 runtime files; all five confirmations and all ten child exits passed.
The [installed-SDK record](provenance/PUBLIC_INSTALLED_SDK_PROOF.json) retains the
earlier incomplete installed trial and exact scope.

The explicit firmware recipe reproduced current application BIN/ELF outputs for
both named targets through locked vendor inputs on the recorded build host.
The retained Heltec application-span check and later runtime-tag continuity
remain distinct from fresh full-device readback and physical Xiao acceptance.
The selected SDK/source-build package passed its content/notice coverage
review and was published as the `v1.0.0-alpha` prerelease. Optional prebuilt
firmware retains its separate distribution checklist. Retained extraction history is disclosed in
[repository history](docs/REPOSITORY_HISTORY.md). Private native owner/consent and transport still require
qualification. The public alpha does not activate private production;
MeshCore/Reticulum wire interoperability and overall speed/security superiority are unsupported. The competitive goal is faster useful transfers and stronger security than both; comparison uses [published figures and their conditions](docs/PERFORMANCE.md#comparison-with-published-figures), without requiring counterpart benchmark campaigns.

The alpha permits wire/API changes. Validation and artifact hashes are tied to
source `673eb60d24dc60f67371e24bc5c9caeec3a68508` and the published release assets. See
[release readiness](docs/RELEASE_READINESS.md).

The prerelease does not establish a qualified Lantern dependency pair or deploy a runtime to devices. Larger files, wider recovery, mixed-path qualification and sustained-performance work continue separately.
