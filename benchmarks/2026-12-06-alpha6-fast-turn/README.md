# Alpha.6 authenticated 4 kB/s fast-turn qualification

Two independent Unit B sender -> Unit A receiver transfers used the exact
runtime source commit `357c100ed48014ae22abe180b786326564e3a768`, Unit B
firmware `mtb1-ec9c9d2178` and Unit A firmware `mtb1-86f7307b7c`.

The profile was SF5/BW500, CR4/5, 921.375 MHz, 32-symbol preamble, sync word
18 and 0 dBm requested chip power. Each sample transferred the same fresh
65,536-byte file with SHA-256
`340b616122593d65bbc1ea98e9a8f51cc91dfba631a9424711d6054c33f17137`.

| Sample | Scope SHA-256 | Sender startup -> receipt | Useful goodput | Queue -> receipt |
| --- | --- | ---: | ---: | ---: |
| 1 | `873d88e8ecbb845baa11677ed0ad2c2ea065874e81768555f1a611e59d98f368` | 16.368020 s | **4,003.905 B/s** | 4,090.404 B/s |
| 2 | `3c6c089a0cbb4d61e182e28dfdbac5fc228b6dec3260e62a42d2c85ed3088a05` | 16.142976 s | **4,059.722 B/s** | 4,152.400 B/s |

Both runs:

- delivered 340 queued DATA frames and used 11 authenticated fast train tails;
- completed with zero retransmissions, duplicate flow events, recovered
  UNKNOWNs, fences or new native receive drops;
- independently assembled and verified all 65,536 bytes at Unit A;
- closed both endpoint children and stayed inside the original 180-second
  scope and every immutable operation limit;
- used distinct single-use scopes and a retained 341-attempt Unit B journal.

The sender process measured from actual child-process spawn, not from
queue-submission time. The 20 ms reverse guard is selected only by the exact
authenticated final DATA request. Queue depth eight, host-pending three,
5 ms inter-packet receive dwell, original deadlines, crypto, flow, replay and
debt semantics are unchanged.

The release runtime changes only host startup imports and a microsecond wait
to an already admitted MCU start boundary. It does not bring any RF guard
forward. The broader programme still retains cumulative debt, historical
unknown outcomes, field range, energy/EIRP and sustained-distribution work.

Retained source evidence is under
`work/meshticulum-fast-turn-ab-20261206/target-{1,2}` in the SAGE Commons
workspace. Published hashes identify the exact results and flow snapshots.
