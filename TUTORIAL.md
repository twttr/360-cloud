# Tutorial: run a 360 S7 on your own cloud

This guide takes a stock 360 Smart S7 from the vendor cloud to the self-hosted
`360-cloud` service. It does not require opening the vacuum, changing its
firmware, rooting it, or factory-resetting it.

**Verified device:** 360 Smart S7. Other 360 models may use different product
IDs, commands, certificates, or app resources; see [Other 360 models](#other-360-models)
before trying them.

## 1. Understand the result

After setup:

- The robot registers with your NAS and receives a local session key.
- Cleaning, pause, docking, settings, and reboot commands travel through your
  local push service.
- Robot telemetry and maps stay on your NAS.
- The official iOS app can show the robot, battery, consumables, and live map at
  home or over Tailscale.
- Firmware updates are answered with `hasNew:0`.

360 account login, SMS, and captcha still use the real vendor service. The app
also needs its current account `pushKey` to decrypt battery and map updates.

## 2. Prerequisites

You need:

- A 360 S7 already paired and working in the official app
- A NAS or Linux server on the same LAN, with Docker and Docker Compose
- Docker macvlan support and an unused IP address on your LAN
- A way to change LAN DNS answers through your router or DNS provider
- Tailscale on the NAS and phone for remote access
- A publicly trusted TLS certificate; a Tailscale certificate is suitable
- An HTTPS inspection tool if you want to use the official app

Use your own robot, account, and network. Do not expose the service directly to
the public Internet, and do not commit `.env`, `data/`, certificates, or keys.

## 3. Collect your device and network values

Find these values before editing the configuration:

| Value | Where to find it |
| --- | --- |
| `ROBOT_SN` | Robot details in the app, its label, or a stock-cloud device request |
| `APP_QID` | Numeric `qid` in your account login response or account cookie |
| `TAILNET_IP` | `tailscale ip -4` on the NAS |
| `LAN_INTERFACE` | NAS interface connected to the LAN, commonly `eth0` |
| `LAN_SUBNET` | Your LAN network in CIDR form, such as `192.168.1.0/24` |
| `LAN_GATEWAY` | Your router's LAN address |
| `FAKE_IP` | An unused, reserved IP inside that LAN subnet |

Useful NAS commands:

```bash
ip address
ip route
tailscale ip -4
```

Reserve `FAKE_IP` in the router's DHCP settings so no other device receives it.

## 4. Download and configure the service

On the NAS:

```bash
git clone https://github.com/twttr/360-cloud.git
cd 360-cloud/fakecloud
mkdir -p data
cp .env.example .env
cp config.example.json data/config.json
chmod 600 .env
```

Edit `.env`:

```bash
nano .env
```

Example values are placeholders. Replace all of them with your own values,
especially `FAKE_IP`, `TAILNET_IP`, `ROBOT_SN`, `APP_QID`, and the LAN settings.
Generate a private PWA token with `openssl rand -hex 32` and set it as
`PWA_TOKEN`.

The supplied `data/config.json` selects the public certificate, local push
handling, app forwarding, and OTA blocking. Leave `debug_capture:false` during
normal operation.

## 5. Install the TLS certificates

The robot's bootstrap client checks that a certificate chains to a public CA,
but it does not check the certificate hostname. A certificate for your NAS's
Tailscale hostname therefore works for the redirected 360 hostname.

Enable HTTPS certificates in the Tailscale admin console, then run this on the
NAS, replacing the example hostname with the full hostname shown by
`tailscale status`:

```bash
cd 360-cloud/fakecloud
tailscale cert nas-name.tailnet-name.ts.net
```

Install the generated certificate and key under the names expected by Compose:

```bash
cp nas-name.tailnet-name.ts.net.crt le.crt
cp nas-name.tailnet-name.ts.net.key le.key
cp le.crt fakecloud.crt
cp le.key fakecloud.key
chmod 600 le.key fakecloud.key
```

`le.crt` should contain the full certificate chain. The two `fakecloud.*` files
are the local fallback pair; using another copy of the public pair is sufficient.

## 6. Start the containers

```bash
sudo docker compose up -d --build
sudo docker compose ps
sudo docker compose logs -f fakecloud
```

You should see the HTTP and TLS listeners start. Leave the service running.

For remote access, also install the temporary NAT rules:

```bash
sudo ./tailnet-dnat.sh
```

Run this script again after every NAS reboot. It forwards Tailscale ports
80/443 and DNS port 53 to the containers.

To use the local PWA, open `https://<nas>.<tailnet>.ts.net/pwa/` through
Tailscale and enter `PWA_TOKEN`. It provides live status, battery, cleaning
metrics, an interactive live map, consumables, start, pause, dock, and find-robot. On iOS, use
**Share → Add to Home Screen** to install it.

## 7. Redirect the 360 hostnames

### Home LAN

Create DNS A-record rewrites from these names to `FAKE_IP`:

```text
q.smart.360.cn
smart.360.cn
mdm.openapi.360.cn
ota5.jia.360.cn
```

Configure these records in your router or DNS provider, and make sure the robot
and phones use the resolver where the records are defined.

### Phone away from home

In the Tailscale admin console:

1. Open **DNS**.
2. Add **Split DNS** for `360.cn`.
3. Set its nameserver to `TAILNET_IP`.
4. On the iPhone, enable Tailscale and **Use Tailscale DNS**.
5. Disable any separate DNS filtering profile on the iPhone to avoid competing
   DNS routes.

This DNS configuration is for device operation. Temporarily disable it whenever
you need to perform a fresh account login.

## 8. Register the robot with your cloud

Restart the robot with a normal power-button restart. Do not use the pinhole
reset or Wi-Fi pairing reset.

If you cannot physically reach the robot, start its **Reboot/Restart device**
function in the stock app immediately before enabling the DNS overrides, then
apply the overrides while it restarts.

Watch the service log:

```bash
sudo docker compose logs -f fakecloud
```

A successful boot includes messages similar to:

```text
REGISTER -> issuing sid=... pushKey=...
list/get answered ...
robot login accepted; command channel armed
```

The robot may take a minute to complete registration. Afterward, its status and
map events should appear in the log.

## 9. Connect the official iOS app

### Capture your current app credentials

The app and robot use different push keys. `app_pushkey` and `app_sid` must match
the app's current account session; otherwise the app acknowledges packets but
cannot decrypt battery or map data.

If you do not already have these values, capture a fresh real login:

1. Temporarily disable Tailscale Split DNS and any separate DNS filtering
   profile on the iPhone so the app reaches the real 360 service.
2. Configure your HTTPS inspection tool on your computer and iPhone, including
   its iOS CA and SSL proxying for `q.smart.360.cn`, following the tool's iOS
   setup guide.
3. Force-close and reopen the app. Log out and back in if a fresh login is needed.
4. Find the `POST /common/user/login` request.
5. In its JSON response, copy `data.pushKey` and `data.sid`.

These are account credentials. Store them only in your private local state.

### Install the credentials on the NAS

Stop the service before editing the state file, because running robot telemetry
also writes it:

```bash
cd 360-cloud/fakecloud
sudo docker compose stop fakecloud
sudo nano data/state.json
```

Preserve the existing fields and add or update:

```json
"app_pushkey": "PASTE_PUSHKEY_HERE",
"app_sid": "PASTE_SID_HERE"
```

Keep the JSON valid, including commas between fields. Then start the service:

```bash
sudo docker compose start fakecloud
```

### Open the app

1. Re-enable Tailscale and its DNS on the iPhone.
2. Force-close and reopen the 360 app.
3. Open the robot page and wait about 20 seconds.
4. Check that the robot is online and that battery percentage and map appear.
5. Test a command you can safely observe, such as pause or docking.

If you log in again later and the session credentials change, repeat this step.

## 10. Test local command injection

This optional test makes the robot announce its location without starting a
cleaning cycle:

```bash
cd 360-cloud/fakecloud
printf '%s\n' '{"infoType":"21020","data":{"ctrlCode":3010}}' | \
  sudo docker compose exec -T fakecloud sh -c 'cat > /data/pushcmd.json'
```

The service reads and deletes the file within about two seconds. The robot
should acknowledge the command in the log and play its location sound.

Common command IDs include:

| Command | `infoType` and data |
| --- | --- |
| Start cleaning | `21005`, `{"mode":"smartClean","globalCleanTimes":1}` |
| Dock | `21012`, `{"cmd":"start"}` |
| Pause | `21017`, `{"cmd":"pause"}` |
| Find robot | `21020`, `{"ctrlCode":3010}` |
| Reboot | `21024`, `{"cmd":"reboot","value":1000}` |

Only send movement or cleaning commands when it is safe to operate the robot.

## 11. Maintenance

### After a NAS reboot

Docker starts the containers automatically. Restore the Tailscale NAT rules:

```bash
cd 360-cloud/fakecloud
sudo ./tailnet-dnat.sh
```

### Renew the certificate

Replace `le.crt`, `le.key`, `fakecloud.crt`, and `fakecloud.key` before the
public certificate expires, then recreate the container:

```bash
sudo docker compose up -d --build fakecloud
```

### Update the software

```bash
cd 360-cloud
git pull
cd fakecloud
sudo docker compose up -d --build
```

Your `.env`, `data/`, and certificate files are excluded from Git.

### Capture diagnostic traffic

Set `"debug_capture":true` in `data/config.json` only while investigating a
problem. Raw HTTP bodies and push frames will be written under `data/fc_logs/`.
Disable capture afterward and remove unwanted captures; map traffic can consume
disk space quickly.

## Troubleshooting

### Robot stays offline

- Check for `REGISTER` and `robot login accepted` in the log.
- Verify that all four DNS names resolve to `FAKE_IP` from the robot's network.
- Check that `le.crt` is a valid, unexpired, publicly trusted full chain.
- Reboot the robot after correcting DNS or certificates.

### App shows the robot but no battery or map

The usual cause is an outdated `app_pushkey` or `app_sid`. Capture the current
real login response, stop the container, update `data/state.json`, and start it
again. Wait about 20 seconds after reopening the robot page.

### Login, SMS, or captcha fails

Disable the 360 Split DNS override and any separate DNS filtering profile on the
iPhone, then log in through the real service. Re-enable Tailscale afterward and
update the app credentials if the login created a new session.

### App works at home but not away

- Confirm Tailscale and **Use Tailscale DNS** are enabled.
- Confirm Split DNS for `360.cn` points to `TAILNET_IP`.
- Run `tailnet-dnat.sh` on the NAS.
- Disable any separate DNS filtering profile on the phone.

### The NAS cannot test its own fakecloud address

Some macvlan configurations prevent the host from reaching its own macvlan IP.
Test from another LAN device or through the Docker bridge instead.

### App starts crashing after experimental responses

Stop changing responses and return to `config.example.json`. If cached bad data
persists, reinstalling the app clears it, but you will need to log in and capture
the resulting app credentials again.

## Rollback

1. Remove the four LAN DNS rewrites and the Tailscale `360.cn` Split DNS entry.
2. Reboot the robot normally.
3. Force-close and reopen the app.

The robot should register with the vendor cloud again. The fake cloud does not
change firmware or persistent robot settings. Keep your private `data/` backup
if you intend to return to the local setup later.

## Other 360 models

Only the S7 is verified by this repository. The current implementation includes
S7-specific details, including:

- Robot push product `60008` and app push product `60009`
- Command IDs and status/map structures
- Model, error, consumable, and iOS configuration resources

Another model may require changes to `fakecloud.py` and its JSON resources.
First capture its stock registration, `list/get`, push login, and app responses,
and compare them with the S7 implementation. Do not factory-reset a device or
block its vendor access before you have a working registration path.
