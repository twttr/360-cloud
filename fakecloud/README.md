# fakecloud service

Local cloud for the 360 Smart S7. The service terminates the robot's HTTPS and
push protocols, issues the robot its own session credentials, relays commands,
and forwards telemetry to the official app. Nothing is forwarded to the 360 cloud.

## Architecture

```text
robot/phone --DNS--> 360 cloud names = FAKE_IP (macvlan container)
  ├─ TLS :443
  │    ├─ robot bootstrap: /clean/dev/register (issues local sid + pushKey)
  │    ├─ robot API: /clean/dev/{event,sync,commonconfig,reportMaterialStatus}
  │    │            /clean/cmd/response (status, maps, command ACKs)
  │    ├─ app API: /common/dev/GetList, /clean/cmd/send, /clean/record/*
  │    └─ /upgrade/getNewVersion -> hasNew:0 (OTA blocked)
  ├─ HTTP :80 (same handler, including /list/get)
  └─ push 0x0005 frames on :443 (plaintext protocol, detected by magic bytes)
       robot: login(t:15..u:3:<sn>@60008) -> id:60008 r:0
       app:   login(u:<sid>@60009) -> id:60009 r:0

Tailscale -> NAS DNAT -> bridge network -> fakecloud/dnsmasq
```

The server is the Python package `fakecloud/`, started with `python3 -m fakecloud`:

| Modules | Purpose |
|---|---|
| `server`, `http_server`, `push_server` | Start-up, HTTP connections, push connections |
| `cloud_api`, `app_channel` | What the robot and the official app call, and the messages to the app |
| `pwa_api`, `live_updates` | The web app's API and its live status |
| `robot`, `push_protocol`, `remote_control` | Commands to the robot, the packet format, manual driving |
| `runs`, `map_store`, `saved_maps`, `room_naming` | Cleaning history, the current map, saved maps, room names |
| `cleaning`, `room_editing`, `geometry`, `quiet_hours`, `scheduler`, `backup` | Building and checking what the web app asks for |
| `settings`, `state`, `logs`, `validation` | Configuration, `state.json`, shared helpers |

Push payloads use AES-128-CBC with `pushKey[:16]` as both key and IV. Robot and
app sessions use different keys.

## Configuration

Copy `.env.example` to `.env` and set:

- `FAKE_IP`: unused LAN IP reserved for the container
- `LAN_INTERFACE`, `LAN_SUBNET`, `LAN_GATEWAY`: the NAS LAN settings
- `TAILNET_IP`: the NAS Tailscale IPv4 address
- `ROBOT_SN`: robot serial number
- `APP_QID`: numeric 360 account ID
- `PWA_TOKEN`: private access token for the PWA; generate it with
  `openssl rand -hex 32`
- `SCHEDULE_TIMEZONE`: IANA timezone for recurring cleaning schedules
  (default `Europe/Berlin`)

Copy `config.example.json` to `data/config.json`. The configuration is re-read
on new connections. Important settings include:

- `list_get_answer:null`: return interface-aware local push addresses
- `forward_apps:true`: forward robot status and maps to connected apps
- `debug_capture:false`: disable raw request, response and push captures
- `path_reply_test:false`: diagnosis only; `true` answers the app's path requests
  (21011) in rotating formats to find the one that stops its 45 s timeout

Raw captures and verbose request headers can be enabled for diagnosis with
`debug_capture:true`: `body_*` (requests), `response_*` (HTTP answers), `push_*`
(incoming push) and `apppush_*` (messages sent to the app, before encryption).
They contain session ids and can consume substantial disk space. Container logs
are limited to three 10 MB files.

## Certificates

The robot has two TLS clients:

- Steady-state API requests accept any certificate.
- Bootstrap validates a public CA chain but does not check the hostname.

Place a publicly trusted full-chain certificate and key in `le.crt` and
`le.key`. A Tailscale certificate works:

```bash
tailscale cert <host>.<tailnet>.ts.net
```

Copy the resulting files to those names. Renew the public certificate before
expiry and recreate the container. All certificate and key files are excluded
from Git.

## Run

```bash
cd fakecloud
mkdir -p data
cp .env.example .env       # then edit it
cp config.example.json data/config.json
sudo docker compose up -d --build
sudo docker compose logs -f fakecloud
```

The LAN container uses macvlan because the NAS web interface already occupies
the host's ports 80 and 443. Some NAS hosts cannot reach their own macvlan IP;
test from another LAN device.

For Tailscale access, run `sudo ./tailnet-dnat.sh` after each NAS reboot. It
forwards tailnet TCP ports 80/443 and DNS port 53 to the bridge containers. The
NAS web interface remains available through its LAN address.

Configure Tailscale Split DNS for `360.cn` to use `TAILNET_IP`. On the LAN,
rewrite `q.smart.360.cn`, `smart.360.cn`, `mdm.openapi.360.cn`, and
`ota5.jia.360.cn` to `FAKE_IP` using your router or DNS provider.

