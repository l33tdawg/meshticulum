# Beta.1 two-node deployment

This is the shortest supported path from two owned radio endpoints to an
authenticated MFP1 named service and ordered connection over MTP1. It is a
deployment line runbook, not RF permission or a production acceptance receipt.

## What beta.1 can deploy

Beta.1 supports one initiator and one responder over a direct admitted radio
path. MFP1 provides named services, multiplexed ordered channels, receive
windows, FIN and RESET over sequential MTP1 turns. The same worker, pairwise
secret, replay store and attempt journal remain exclusive to that session
across both directions.

Supported source paths are:

| Path | Initiator | Responder |
| --- | --- | --- |
| USB/Heltec | Heltec V4 over USB | Heltec V4 over USB |
| HAT/Heltec | Orange Pi 5 Plus SX1262 HAT | Heltec V4 over USB |

The HAT path is board-specific. Matching the SX1262 chip alone is insufficient.
The XIAO target remains build-only until its physical acceptance closes.

## Definition of ready

Steve has a real two-node beta path when all of these are true:

1. Both endpoints run an independently recorded firmware identity and build.
2. Both hosts read their current Linux boot IDs.
3. A paired grant is created once and split to the two hosts over a protected
   management channel.
4. The responder starts first and the initiator second.
5. The initiator opens a named fabric service, sends ordered bytes and receives
   the complete response.
6. The responder records and publishes the received request under its local
   policy.
7. Both endpoint children disarm, close descriptors and exit cleanly.
8. `tools/verify_fabric_acceptance.py` accepts the two endpoint records.
9. Fresh expired and revoked grants refuse before transmit.
10. A loss/retry case remains retained as evidence.

Source tests and loopback exchange are prerequisite controls, not the radio
acceptance in steps 4 through 10.

## 1. Install the candidate and source examples

Use Python 3.11 or later on each Linux endpoint:

```sh
export BETA_ROOT="$HOME/meshticulum-beta1"
install -d -m 700 "$BETA_ROOT"
python3 -m venv "$BETA_ROOT/venv"
"$BETA_ROOT/venv/bin/python" -m pip install \
  /secure/meshticulum-1.0.0b1-py3-none-any.whl
tar -xzf /secure/meshticulum-1.0.0b1.tar.gz -C "$BETA_ROOT"
cd "$BETA_ROOT/meshticulum-1.0.0b1"
```

The hardware examples are checkout files, not installed console commands.
Keep the source archive and release commit with the endpoint evidence.

Run the no-hardware control first:

```sh
PYTHONPATH=src:examples "$BETA_ROOT/venv/bin/python" \
  examples/message_service_loopback.py
PYTHONPATH=src:examples "$BETA_ROOT/venv/bin/python" \
  examples/fabric_loopback.py
```

The first command must produce one correlated JSON response. The second must
open two named-service channels and return both ordered results. Neither
imports a radio driver or opens a device.

## 2. Record the radio firmware

Build the selected target from the pinned recipe and retain `SOURCE.json`,
`evidence/BUILD.json`, the application binary, ELF, map, bootloader and
partition file. Flash only a board whose exact layout and rollback are known.

Create the compact firmware identity used by the hardware example:

```sh
mkdir -m 700 firmware-identity
PYTHONPATH=src:examples "$BETA_ROOT/venv/bin/python" examples/radio_file.py \
  firmware-identity \
  --firmware-source /secure/build/SOURCE.json \
  --firmware-source-sha256 "$SOURCE_SHA256" \
  --output firmware-identity/identity.json
```

Retain the printed identity and file hash. Beta.1 changes the host application
layer, not the firmware wire protocol. Alpha.6 r2 includes one experimental
Heltec V4 sender image and rollback, but it does not publish the exact receiver
image used in the Alpha.6 benchmark or a matched two-endpoint firmware bundle.

## 3. Create the two application peer IDs

If the application already owns 32-byte identity identifiers, use those. For a
self-contained beta exercise, create one unique 32-byte identifier on each
host and record its provenance:

