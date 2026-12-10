# Beta.2 direct two-node deployment

Beta.2 is ready for a direct two-node routed-IP implementation. It carries
ordinary IPv4 and IPv6 packets through a Linux TUN over the authenticated
beta.1 radio session.

This runbook covers a supported direct A-B deployment. It does not establish a
physical A-B-C multi-hop route, field range, production supervision or HAT
qualification.

## Definition of ready

Use two owned and independently managed Linux radio endpoints. For each unit:

- install the exact `1.0.0b2` wheel and retain the matching source archive;
- record the current firmware identity and Linux boot ID;
- provision one endpoint of a paired `meshticulum.transport-session.v1` grant;
- retain a radio admission with confirmed frequency, power and antenna;
- keep the radio device exclusive to the service process;
- install the endpoint grant, admission and firmware identity in owner-private
  storage.

The physical acceptance retained by the beta.2 release used two Heltec V4 USB
radios. The Orange Pi SX1262 HAT path remains source-supported but physically
unqualified.

## 1. Install

```sh
export BETA2_ROOT="$HOME/meshticulum-beta2"
install -d -m 700 "$BETA2_ROOT"
python3 -m venv "$BETA2_ROOT/venv"
"$BETA2_ROOT/venv/bin/python" -m pip install \
  /secure/meshticulum-1.0.0b2-py3-none-any.whl
tar -xzf /secure/meshticulum-1.0.0b2.tar.gz -C "$BETA2_ROOT"
cd "$BETA2_ROOT/meshticulum-1.0.0b2"
```

Verify the source and artifacts with the release `SHA256SUMS` before
installation.

## 2. Create overlay configurations

Use stable local application node IDs. The node ID in each routing config must
match that endpoint grant's agent ID.

Node A:

```sh
meshticulum-ip init --config /secure/node/node-a.json --node-id "$NODE_A_ID"
meshticulum-ip address add --config /secure/node/node-a.json 10.44.0.1
meshticulum-ip address add --config /secure/node/node-a.json fd44::a
meshticulum-ip route add --config /secure/node/node-a.json 10.44.0.2/32 \
  --link a-b --next-hop "$NODE_B_ID"
meshticulum-ip route add --config /secure/node/node-a.json fd44::b/128 \
  --link a-b --next-hop "$NODE_B_ID"
```

Node B starts with local addresses and no static route to A. Its dynamic route
channel learns A's prefixes:

```sh
meshticulum-ip init --config /secure/node/node-b.json --node-id "$NODE_B_ID"
meshticulum-ip address add --config /secure/node/node-b.json 10.44.0.2
meshticulum-ip address add --config /secure/node/node-b.json fd44::b
```

See [transport provisioning](TRANSPORT_PROVISIONING.md) for paired grant
creation, expiry, revocation and private-file requirements.

## 3. Start the radio services

Start Unit B first, then start Unit A promptly. The transport startup handshake
is bounded; a long gap can expire the startup grant and retain attempt debt.

Responder B:

```sh
sudo env PYTHONPATH=src:examples "$BETA2_ROOT/venv/bin/python" \
  examples/ip_radio_service.py \
  --config /secure/node/node-b.json \
  --tun-name mtc0 --configure-tun --mtu 1500 \
  --link-id b-a --dynamic-routes --install-learned-routes \
  --duration-seconds 60 \
  --grant-directory /secure/node/responder \
  --grant-sha256 "$NODE_B_GRANT_SHA256" \
  --admission /secure/node/admission.json \
  --admission-sha256 "$ADMISSION_SHA256" \
  --firmware-source /secure/node/firmware-identity.json \
  --firmware-source-sha256 "$FIRMWARE_IDENTITY_SHA256" \
  --unit "$NODE_B_UNIT" --interface usb \
  --device /dev/serial/by-id/"$NODE_B_USB_BY_ID" \
  --usb-serial "$NODE_B_USB_SERIAL" \
  > /secure/node/evidence/responder.json
```

Initiator A:

```sh
sudo env PYTHONPATH=src:examples "$BETA2_ROOT/venv/bin/python" \
  examples/ip_radio_service.py \
  --config /secure/node/node-a.json \
  --tun-name mtc0 --configure-tun --mtu 1500 \
  --link-id a-b --dynamic-routes --install-learned-routes \
  --duration-seconds 60 \
  --grant-directory /secure/node/initiator \
  --grant-sha256 "$NODE_A_GRANT_SHA256" \
  --admission /secure/node/admission.json \
  --admission-sha256 "$ADMISSION_SHA256" \
  --firmware-source /secure/node/firmware-identity.json \
  --firmware-source-sha256 "$FIRMWARE_IDENTITY_SHA256" \
  --unit "$NODE_A_UNIT" --interface usb \
  --device /dev/serial/by-id/"$NODE_A_USB_BY_ID" \
  --usb-serial "$NODE_A_USB_SERIAL" \
  > /secure/node/evidence/initiator.json
```

Both endpoints must select `--dynamic-routes`. The service opens a separate
`mrta` channel over the same admitted radio session and installs learned
prefixes into the Linux route table.

## 4. Exercise the direct route

While both bounded services are live:

```sh
ping -c 5 10.44.0.2
ping -6 -c 5 fd44::b
curl --max-time 30 'http://[fd44::b]/'
```

Use the actual services and addresses assigned on the endpoints. Retain the
command output, source and destination addresses, firmware identities and
packet/attempt snapshots.

For a diagnostic through the ordinary kernel path:

```sh
meshticulum-ping --system-ping \
  --source fd44::a --destination fd44::b --count 5 --json
```

## 5. Verify endpoint records

```sh
"$BETA2_ROOT/venv/bin/python" tools/verify_ip_radio_acceptance.py \
  /secure/node/evidence/initiator.json \
  /secure/node/evidence/responder.json \
  --source-commit "$MESHTICULUM_COMMIT" \
  --output /secure/node/evidence/acceptance.json
```

The verifier checks matching sessions, grants, firmware/profile metadata,
crossed MRT1 packet accounting, TUN delivery, closed channels, completed
transports, unfenced journals and cleanup.

## 6. Stop and retain evidence

The service owns a non-persistent `mtc0` interface. After exit:

```sh
ip link show mtc0
pgrep -af ip_radio_service.py
```

Both commands should find nothing. Revoke consumed endpoint grants under the
application's reviewed lifecycle policy. Do not delete failed runs, attempt
databases or retained debt.

## Supported scope

Beta.2 is suitable for a real direct two-node deployment with:

- kernel IPv4 and IPv6 routing;
- dynamic learned routes and Linux route installation;
- direct-neighbour route advertisements, expiry and withdrawal;
- ICMP ping and ordinary TCP/HTTP applications;
- explicit 1280-1500 byte TUN MTU and fail-closed oversize handling.

Beta.2 does not claim:

- physical three-node A-B-C forwarding;
- sustained loss/restart or route-withdrawal recovery;
- fragmentation, reassembly or ICMP Path MTU discovery;
- NAT, DHCP, DNS or internet egress;
- multicast/broadcast forwarding;
- field range, sustained throughput or energy qualification;
- production service supervision or HAT physical qualification.
