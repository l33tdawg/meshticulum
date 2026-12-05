# Host-backed DATA burst integration contract

This is the implementation contract for the opt-in LoRa DATA path. It does not
authorize hardware installation or RF. Legacy mode remains the default. Linux
retains session keys, authenticated ACKs, credit and retries.

## Admission and ownership

A private immutable grant opts in with exactly this `data_burst` record:

```json
{"schema":"meshticulum.data-burst-policy.v1","handover":"irrevocably-charged-at-queue-acceptance","max_depth":4,"max_hold_us":2000000,"inter_packet_rx_us":5000,"reverse_listen_us":100000}
```

The separately negotiated scalar-eight source path requires this exact record
on both endpoints, SF5/BW500, and the matching MBQ8 firmware capability:

```json
{"schema":"meshticulum.data-burst-policy.v2","handover":"irrevocably-charged-at-queue-acceptance","max_depth":8,"max_hold_us":2000000,"inter_packet_rx_us":5000,"reverse_listen_us":100000,"train_frames":8}
```

`policy_for_depth()` returns a copy of the four-frame policy;
`policy_for_depth(8)` selects eight explicitly. Unsupported or mismatched
capabilities fail before OPEN/DATA. The frozen flow/port already support the
eight-frame credit window; their source and pins are unchanged. See
[scalar eight-frame trains](MCU_EIGHT_TRAIN.md) for source controls and the finite
hardware sample, whose measured goodput remains below the current target.

The optional [v3 logical-window32 policy](LOGICAL_WINDOW32.md) adds exactly
`flow_window_frames: 32` to the v2 bounds and changes the schema to
`meshticulum.data-burst-policy.v3`. It retains physical depth/train eight and
every serial format below. Only host credit/reassembly becomes 32; no new
opcode, firmware capability or RF allowance is implied. This policy has source
evidence only.

The explicit [v4 repair-fill policy](SELECTIVE_REPAIR_FILL.md) adds
`selective_repair_fill: true` to the v3 bounds and uses schema
`meshticulum.data-burst-policy.v4`. One selective repair may share its existing
eight-frame train with fresh DATA under canonical credit. It changes no serial
record, native guard, retry timer or operation budget; source evidence is
separate from physical qualification.

The explicit [v9 twelve-frame train](MCU_TWELVE_TRAIN.md) retains the v8
terminal-repair prerequisites, eight physical slots and logical window 32, but
sets `train_frames: 12`. It uses the new exact capability and OPEN selector
below; no earlier policy silently acquires the longer train.

The explicit [v12 authenticated fast turn-end experiment](FAST_TURN_END.md)
retains train32 but changes `reverse_listen_us` to 20000. Capability `MBT4` and
a three-byte OPEN selector bind the firmware. A DATA command may then mark its
exact request as a candidate fast tail. The MCU uses 20 ms only if that request
is the actual drained tail; every other path retains 100 ms.

The record participates in the original shared route/grant digest. It permits
only locally classified DATA ciphertext. Queue acceptance is an irrevocably
charged in-flight carrier handover: accepted ciphertext may start before its
fixed deadline even after host revocation or disconnection. A delivered CANCEL
stops future claims and contains an uncertain active operation. Disconnected USB
cannot promise instantaneous cancellation. This deployment policy needs explicit
owner acceptance in the later finite hardware scope; source code does not grant
it. Grants without this record retain live host checks on the synchronous path.

The adapter independently computes ciphertext SHA-256 and airtime from the
current admitted LoRa profile. One shared MCU boot state owns all legacy and
queued attempt/airtime debt, mutation highwater, monotonic watermark, fence and
containment. Never reset/refund these through OPEN, CANCEL, ACK or restart.

## Serial records

Use the existing boot/request-bound MB1 frame and CRC. Integers are big-endian.
Bodies never exceed 320 bytes. These records establish local serial evidence;
they do not authenticate a remote peer.

| Command | Value | Reply |
| --- | ---: | --- |
| BURST_CAPABILITIES | 11 | 139 (`0x8b`) |
| BURST_CLOCK | 12 | 140 (`0x8c`) |
| BURST_OPEN | 13 | 141 (`0x8d`) |
| BURST_DATA | 14 | BURST_EVENT, or existing REFUSED |
| BURST_QUERY | 15 | retained BURST_EVENT, or REFUSED |
| BURST_ACK | 16 | 142 (`0x8e`) |
| BURST_CANCEL | 17 | 143 (`0x8f`) |
| BURST_STATUS | 18 | 148 (`0x94`) |
| BURST_EVENT | — | 147 (`0x93`) |