```sh
python3 -c 'import secrets; print(secrets.token_hex(32))'
```

Use a stable application chain name such as `ehn-private` and assign one result
to each endpoint. These values pin the two participants in the grant. They are
not a replacement for an application certificate, key-enrollment system or
proof of a human operator. A relay-safe private envelope remains an
application-layer responsibility.

## 4. Prepare the radio profile and admission

The included SF5/BW500 files are examples for the recorded 902-928 MHz bench
path:

- `examples/beta1/radio-profile-sf5-bw500.json`
- `examples/beta1/admission-sf5-bw500-my.json`

Copy and review them for the actual country, antenna, power and waveform. Make
the working files owner-private:

```sh
sudo install -d -o root -g root -m 700 "$BETA_ROOT/handoff"
sudo install -o root -g root -m 600 \
  examples/beta1/radio-profile-sf5-bw500.json \
  "$BETA_ROOT/handoff/radio-profile.json"
sudo install -o root -g root -m 600 \
  examples/beta1/admission-sf5-bw500-my.json \
  "$BETA_ROOT/handoff/admission.json"
sudo sha256sum "$BETA_ROOT/handoff/radio-profile.json" \
  "$BETA_ROOT/handoff/admission.json"
```

`--antenna-confirmed` is an operator assertion, not a program check. Use it only
after confirming the physical antenna and regional rules at both endpoints.

## 5. Provision one paired session

Read each current host boot identity:

```sh
cat /proc/sys/kernel/random/boot_id
```

Create one output directory under an owner-private parent:

```sh
sudo "$BETA_ROOT/venv/bin/meshticulum-transport-provision" create \
  --output "$BETA_ROOT/handoff/beta1-pair-20261206" \
  --initiator-unit beta-node-a \
  --responder-unit beta-node-b \
  --initiator-chain ehn-private \
  --initiator-agent "$NODE_A_AGENT_ID" \
  --responder-chain ehn-private \
  --responder-agent "$NODE_B_AGENT_ID" \
  --initiator-boot-id "$NODE_A_BOOT_ID" \
  --responder-boot-id "$NODE_B_BOOT_ID" \
  --profile-json "$BETA_ROOT/handoff/radio-profile.json" \
  --country MY \
  --antenna-confirmed \
  --duration-seconds 600 \
  --max-message-bytes 4096 \
  --max-messages 128 \
  --max-total-bytes 1048576 \
  --max-frames 2048
```

Move only `initiator/` to node A and only `responder/` to node B. Verify each
side before use:

```sh
sudo stat -c '%a %U %n' grant.json secret.bin active
sudo sha256sum grant.json
sudo "$BETA_ROOT/venv/bin/meshticulum-transport-provision" inspect \
  --directory .
```

The local `grant.json` hash must match `PROVISIONING.json`. Do not copy both
complete endpoint directories to one appliance. Do not reuse a consumed grant.
The grant directory and all three files must be owned by the account that runs
`fabric_service.py`. The examples use `sudo` for the radio device, so install
the endpoint directory root-owned with mode `0700` and its files mode `0600`.

Install the shared admission and the endpoint's compact firmware identity into
the root-private state directory on each appliance only:

```sh
sudo install -d -o root -g root -m 700 \
  /secure/node /secure/node/firmware-identity
sudo install -o root -g root -m 600 \
  /secure/handoff/admission.json /secure/node/admission.json
sudo install -o root -g root -m 600 \
  /secure/firmware-identity/identity.json \
  /secure/node/firmware-identity/identity.json
```

Use the exact firmware identity produced from that endpoint's recorded build.
Do not copy one endpoint's image identity to the other endpoint.

## 6. Start responder, then initiator

Create the request body in the initiator's private state directory. The
included `examples/beta1/request.json` is a safe offline example. The responder
registers the same service name and echoes each accepted DATA frame; production
applications replace that callback with messaging or HTTP-style handlers.

