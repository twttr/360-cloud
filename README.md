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
- Installable local PWA with live status, labeled maps, room renaming/splitting/merging, saved-map restore, room/zone/spot cleaning, no-go zones, virtual walls, recurring schedules, quiet hours, consumables, device settings, and experimental manual remote control
- Authenticated local backup import/export for saved maps and captured cleaning history
- Native Home Assistant vacuum and consumable entities with live updates
- Remote app access through Tailscale
- Firmware-update blocking and optional relay to the real 360 cloud

The official app can sign in with locally issued credentials and bind to the robot
without contacting the vendor. Initial AP Wi-Fi provisioning is a separate,
experimental companion workflow documented in `fakecloud/README.md`.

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
following. Experimental manual remote control provides press-and-hold forward,
left, and right controls with automatic stop protection. The map refreshes automatically and the
cleaning trail is animated as new positions arrive. Draw custom zones or tap to place a cleaning spot, with one or two passes.
The restriction editor adds rectangular no-go zones and virtual walls, and can remove
existing restrictions. Recurring schedules support whole-home, selected-room, and
zone/spot cleaning through dedicated map pickers and 24-hour time controls.
Completed runs are kept in a local cleaning history; select a run to open
its map and replay its trail. Saved-map snapshots support local save, restore,
rename, delete, and individual export. **Saved maps & backup** also exports or
imports all saved maps and captured history without the vendor cloud. Older runs
whose maps were never captured remain metadata-only. Separate Clean, Schedules,
History, and Device views keep everyday controls focused; Device contains General,
Cleaning preferences, Map & rooms, and Maintenance submenus. Desktop uses sidebar
navigation, while phones use bottom navigation. The header's theme control cycles
between system, light, and dark appearances and saves the choice on the device. The PWA
uses a separate local login and does not need the official app's session credentials.

## Home Assistant

The repository includes a custom integration with a native vacuum entity,
battery and cleaning state, suction modes, consumable sensors, and room/zone
cleaning services. It uses live server-sent events with a 30-second polling
fallback.

### Installation with HACS

1. In HACS, add `https://github.com/twttr/360-cloud` as a custom repository of
   type **Integration**.
2. Install **360 Local** and restart Home Assistant.
3. Open **Settings → Devices & services → Add integration → 360 Local**.
4. Enter the server URL (for example `https://your-server.example`), the same
   access token configured as `PWA_TOKEN`, and whether Home Assistant should
   verify the server's TLS certificate.

For manual installation, copy `custom_components/s360_local` into Home
Assistant's `/config/custom_components/` directory, restart, and add the
integration through the UI.

The integration creates a vacuum with start, pause, dock, locate, battery,
cleaning state, and the `quiet`, `auto`, `strong`, and `max` suction modes. Main
brush, side brush, and filter remaining-life sensors appear under the same
device. Reauthentication is available when the access token changes.

Room IDs are the numeric IDs used by the 360 map. They can be inspected through
`GET /pwa/api/map` or the PWA's room-cleaning requests. Automations can start an
ordered room clean with:

```yaml
action: s360_local.clean_rooms
target:
  entity_id: vacuum.360_s7
data:
  room_ids: [2, 0, 1]
  repeats: 1
```

Zone cleaning accepts map-space rectangles:

```yaml
action: s360_local.clean_zones
target:
  entity_id: vacuum.360_s7
data:
  zones: [[100, 100, 500, 600]]
  repeats: 1
```

The integration and other automation clients authenticate with
`Authorization: Bearer <PWA_TOKEN>` against `/pwa/api/`. Keep the server
reachable from Home Assistant over your LAN or private overlay network.

## Official app login

With the supplied `config.example.json`, `/common/user/` and `/clean/bind/` are
handled locally. The service returns a new local SID and app `pushKey`, so the
official app does not need a vendor login, SMS, or captcha. Existing deployments
should remove `/common/user/`, `/clean/bind`, and the broad `/clean/record/`
entry from `relay_paths` in `data/config.json`. Keep the service private: local
sign-in does not authenticate against a vendor account.

## Privacy

The repository excludes robot/app state, account and DNS provider credentials,
certificates, private keys, captures, and logs. Keep `fakecloud/data/`, `.env`,
`*.crt`, and `*.key` private.
