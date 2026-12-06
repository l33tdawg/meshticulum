# Transport-session provisioning

`meshticulum-transport-provision` creates the two local grant directories used
by `MessageSession`. It is a filesystem tool: it does not contact a radio,
enroll a peer, discover a station, approve an antenna or prove a host fact.

## Inputs

You need:

- independent initiator and responder `PeerID` values;
- each endpoint's current host boot UUID;
- the exact radio profile for both endpoints;
- a country and explicitly reviewed antenna confirmation;
- original issue time and a finite duration;
- message, byte and frame budgets.

Read each host boot UUID locally:

```sh
cat /proc/sys/kernel/random/boot_id
```

Write the shared radio profile as a private JSON object. Use mode `0600` or
`0400`, owner-only:

```sh
sudo chown root:root radio-profile.json
sudo chmod 600 radio-profile.json
```

For LoRa, the object contains the existing seven `RadioProfile` fields. For
GFSK125 or GFSK250, pass the corresponding `--radio-modem` selector and that
profile's exact fields. Profile validation constructs and encodes the admitted
profile before any grant is published.

## Create both endpoints

Use the provisioning executable from the same virtual environment that will
run the endpoint, and run it under the endpoint's effective account. The USB
and HAT example below runs as root, so this example uses the root-owned profile
and `sudo`:

```sh
sudo /path/to/meshticulum-venv/bin/meshticulum-transport-provision create \
  --output /secure/handoff/ehn-pair-20261203 \
  --initiator-unit ehn-a \
  --responder-unit ehn-b \
  --initiator-chain ehn-private \
  --initiator-agent "$INITIATOR_AGENT_ID" \
  --responder-chain ehn-private \
  --responder-agent "$RESPONDER_AGENT_ID" \
  --initiator-boot-id "$INITIATOR_BOOT_ID" \
  --responder-boot-id "$RESPONDER_BOOT_ID" \
  --profile-json radio-profile.json \
  --country MY \
  --antenna-confirmed \
  --duration-seconds 600 \
  --max-message-bytes 4096 \
  --max-messages 128 \
  --max-total-bytes 1048576 \
  --max-frames 2048
```

`--antenna-confirmed` is a claim entered only after the physical antenna and
regional configuration have been reviewed for each endpoint. The command does
not verify that claim.

The output is created only if it does not already exist:

```text
ehn-pair-20261203/
  PROVISIONING.json
  initiator/
    grant.json       0600
    secret.bin       0600
    active           0600
  responder/
    grant.json       0600
    secret.bin       0600
    active           0600
```

The directory must be created under an owner-private parent. Both
`secret.bin` files contain the same fresh 32-byte pairwise secret. The secret
is not printed and is not included in `PROVISIONING.json`.

Provision as the same effective account that will run the endpoint. The public
radio example needs `sudo` for the device, so its private profile, grant
directory and grant files must be root-owned with no group or other access.
If the endpoint runs under a dedicated non-root device owner instead, use that
same account for provisioning and runtime.

The command writes a staging directory and renames it into place only after all
files fsync. On failure it removes only its newly created staging directory.

## Handoff

Move the initiator directory only to the initiator machine and the responder
directory only to the responder machine through a protected management
channel. Do not send both directories to one completed appliance.

After transfer, install the receiving directory for the runtime owner. For the
root-run USB/HAT example:

```sh
sudo chown -R root:root /secure/node/responder
sudo chmod 700 /secure/node/responder
sudo chmod 600 \
  /secure/node/responder/grant.json \
  /secure/node/responder/secret.bin \
  /secure/node/responder/active
```

Before starting the message service, verify on each host:

```sh
sudo stat -c '%a %U %n' grant.json secret.bin active
sudo sha256sum grant.json
sudo /path/to/meshticulum-venv/bin/meshticulum-transport-provision inspect \
  --directory .
```

The `grant.json` hash must match the corresponding hash in
`PROVISIONING.json`. The secret file must remain `0600`. A copied alias,
different secret or changed plan is not a replacement grant.

`inspect` is read-only and does not create `started`, open a radio or consume
the grant.

## Run one fabric connection

Start the responder first, then the initiator:

```sh
# Responder
sudo /path/to/meshticulum-venv/bin/python examples/fabric_service.py \
  --grant-directory ./responder --grant-sha256 "$RESPONDER_GRANT_SHA256" \
  --fabric-service beta-echo --request-output received-request.json ...

# Initiator
sudo /path/to/meshticulum-venv/bin/python examples/fabric_service.py \
  --grant-directory ./initiator --grant-sha256 "$INITIATOR_GRANT_SHA256" \
  --fabric-service beta-echo \
  --request request.json --response-output received-response.json ...
```

See [Beta.1 application transport](BETA1_TRANSPORT.md) and the
[connection fabric](FABRIC.md) for common hardware arguments, radio ownership
and delivery boundaries.

## Revoke

Retire one endpoint grant without deleting its evidence:

```sh
sudo /path/to/meshticulum-venv/bin/meshticulum-transport-provision revoke \
  --directory ./initiator
```

The command takes the grant's exclusive lock, changes `active` to
`retired\n`, and fsyncs it. Preserve `grant.json`, `secret.bin`, attempt
journals and replay state for audit according to local retention policy.

## Rotation and recovery

- Create a new output directory for every new session. Never overwrite or reuse
  a consumed grant directory.
- Do not copy `started`, `attempts.db`, `wire.db` or journal owner files into a
  new grant.
- An `UNKNOWN` device outcome remains charged and fences that worker. Do not
  “fix” it by deleting the journal. Record the evidence, retire the grant and
  follow the owner's recovery procedure.
- A fresh grant after expiry creates new wire state; it does not restore or
  refund the old operation.
- Revoke both sides when retiring a session, even if one side never transmitted.

## Current limits

- This command does not provision the operating system, device permissions or
  firmware.
- It does not prove that either boot UUID is current after handoff. The
  receiving runtime checks the live boot identity when it opens the grant.
- It does not pre-authorize one exact message digest. The session plan instead
  authorizes an explicit count, size and total-byte budget under one expiry.
  Every flow still requires live peer, profile, route, owner, replay and
  deadline checks.