- CAPABILITIES: empty request; exact 24-byte reply `!4sBBHIIII` = magic
  `MBQ1`, depth 4, flags 7 (LoRa DATA, stable event timestamps, exact ACK replay),
  packet bytes 255, hold 2,000,000 us, start guard 100,000 us, inter-packet RX
  dwell 5,000 us, post-burst reverse listen 100,000 us. Same discovered firmware
  and boot must match; unsupported capability cannot reach OPEN or DATA.
  An explicit one-byte request `08` selects the distinct `MBQ8`, depth 8 tuple;
  all remaining fields are unchanged. Empty requests still return MBQ1/depth4.
  MBQ8 is scalar acceptance, unrelated to the dormant MBQ2 atomic-job prototype.
  The explicit two-byte selector `08 0c` returns the 25-byte `!4sBBBHIIII`
  record `MBT1`, depth 8, train 12, then the same flags/packet/hold/guard fields.
- CLOCK: empty request; reply `!QQQ` = current MCU monotonic microseconds,
  original successful ARM mutation request, immutable ARM end. Read-only;
  returns zero ARM/end when unarmed. It never extends a lease or mutation mark.
- OPEN: request `!32sQQ` = immutable grant/profile context digest, exact ARM
  request, mapped original deadline. Header request is the new OPEN token.
  Reply echoes all 48 body bytes. The deadline must be current and no later
  than the original ARM end. No reopen while retained/active work exists.
  MBQ8 uses byte `08` followed by the same 48 bytes; the reply echoes all 49.
  Firmware admits that shape only for SF5/BW500. Exact replay binds the shape
  and selected depth; reopening the same context cannot change depth or extend
  the original deadline.
  MBT1 uses `08 0c` followed by the same 48 bytes, echoes all 50 and also binds
  train length. It remains SF5/BW500-only and cannot change an existing context.
- DATA: header request is the prepaid physical attempt ID. Body
  `!QQQBH32s` followed by exact ciphertext = OPEN token, shared burst deadline,
  independent estimate, local DATA kind 1, size, SHA-256. Body is 60–314 bytes.
  Firmware compares its own hash/estimate. First item fixes the common deadline,
  at most two seconds from admission; later items cannot extend it. Admission
  accounts pending airtime/guards and native RX cooldown before the deadline.
- EVENT: header request is the physical attempt ID. Body `!QBQ32sQHQQIh` =
  OPEN token, stage, stable MCU event timestamp, digest, estimate, size,
  original packet deadline, driver elapsed, IRQ flags, driver error (81 bytes).
  Stages match the source queue: QUEUED=1, ISSUED=2, STARTED=3, RF_DONE=4,
  NOT_SENT=5, UNKNOWN=6. QUEUED/ISSUED/NOT_SENT have zero driver fields;
  UNKNOWN may retain diagnostic driver fields without claiming completion.
  State transitions assign timestamps once; QUERY/replay cannot restamp them.
  Retain the latest exact state until terminal ACK. Missing intermediate reports
  do not invalidate exact terminal evidence. UNKNOWN is sticky.
- QUERY: header request is the referenced physical attempt; body `!Q` OPEN
  token. Read-only; emits the retained exact event and never changes highwater.
- ACK: fresh command request, body `!QQBQ32s` = OPEN token, physical attempt,
  terminal stage, stable event timestamp, digest (57 bytes). Reply echoes body.
  Release only the exact terminal record after checked containment. Keep four
  bounded exact ACK receipts, sufficient for the one serialized outstanding ACK
  transaction. Exact replay is idempotent, including after slot release. A fresh
  command may repeat the same exact release identity; changed identity conflicts.
  An eight-frame OPEN retains eight such receipts. Host delayed-event/reply
  caches use the same admitted bound; release never refunds attempt debt.
