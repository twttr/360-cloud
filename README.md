# 360 Cloud

A self-hosted cloud for the **360 Smart S7** robot vacuum, built from protocol
research and live captures. It runs as a Docker service on a NAS and does not
require opening or modifying the robot.

For a complete from-scratch walkthrough, follow [TUTORIAL.md](TUTORIAL.md).

## What works

- Local robot registration and encrypted push-control channel
- Cleaning, pause, docking, settings, and reboot commands
- Live status, cleaning maps, consumables, and command responses
- Official iOS app device control, battery percentage, and live map
- Installable local PWA with live status, labeled maps, room renaming, room/zone/spot cleaning, no-go zones, virtual walls, recurring schedules, consumables, device settings, manual remote control, and controls
- Remote app access through Tailscale
- Firmware-update blocking and optional relay to the real 360 cloud

Account login, captcha, and SMS still use the real 360 service. After login, the
app can control the robot through the local cloud.

## Requirements

- A Docker host with Compose and macvlan support, such as a NAS or Linux server
- An unused LAN IP for the container
- A publicly trusted TLS certificate and private key
- Router DNS overrides for the 360 cloud hostnames
- Tailscale for access outside the home network

The S7 bootstrap client validates the certificate chain but does not validate
the hostname. A certificate issued for your Tailscale hostname works.

## Quick start

1. Configure the service:

   ```bash
   cd fakecloud
   mkdir -p data
   cp .env.example .env
   cp config.example.json data/config.json
   ```

   Create `data/` if needed, then edit `.env` with your LAN, Tailscale IP, robot
   serial number, and 360 account ID.

2. Add certificates to `fakecloud/`:

   - `le.crt` and `le.key`: publicly trusted certificate and private key
   - `fakecloud.crt` and `fakecloud.key`: local fallback certificate; these may
     be copies of the public pair

   The certificate and key filenames are excluded from Git.

3. Start the containers:

   ```bash
   sudo docker compose up -d --build
   sudo docker compose logs -f fakecloud
   ```

4. Point these DNS names at `FAKE_IP` on the LAN:

   - `q.smart.360.cn`
   - `smart.360.cn`
   - `mdm.openapi.360.cn`
   - `ota5.jia.360.cn`

5. For remote access, run `sudo ./tailnet-dnat.sh` on the NAS and configure
   Tailscale Split DNS for `360.cn` to use `TAILNET_IP`. Run the DNAT script
   again after a NAS reboot.

6. Reboot the robot so it registers with the local cloud.

See [fakecloud/README.md](fakecloud/README.md) for architecture, app credentials,
certificate renewal, command injection, troubleshooting, and rollback.

## Local PWA

Set `PWA_TOKEN` in `fakecloud/.env` to a random token generated with
`openssl rand -hex 32`, then recreate the container. Open
`https://<nas>.<tailnet>.ts.net/pwa/` through Tailscale and enter that token.
On iOS, use **Share → Add to Home Screen** to install it.

The PWA includes live robot status, battery, cleaning metrics, and an interactive
map with room names, live robot position, and a cleaning trail. Use **Select
rooms** to tap rooms in cleaning order, adjust or clear the selection, and start
a selective clean. Consumables, whole-home start, pause, dock, and find-robot are
also available, along with quiet, auto, strong, and max suction controls. Device
settings include 0–10 voice volume, robot LED, carpet boost, and gentle wall
following. Manual remote control provides press-and-hold forward, left, and right
controls with automatic stop protection. The map refreshes automatically and the
cleaning trail is animated as new positions arrive. Draw custom zones or tap to place a cleaning spot, with one or two passes.
The restriction editor adds rectangular no-go zones and virtual walls, and can remove
existing restrictions. Recurring schedules support whole-home, selected-room, and
zone/spot cleaning through dedicated map pickers and 24-hour time controls.
Completed runs are kept in a local cleaning history; select a run to open
its map and replay its trail. Existing runs are imported when the official app
retrieves its history through the cloud relay, and their recordings can then be
downloaded on demand. The responsive layout supports phones and desktop screens.
The PWA uses a separate local login and does not need the official app's session
credentials.

## Official app login

Temporarily disable the 360 DNS redirection and any separate DNS filtering
profile on the phone, then log in to the real service. Re-enable Tailscale
afterward. The app's current `pushKey` and SID are stored locally in
`fakecloud/data/state.json` and are required to encrypt status and map updates
correctly.

## Privacy

The repository excludes robot/app state, account and DNS provider credentials,
certificates, private keys, captures, and logs. Keep `fakecloud/data/`, `.env`,
`*.crt`, and `*.key` private.
