# fakecloud service

Local cloud for the 360 Smart S7. The service terminates the robot's HTTPS and
push protocols, issues the robot its own session credentials, relays commands,
and forwards telemetry to the official app.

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

- `cert:"le"`: use the publicly trusted pair for the strict robot bootstrap
- `push_upstream:null`: terminate the robot push channel locally
- `list_get_answer:null`: return interface-aware local push addresses
- `forward_apps:true`: forward robot status and maps to connected apps
- `debug_capture:false`: disable raw request/frame captures

Raw captures and verbose request headers can be enabled for diagnosis with
`debug_capture:true`. They can consume substantial disk space. Container logs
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

Copy the resulting files to those names, and also to `fakecloud.crt` and
`fakecloud.key` for the local fallback pair. Renew the public certificate before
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
its map and replay its trail. New runs retain their maps locally. To import
existing runs, temporarily add `/clean/record/getList` to `relay_paths` in
`data/config.json`, then open Cleaning history in the official app. Successful
responses are merged into local history by cleaning ID. This also stores the
app session cookie locally so the PWA can download older recordings on demand.
The responsive layout supports phone and desktop screens; the map always fits
the available space and can be panned. Choose **Rooms**, **Draw zone**, or **Spot**
for targeted cleaning with one or two passes. Drag to define a custom zone, or tap
to place a 1.5 × 1.5 m spot. **Edit room names** saves UTF-8 names as Base64 in
the current map while preserving room geometry and cleaning attributes. The
restriction editor draws and removes no-go zones and virtual walls using composite
command `30000` (`21003` + `21023`). Recurring
schedules support whole-home, room, zone, and spot cleaning through dedicated map
pickers and 24-hour time controls; they run in `SCHEDULE_TIMEZONE`, persist across
restarts, and report their last result in the PWA. Manual remote control supports
press-and-hold forward, left, and right movement using the robot's local UDP
`21020` protocol at 200 ms intervals, with release-to-stop, keyboard arrows, and a
server-side watchdog. It falls back to cloud-relayed `21037` commands when UDP replies
are unavailable.
Starting remote mode stops charging when necessary, and UDP position replies update
the live map. On iOS,
use **Share → Add to Home Screen** to install it.

Set `PWA_TOKEN` before using it. The token is exchanged for an HTTP-only,
Secure, same-site cookie. Static app files are public; status, events, and
commands require authentication. The browser API is under `/pwa/api/`:

- `GET /status`: current status, cleaning trail, and consumables
- `GET /history`: up to 50 most recent completed cleaning runs
- `GET /history/detail?id=<record-id>`: map and trail for one run, downloaded
  from the vendor on first access when necessary
- `POST /command` with `{"action":"start|pause|dock|find"}`: whitelisted
  robot commands
- `POST /power` with `{"mode":"quiet|auto|strong|max"}`: suction control
- `POST /settings` with `{"setting":"volume|led|carpetBoost|softAlongWall","value":0}`:
  device settings through command `21024`; volume accepts integers 0–10 and the
  other settings accept `0` or `1`
- `POST /consumables/reset` with `{"part":"mainBrush|sideBrush|filter"}`: reset
  one part's lifetime through command `21016`; the next robot report refreshes
  the displayed estimate
- `POST /remote`: `start` issues command `21026`, stops charging if needed, opens
  the returned local UDP endpoint, and returns a session ID;
  `move` accepts `forward`, `left`, or `right` through UDP `21020`; `release` sends
  zero speed; and `stop` exits remote mode with three UDP close packets. Movement
  requires periodic requests and is stopped when the heartbeat is stale for 1.5
  seconds. The NAS must be able to reach the robot's LAN address over UDP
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

The app encrypts its push session with the account's current `pushKey`.
`data/state.json` must contain matching `app_pushkey` and `app_sid` values from
the real `/common/user/login` response. If they change after a new login:

```bash
sudo docker compose stop fakecloud
# Edit data/state.json, preserving the other fields.
sudo docker compose start fakecloud
```

Stop the container first because robot telemetry saves the same state file while
the service is running.

Login, captcha, and SMS require the real 360 service. Temporarily disable
Tailscale Split DNS and any separate DNS filtering profile on the iPhone, log
in, then re-enable Tailscale. Router-side DNS for the robot can remain enabled.

Server-to-app envelopes use string `createTime`, numeric `event`, string
`taskid`, the robot SN, and string `data`.

## Commands and state

To inject a robot command, write `/data/pushcmd.json` inside the container:

```json
{"infoType":"21005","data":{"mode":"smartClean","globalCleanTimes":1}}
```

The command is sent within about two seconds and the file is deleted. Common
commands include `21005` clean, `21012` dock, `21017` pause, `21020` find/remote
control, and `21024` settings/reboot.

Robot state, app credentials, keys, and logs persist in `data/`.

## Troubleshooting and rollback

- If bootstrap certificate validation fails, auto-hybrid temporarily relays the
  connection to the real cloud. Renew/fix `le.crt` and `le.key`, then restart.
- If app packets are acknowledged but battery/map do not render, verify the app
  `pushKey` and SID in `data/state.json`.
- If the robot unexpectedly returns to the vendor cloud, verify that the DNS
  rewrites are still active and the robot is using the expected resolver.
- To return to the stock cloud, remove the DNS rewrites and reboot the robot.
  The fake cloud does not modify robot firmware or persistent robot state.
