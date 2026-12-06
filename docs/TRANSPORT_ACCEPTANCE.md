# MFP1 fabric hardware acceptance

The source suite and loopback transfers do not qualify a radio path. Beta.1
requires two endpoint records from the exact release candidate and a
mechanically verified named-service connection over MTP1.

The operator must first obtain a separate finite RF authorization, exclusive
device ownership, approved grants, current boot IDs and bounded cleanup.
Nothing in this document grants RF authority.

## Required pairs

Run at least:

| Pair | Initiator | Responder |
| --- | --- | --- |
| 1 | Heltec V4 over USB | Heltec V4 over USB |
| 2 | Orange Pi 5 Plus SX1262 HAT | Heltec V4 over USB |

Use fresh grants and a fresh radio window for each pair. Do not reuse paid
attempt budgets or an expired plan.

Also retain:

- one injected or naturally observed loss/retry exchange;
- one expired grant refusal;
- one revoked grant refusal;
- successful bounded disarm and descriptor cleanup for every endpoint.

## Run and retain endpoint records

Start the responder, then the initiator. Redirect each JSON result to a
separate owner-private file:

```sh
python examples/fabric_service.py ... > initiator-result.json
python examples/fabric_service.py ... > responder-result.json
```

The result records include:

- package version;
- local grant hash and the shared grant digest;
- session and generation IDs;
- unit, boot and exact peer IDs;
- profile and firmware identity;
- fabric service name and channel ID;
- ordered request/response byte offsets, sizes, content types and hashes;
- channel state including clean FIN closure;
- local attempt journal summary;
- transport and fabric snapshots;
- proof that every cleanup callback completed.

USB serial values are not written directly; their SHA-256 is retained as a
device-identity check.

## Verify the pair

```sh
python tools/verify_fabric_acceptance.py \
  initiator-result.json \
  responder-result.json \
  --source-commit "$MESHTICULUM_COMMIT" \
  --output acceptance.json
```

The verifier requires:

- initiator and responder roles with distinct units;
- identical package, grant digest, session/generation, peer and profile;
- independent exact firmware identities for each endpoint;
- matching service name, channel ID, request/response bytes, content types and
  hashes;
- a closed channel on both endpoints with no reset reason;
- a completed transport on both endpoints;
- positive attempt evidence with no worker fence;
- successful cleanup on both endpoints;
- distinct USB serial hashes when both endpoints use USB.

It creates `acceptance.json` once with owner-only permissions and prints its
SHA-256. The record contains canonical hashes of both input records and labels
the source commit as a claim. It is a local consistency check, not a signed
device attestation; retain the operator, device, command, admission and
reviewer chain alongside it.

## Release use

Retain the two raw endpoint records and the acceptance receipt together. The
acceptance receipt belongs in the release evidence, but does not itself
authorize publication. A separate owner go/no-go decision remains required.

Failures remain evidence. Do not delete a failed run or overwrite its records.
Revoke consumed grants and create fresh resources for a retry.