- CANCEL: fresh command request, body `!Q` OPEN token. Stop claims immediately;
  queued becomes NOT_SENT, issued/started becomes UNKNOWN; debt persists. Try
  checked radio containment and retry failures from the loop. Reply `!QBB` =
  token, sticky fenced flag, containment-required flag at the checked attempt.
  Retain the exact command reply for replay; STATUS observes later containment.
- STATUS: body `!Q` token (zero permits read-only discovery of current context).
  Reply `!Q32sQQBBBBBQQIQ` = token, context, original ARM request, OPEN deadline,
  pending count, retained count, transmitting, fenced, containment-required,
  MCU now, next-start-not-before, shared attempts, shared airtime (89 bytes).
  An empty closed queue has token/context/deadline zero and still reports debt.

Mutation ordering remains global across ARM, OPEN, DATA, ACK, CANCEL, DISARM and
legacy TX. Exact retained replays precede stale-request refusal and never repeat
RF. Reserve/write one DATA mutation at a time; allocate ACK mutations only after
older reserved DATA requests have been written or settled unsent. Do not
pre-reserve a train's IDs then interleave a newer ACK ahead of those writes.

## Clock, RX and closure

Capture host send/receive times around each CLOCK response. Reject a reversed
clock or an RTT over 50 ms. The explicit rate assumption is at least 0.99 MCU
microseconds per host microsecond. Map the original host authority end as MCU
snapshot plus floor(0.99 times remaining host microseconds at reply), less 20 ms
margin; also cap by ARM end. This rate conversion covers the whole OPEN horizon.
Every new burst uses a fresh CLOCK observation and tightens
against the original OPEN cap and current host authority end. Its common
deadline is at most snapshot + 1,980,000 us. No existing deadline is recomputed
upward. The reply-time mapping is already conservative for sampling latency;
the RTT bound is an envelope check. A fresh preflight must retain boot-bound
bracketed clock observations about ten seconds apart and check their rate
interval against the stated bound. Such observations are evidence of the
current setup, not a guarantee of future oscillator behavior.

Do not issue while RX_DONE evidence is pending or output is blocked. Drain RX
again at standby before touching the TX FIFO. Retain at least 5 ms receive dwell
between DATA operations, and let a detected valid header finish or time out
before the next claim. After the selected four, eight or twelve admissions, or an empty queue at RF completion,
retain at least 100 ms reverse listen. The existing host
coalesces ACKs for that finite admitted train; do not move ACK snapshots into the
queue. Neither receive dwell nor reverse listen extends the original authority.
Both floors begin only after checked RX restart succeeds. If a never-issued
suffix expires after a prior completion, promote that completion to a full
100 ms tail measured from its successful RX restart. Exact release or a new
OPEN cannot erase the remaining floor. Failed rearm still fences transmission.
The 100 ms floor admits the reviewed 70-byte SF7/BW500 ACK estimate (32.064 ms)
plus 60 ms of host allowance. An active header still delays a claim past that
floor, and Linux must authenticate ACK progress before granting new DATA credit.
This avoids retaining the earlier 200 ms minimum after an ACK has already
arrived. It is a source timing choice awaiting RF qualification.

Host routing is keyed by physical request and accepts events while other serial
commands wait. Durable reservation includes immutable queue metadata before any
write. Queue acceptance leaves the attempt RESERVED. Commit physical terminal
settlement before sending terminal ACK. Keep physical records after peer ACK or
transport retirement; suppress duplicate pending DATA by flow/generation/sequence
domain and verify exact plaintext digest before sealing another ciphertext.

Build queue-aware retry/profile bounds before constructing the authority and
frozen scheduler. No second handover callback occurs at RF_DONE. Successful
closure requires every physical result settled, every release confirmed, and
STATUS showing no pending/retained/active/containment work. Checked DISARM still
closes the radio in cleanup. Reads, settlement, exact release and containment can
finish after RF authority expires, but cannot start new RF.

Restart retains the existing RESERVED→UNKNOWN and sticky host fence rule. Do not
resume queued ciphertext or upgrade recovered UNKNOWN from a later report.
Evidence and containment may still be reconciled through the held exact owner.
Firmware defaults to queue-closed. Hardware comparison must preserve preflash
debt and use fresh finite deployment/RF authority; compare legacy and opt-in
transfers with the same rebuilt firmware before inferring mode gains.