Create a user-private evidence directory for the commands' JSON stdout. The
received request and response bodies are published separately by the root-run
service under its private state directory.

```sh
install -d -m 700 "$BETA_ROOT/evidence"
```

Responder:

```sh
sudo env PYTHONPATH=src:examples "$BETA_ROOT/venv/bin/python" \
  examples/fabric_service.py \
  --grant-directory /secure/node/responder \
  --grant-sha256 "$RESPONDER_GRANT_SHA256" \
  --admission /secure/node/admission.json \
  --admission-sha256 "$ADMISSION_SHA256" \
  --firmware-source /secure/node/firmware-identity/identity.json \
  --firmware-source-sha256 "$FIRMWARE_IDENTITY_SHA256" \
  --unit beta-node-b --interface usb \
  --device /dev/serial/by-id/... --usb-serial "$NODE_B_USB_SERIAL" \
  --fabric-service beta-echo \
  --content-type application/json \
  --request-output /secure/node/received-request.json \
  > "$BETA_ROOT/evidence/responder-result.json"
```

Initiator:

```sh
sudo env PYTHONPATH=src:examples "$BETA_ROOT/venv/bin/python" \
  examples/fabric_service.py \
  --grant-directory /secure/node/initiator \
  --grant-sha256 "$INITIATOR_GRANT_SHA256" \
  --admission /secure/node/admission.json \
  --admission-sha256 "$ADMISSION_SHA256" \
  --firmware-source /secure/node/firmware-identity/identity.json \
  --firmware-source-sha256 "$FIRMWARE_IDENTITY_SHA256" \
  --unit beta-node-a --interface usb \
  --device /dev/serial/by-id/... --usb-serial "$NODE_A_USB_SERIAL" \
  --fabric-service beta-echo \
  --content-type application/json \
  --request /secure/node/request.json \
  --response-output /secure/node/received-response.json \
  > "$BETA_ROOT/evidence/initiator-result.json"
```

For the HAT initiator, use `--interface hat` and the reviewed `--hat-spi-hz`
selection instead of the USB device arguments. Both commands may transmit DATA
or ACKs. Start the responder first and keep exclusive ownership for the full
original window.

## 7. Verify the exchange

```sh
"$BETA_ROOT/venv/bin/python" tools/verify_fabric_acceptance.py \
  "$BETA_ROOT/evidence/initiator-result.json" \
  "$BETA_ROOT/evidence/responder-result.json" \
  --source-commit "$MESHTICULUM_COMMIT" \
  --output "$BETA_ROOT/evidence/acceptance.json"
```

Retain both raw endpoint results, the response/request bodies and the acceptance
receipt. The receipt is a local consistency check, not a signed hardware
attestation.

## 8. Refusal and cleanup controls

Use fresh grants for these checks; never edit a consumed plan:

- let one unspent grant expire and require refusal before transmit;
- revoke one fresh grant and require refusal;
- retain one injected or naturally observed loss/retry exchange;
- require both endpoint jobs to disarm, close descriptors and exit.

Revoke retired endpoint grants without deleting their evidence:

```sh
sudo "$BETA_ROOT/venv/bin/meshticulum-transport-provision" revoke \
  --directory /secure/node/initiator
sudo "$BETA_ROOT/venv/bin/meshticulum-transport-provision" revoke \
  --directory /secure/node/responder
```

## Current beta boundaries

MFP1 multiplexes logical connections over sequential MTP1 turns. It is not a
kernel TCP socket, transparent IP, TUN, DHCP, DNS, NAT or a routing daemon. It
has no concurrent radio transmissions, discovery, relay routing, autonomous
retry campaign or MeshCore/Reticulum wire compatibility. The pairwise
pre-shared session model does not supply forward secrecy or automated
enrollment. Applications needing relay-safe private content must layer a
suitable recipient-encrypted envelope.

The beta tag remains blocked until the two endpoint records pass the acceptance
verifier, loss/expiry/revocation controls close, and the owner approves the
exact source and artifact hashes.
