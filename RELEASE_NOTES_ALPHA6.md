# Meshticulum 1.0.0-alpha.6

Alpha.6 is an experimental public alpha for authenticated transport over
small radios and verified resources across mixed networks.

## Measured fast turn

Two independent 65,536-byte Unit B sender -> Unit A receiver transfers
completed from sender process startup through authenticated receipt at:

| Sample | Time | Useful encrypted goodput |
| --- | ---: | ---: |
| 1 | 16.368020 s | **4,003.905 B/s** |
| 2 | 16.142976 s | **4,059.722 B/s** |

Both used SF5/BW500, CR4/5, 921.375 MHz, a 32-symbol preamble and sync word
18. Unit A independently assembled and verified the complete file with SHA-256
`340b616122593d65bbc1ea98e9a8f51cc91dfba631a9424711d6054c33f17137`.

Every run queued 340 DATA frames and used 11 authenticated fast tails. There
were zero DATA retransmissions, duplicate flow events, recovered UNKNOWNs,
fences or new native receive drops. Both endpoint children exited zero without
forced cleanup inside the original scope.

## What changed

- Opt-in policy v12 and capability `MBT4` select a 20 ms reverse guard only
  after the exact authenticated final DATA request.
- Every ordinary DATA path retains the 100 ms reverse floor.
- Queue depth eight, host-pending three, the 5 ms receive interval, original
  deadlines, crypto, replay, durable debt and frozen flow semantics remain.
- The sender startup path uses the installed wheel, avoids unused HAT imports,
  aligns a ready receiver before process launch and waits with microsecond
  precision to an already admitted MCU start boundary.
- Release wheels and source archives are normalized from the release commit's
  `SOURCE_DATE_EPOCH`; the wheel normalizer verifies `RECORD` before rewriting
  ZIP metadata.

## Install and test

Use Python 3.11 or newer and a normal virtual environment:

```sh
python -m venv .venv
.venv/bin/pip install ./meshticulum-1.0.0a6-py3-none-any.whl
.venv/bin/python -c "import meshticulum; print(meshticulum.__version__)"
```

The matching sender firmware is `mtb1-ec9c9d2178`. Do not flash a board without
an independently pinned current image, compatible partition/OTA layout and
retained exact-range rollback. See `docs/FLASHING.md` and `docs/TESTER_GUIDE.md`.

## Scope

This is a two-sample near-bench qualification, not a sustained-capacity,
field-range, energy or EIRP measurement. It does not activate private
production, LoRa/IP routing, MeshCore compatibility or autonomous operation.
Historical failures, unknown costs and cumulative debt remain retained.

Full measurement identities and hashes:
`benchmarks/2026-12-06-alpha6-fast-turn/`.
