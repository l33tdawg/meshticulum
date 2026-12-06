# Authenticated fast turn-end reverse guard

This alpha.6 implementation adds policy v12 and capability `MBT4` for an explicit
SF5 train32 flow that has already admitted the authenticated DATA turn-end
feature. It reduces only the native reverse guard after the exact DATA packet
marked as the train tail, from 100 ms to 20 ms. Every other guard is unchanged.

Two independent physical 64 KiB samples used firmware `mtb1-ec9c9d2178` and
completed from sender process startup through authenticated receipt at
**4,003.905** and **4,059.722 useful B/s**. Receiver assembly verified the
whole file in both runs. Zero retransmissions, duplicate flow events, recovered
UNKNOWNs, fences or new receive drops were observed. See the
[release benchmark](../benchmarks/2026-12-06-alpha6-fast-turn/README.md).

The host selects the reduced guard before the serial DATA command. The MCU
binds that request to the already-open token, original deadline, train32
position and exact ciphertext descriptor. It applies the shorter guard only if
that same request reaches `RF_DONE` and is the actual tail after its queue
check. Ordinary DATA, a packet followed by queued work, a replacement tail,
loss, refusal, uncertain write, replay, cancellation or any older capability
retains the 100 ms reverse floor. The fast-tail binding is local scheduling
evidence; it is not authentication of the encrypted outer packet.

The 5 ms inter-packet receive interval, 2 s autonomous hold, 100 ms start
guard, queue depth eight, host pending limit three, immutable packet
reservation and original application deadline are unchanged. Normal DATA,
ACK, retry, debt, flow and frozen-flow bytes are unchanged. Both peers must
admit the matching v2 turn-end capability and identical v12 policy in the
route-bound grant.

The MCU loop also waits with microsecond precision when an admitted queue is
less than one tick from its existing start boundary. It still services serial
and radio interrupts at least once per millisecond and does not bring either
the 5 ms receive interval or the authenticated reverse guard forward.

Firmware preparation applies the exact hash-checked `fast-turn-end.patch`
only with `--fast-turn-end`. The default application remains byte-identical
to the installed `mtb1-9179828658` source identity. The fast application has
its own identity and still requires a separately authorized installation and
physical run.

## Alpha.5 hypothesis and Alpha.6 result

The retained Alpha.5 64 KiB trace completed 65,536 useful bytes in
17.439448 seconds. It recorded 14 authenticated end markers and 13 intervening
reverse-turn delays of approximately 102 ms. The final authenticated receipt
does not wait for the post-ACK reverse window.

Replacing 13 of those 100 ms guards with 20 ms would remove 1.040 seconds in
the ideal case, projecting 16.399448 seconds or about 3,996 B/s. This is below
4,000 B/s by itself. The experiment therefore records an association target,
not a claimed threshold crossing. Removing the six observed retransmissions or
reducing host startup and marker-to-ACK work can supply the remaining small
margin. A physical run must measure the combined result.

That historical calculation was not a throughput result. Alpha.6 subsequently
combined the exact-tail guard with installed-wheel startup, authenticated
launch alignment and a microsecond wait to an already admitted MCU start
boundary. The measured result clears 4,000 B/s in both retained samples while
retaining every receive and reverse floor.

## Source controls

The exact native test verifies:

- old firmware refuses the fast-turn selector before mutation;
- `MBT4` advertises 20 ms and the fast OPEN binds it;
- normal DATA keeps the 100 ms floor;
- only the exact final marked request receives the 20 ms floor;
- an earlier marked request followed by queued DATA does not shorten its tail;
- replay and command shape remain exact;
- the next OPEN cannot erase the resulting floor;
- queue-eight, host-pending-three and original deadlines remain enforced.

Real encrypted composition tests verify the v2 grant binding, v12 policy,
turn-end marker coverage, loss fallback and frozen-flow source pins. These are
source controls only. No RF execution, firmware installation or performance
qualification is implied.