## Local PWA

Open `https://<nas>.<tailnet>.ts.net/pwa/` through Tailscale. The PWA provides
live status, battery, cleaning metrics, and an interactive map with room names,
the robot's live position, and its cleaning trail. Rooms can be selected in
cleaning order for a selective clean. Consumable remaining-life estimates and
lifetime resets, whole-home start, pause, dock, find-robot, quiet/auto/strong/max
suction controls, voice volume, LED, carpet
boost, gentle wall-following settings, and a local history of the
last 100 completed runs are also included. Map updates arrive automatically and
new trail segments are drawn with a short animation. Select a history run to open
its map and replay its trail. New runs retain their maps locally. Older imported
runs with no captured map remain metadata-only. **Saved maps & backup** saves,
renames, deletes, exports, and restores local map snapshots, and exports/imports
all snapshots and captured history as credential-free JSON. Changing to a new map
identity automatically archives the previous map. Restore uses command `21025`
and an MD5-checked local HTTP download; the current map is archived first. The
responsive layout supports phone and desktop screens; the map always fits
the available space and can be panned. Choose **Rooms**, **Draw zone**, or **Spot**
for targeted cleaning with one or two passes. Drag to define a custom zone, or tap
to place a 1.5 × 1.5 m spot. **Edit room names** saves UTF-8 names as Base64 in
the current map while preserving room geometry and cleaning attributes. A separate
geometry editor splits one room with a drawn line or merges two adjacent rooms;
invalid, fragmented, overlapping, or holed results are rejected locally before
command `26100` is sent. The restriction editor draws and removes no-go zones and virtual walls using composite
command `30000` (`21003` + `21023`). Recurring
schedules support whole-home, room, zone, and spot cleaning through dedicated map
pickers and 24-hour time controls; they run in `SCHEDULE_TIMEZONE`, persist across
restarts, and report their last result in the PWA. Experimental manual remote control
uses a joystick (or the arrow keys), including reverse, over the robot's local UDP
`21020` protocol at 200 ms intervals, with release-to-stop, keyboard arrows, and a
server-side watchdog. Command `21026` opens the session once and is repeated only
while the robot's UDP replies are missing. The S7 does not advertise
`remoteControlWithNet`, so the cloud-relayed `21037` commands are not used.
An optional dependency-free WebGL
view renders the occupancy map as
extruded floors and walls, with a live robot model, orbit/zoom controls, and a follow
camera. Starting remote mode opens this 3D view automatically with the camera behind
the robot; the 2D editor remains
available through the view toggle.
Starting remote mode stops charging when necessary, and UDP position replies update
the live map. Daily do-not-disturb hours use commands `21001`/`21002`, preserve
active cleaning timers, and accept overnight ranges. Additional fall-detection,
battery-protection, carpet, hallway, kitchen/bathroom, and room-material switches
appear only when their corresponding fields are present in robot telemetry. On iOS,
use **Share → Add to Home Screen** to install it.

Set `PWA_TOKEN` before using it. The browser exchanges it for an HTTP-only,
Secure, same-site cookie. Automation clients can instead send the same token as
`Authorization: Bearer <PWA_TOKEN>`. Static app files are public; status,
events, and commands require authentication. The API is under `/pwa/api/`:

- `GET /status`: current status, cleaning trail, and consumables
- `GET /history`: up to 50 most recent completed cleaning runs
- `GET /history/detail?id=<record-id>`: locally captured map and trail for one
  run; returns a clear conflict response for metadata-only runs
- `POST /command` with `{"action":"start|pause|dock|find"}`: whitelisted
  robot commands
- `POST /power` with `{"mode":"quiet|auto|strong|max"}`: suction control
- `POST /settings` with `{"setting":"volume|led|carpetBoost|softAlongWall|...","value":0}`:
  device settings through command `21024`; volume accepts integers 0–10 and the
  other settings accept `0` or `1`. Model-specific preferences are accepted only
  when reported by the robot
- `GET/POST /quiet-hours`: read or save one daily quiet-hour entry with `enabled`,
  `start`, and `end`; existing active cleaning timers are preserved
- `GET/POST /maps`: list snapshots or save the current map with an optional name
- `PUT/DELETE /map?id=<id>`: rename or delete one snapshot
- `GET /map/export?id=<id>`: export one raw map JSON document
- `POST /map/restore` with `{"id":"..."}`: archive the current map and issue
  restore command `21025`; requires the robot to be online
- `GET/POST /backup`: export or import saved maps and captured history; imports
  are limited to 32 MB and 100 items of each kind and contain no credentials
- `POST /rooms/geometry` with `{"action":"split","roomIds":[1],"line":[x1,y1,x2,y2]}`
  or `{"action":"merge","roomIds":[1,2]}`: validate and apply room geometry
- `POST /consumables/reset` with `{"part":"mainBrush|sideBrush|filter"}`: reset
  one part's lifetime through command `21016`; the next robot report refreshes
  the displayed estimate
- `POST /remote`: `start` issues command `21026`, stops charging or pauses cleaning
  if needed, waits up to five seconds for the robot's local UDP endpoint, and returns
  a session ID; `move` takes a joystick position `x`, `y` (-1 to 1, right and up positive)
  and sends it as speeds through UDP `21020`;
  `release` sends zero speed; and `stop` exits remote mode with three UDP close
  packets. `move` and `release` carry a growing integer `order`, and older requests
  are ignored. Movement requires periodic requests: after 1 second without one the
  robot stops but the session stays open; it closes after five idle minutes or ten
  seconds without UDP replies. The NAS must be able to reach the robot's LAN address over UDP
- `POST /clean-rooms` with `{"roomIds":[2,0,1]}`: clean valid rooms in the
  supplied order. Command `26100` starts cleaning; the robot retrieves the
  selected room configuration from `/clean/record/getAreaSetting`
- `POST /clean-zones` with `{"zones":[[x1,y1,x2,y2]],"repeats":1}`: clean
  rectangular zones using composite command `30000` (`21023` + `21005`)
- `POST /rooms` with `{"rooms":[{"id":1,"name":"Bedroom"}]}`: rename rooms on
  the current map; command `26100` asks the robot to reload the updated
  `smartArea` configuration without starting a cleaning run
- `POST /restrictions` with `{"restrictions":[{"type":"forbid","zone":[x1,y1,x2,y2]},
  {"type":"line","points":[x1,y1,x2,y2]}]}`: replace all no-go zones and virtual
  walls; an empty list clears them
- `GET/POST /schedules`, `PUT/DELETE /schedule?id=<id>`: manage recurring local
  whole-home, room, and zone cleaning schedules
- `GET /events`: Server-Sent Events carrying live status snapshots
- `GET /map`: latest compressed map and room metadata
- `POST /session` and `DELETE /session`: log in and out

The PWA does not use the official account's `pushKey` or SID.

## Official iOS app

Battery, consumables, status, and live maps work through the local app push
channel. Initial data can take about 20 seconds to appear.

The app encrypts its push session with the locally issued `pushKey` from
`/common/user/login`. The service stores the matching `app_pushkey` and
`app_sid` automatically, so vendor credential capture is not needed.

Local sign-in
accepts the app's submitted credentials without vendor account verification, SMS,
or captcha; keep the service accessible only on trusted networks.

Server-to-app envelopes use string `createTime`, numeric `event`, string
`taskid`, the robot SN, and string `data`.

## Experimental AP Wi-Fi provisioning

A PWA cannot provision the robot over its AP because browsers cannot open the
required raw TCP socket. `provision.py` is a companion CLI for the recovered S7
AP protocol on TCP `65360`: length-prefixed JSON, secp128r1 ECDH, and AES-ECB
settings encryption. Its ECDH and framing are self-tested, but the complete
provisioning exchange has not yet been verified against a robot.

Use this only on your own robot after deliberately putting it into AP pairing
mode. Pairing mode may erase its current Wi-Fi configuration. Obtain the
activation `code` and any required `extra` metadata from the official pairing
flow first. Connect the computer to the robot's AP, install PyCryptodome, then:

```bash
python3 -m pip install pycryptodome
python3 provision.py --host <robot-ap-gateway> --ssid <home-ssid> --code <activation-code>
```

The home Wi-Fi password is requested without echoing it. Region defaults to `cn`;
ports default to `443`, `80`, and `443`, and `--region`, `--extra`, `--mode`, and
port options expose the remaining model-specific values. Do not run this during
normal operation or as an unattended reset command.

## Tests

```bash
python3 -m pip install pycryptodome pytest ruff
pytest
ruff check
```

GitHub also builds the image and starts it for every pull request.

## Commands and state

To send any robot command, POST it to the authenticated PWA API:

```bash
curl -H "Authorization: Bearer $PWA_TOKEN" \
  -d '{"infoType":"21005","data":{"mode":"smartClean","globalCleanTimes":1}}' \
  https://<nas>.<tailnet>.ts.net/pwa/api/raw
```

Common
commands include `21005` clean, `21012` dock, `21017` pause, `21020` find/remote
control, and `21024` settings/reboot.

Robot state, app credentials, and keys persist in `data/`. Logs go to
`docker compose logs` only (rotated, three 10 MB files).

## Troubleshooting and rollback

- If bootstrap certificate validation fails (`TLS HANDSHAKE FAIL` in the log),
  renew/fix `le.crt` and `le.key`, then rebuild the container.
- If app packets are acknowledged but battery/map do not render, sign out and
  back in locally so the app receives the latest `app_pushkey` and `app_sid`.
- If the robot unexpectedly returns to the vendor cloud, verify that the DNS
  rewrites are still active and the robot is using the expected resolver.
- To return to the stock cloud, remove the DNS rewrites and reboot the robot.
  The fake cloud does not modify robot firmware. Map, room, schedule, and
  preference changes remain on the robot until replaced or reset.
