"""The web app (/pwa/): its static files, JSON API and live event stream."""

import contextlib
import dataclasses
import json
import os
import queue
import secrets
import time
from urllib.parse import parse_qs

from . import (
    backup,
    cleaning,
    live_updates,
    map_store,
    quiet_hours,
    remote_control,
    robot,
    room_editing,
    room_naming,
    runs,
    saved_maps,
    scheduler,
    settings,
)
from .logs import log
from .state import STATE, atomic_json, save_state
from .validation import is_integer

COMMANDS = {
    "start": ("21005", {"mode": "smartClean", "globalCleanTimes": 1}),
    "pause": ("21017", {"cmd": "pause"}),
    "dock": ("21012", {"cmd": "start"}),
    "find": ("21020", {"ctrlCode": 3010}),
}
POWER_MODES = {"quiet", "auto", "strong", "max"}
CONSUMABLE_PARTS = {"mainBrush", "sideBrush", "filter"}
SETTINGS = {
    "volume": "setVolume",
    "led": "setledswitch",
    "carpetBoost": "setAutoBoost",
    "softAlongWall": "setSoftAlongWall",
    "avoidFallingDown": "setAvoidFallingDown",
    "batteryProtection": "setBatteryProtection",
    "carpetAutoRecognize": "carpetAutoRecognize",
    "carpetDepthClean": "setCarpetDepthClean",
    "carpetMop": "setCarpetMop",
    "hallwayDoubleClean": "hallwaySweepTwoCount",
    "kitchenBathroomLast": "kitchenToiletLastSweep",
    "roomMaterial": "roomMaterial",
}
SETTING_FIELDS = {
    "avoidFallingDown": "avoidFallingDown",
    "batteryProtection": "BPSwitch",
    "carpetAutoRecognize": "carpetAutoRecognize",
    "carpetDepthClean": "carpetDepthClean",
    "carpetMop": "mopCarpet",
    "hallwayDoubleClean": "hallwaySweepTwoCount",
    "kitchenBathroomLast": "kitchenToiletLastSweep",
    "roomMaterial": "roomMaterial",
}
STATIC_FILES = {
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "map.js": ("map.js", "text/javascript; charset=utf-8"),
    "map3d.js": ("map3d.js", "text/javascript; charset=utf-8"),
    "theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "styles.css": ("styles.css", "text/css; charset=utf-8"),
    "manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "icon-180.png": ("icon-180.png", "image/png"),
    "icon-192.png": ("icon-192.png", "image/png"),
    "icon-512.png": ("icon-512.png", "image/png"),
}
MAX_SCHEDULES = 50
MAX_BACKUP_BYTES = 32 * 1024 * 1024
SESSION_SECONDS = 30 * 24 * 3600


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclasses.dataclass
class Request:
    method: str
    path: str
    headers: dict
    body: bytes

    def json(self):
        return json.loads(self.body or b"{}")

    def query_id(self):
        return parse_qs(self.path.partition("?")[2]).get("id", [""])[0]


@dataclasses.dataclass
class Response:
    status: int
    value: object
    headers: str = ""
    content_type: str = "application/json; charset=utf-8"

    def encode(self, with_body=True):
        body = (self.value if isinstance(self.value, bytes)
                else json.dumps(self.value, ensure_ascii=False).encode())
        head = (f"HTTP/1.1 {self.status} OK\r\nContent-Type: {self.content_type}\r\n"
                f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                f"X-Content-Type-Options: nosniff\r\nConnection: close\r\n"
                f"{self.headers}\r\n").encode()
        return head + body if with_body else head


@contextlib.contextmanager
def rejecting(fallback, *errors, status=400):
    """Turns a validation error in the block into an answer for the client."""
    try:
        yield
    except (ValueError, AttributeError, *errors) as error:
        raise ApiError(status, str(error) or fallback) from error


def require_robot():
    if not robot.is_online():
        raise ApiError(409, "Robot is offline")


def send(info_type, data):
    taskid = secrets.token_hex(8)
    if not robot.send_command(info_type, data, usid="pwa", taskid=taskid):
        raise ApiError(503, "Command could not be sent")
    return taskid


def optional_field(request, name):
    try:
        return request.json().get(name)
    except (ValueError, AttributeError):
        return None


def without_identity(entry):
    return {key: value for key, value in entry.items() if key != "identity"}


def has_token():
    return len(settings.PWA_TOKEN) >= 16


def require_token():
    if not has_token():
        raise ApiError(503, "PWA access token is not configured")


def authenticated(headers):
    if not has_token():
        return False
    scheme, separator, token = headers.get("authorization", "").partition(" ")
    if separator and scheme.lower() == "bearer" and secrets.compare_digest(token, settings.PWA_TOKEN):
        return True
    for part in headers.get("cookie", "").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == "pwa_session":
            return secrets.compare_digest(value, settings.PWA_TOKEN)
    return False


def require_login(request):
    if not authenticated(request.headers):
        raise ApiError(401, "Authentication required")


def session_cookie(token, max_age):
    return (f"Set-Cookie: pwa_session={token}; Path=/pwa; HttpOnly; Secure; "
            f"SameSite=Strict; Max-Age={max_age}\r\n")


def session(request):
    if request.method == "GET":
        require_token()
        return Response(200, {"authenticated": authenticated(request.headers)})
    if request.method == "POST":
        try:
            supplied = request.json().get("token", "")
        except (ValueError, AttributeError):
            supplied = ""
        require_token()
        if not isinstance(supplied, str) or not secrets.compare_digest(supplied, settings.PWA_TOKEN):
            raise ApiError(401, "Invalid access token")
        return Response(200, {"authenticated": True},
                        session_cookie(settings.PWA_TOKEN, SESSION_SECONDS))
    if request.method == "DELETE":
        return Response(200, {"authenticated": False}, session_cookie("", 0))
    raise ApiError(405, "Method not allowed")


def get_status(request):
    if not STATE.get("material_status") and robot.is_online():
        robot.send_command("21015", {}, usid="pwa")
    if robot.is_online() and time.time() - STATE.get("cleaning_strategy_at", 0) > 60:
        STATE["cleaning_strategy_at"] = time.time()
        robot.send_command("21002", {}, usid="pwa")
    return Response(200, live_updates.snapshot())


def get_history(request):
    return Response(200, {"history": [
        {key: value for key, value in record.items() if key not in ("track", "map")}
        for record in reversed(STATE.get("history", [])[-50:])]})


def get_history_detail(request):
    record = runs.find_run(request.query_id())
    if record is None:
        raise ApiError(404, "Cleaning run not found")
    if not record.get("map"):
        raise ApiError(409, "This older run has no locally captured map or trail. Only metadata is available.")
    return Response(200, record)


def get_schedules(request):
    return Response(200, {"schedules": STATE.get("schedules", []),
                          "timezone": settings.SCHEDULE_TIMEZONE})


def schedules_changed():
    STATE["schedules_updated_at"] = int(time.time() * 1000)
    save_state()


def add_schedule(request):
    with rejecting("Invalid schedule"):
        schedule = scheduler.validate_schedule(request.json())
    if len(STATE.get("schedules", [])) >= MAX_SCHEDULES:
        raise ApiError(409, f"A maximum of {MAX_SCHEDULES} schedules is supported")
    schedule["id"] = secrets.token_hex(8)
    with scheduler.LOCK:
        STATE.setdefault("schedules", []).append(schedule)
        schedules_changed()
    live_updates.publish()
    return Response(201, schedule)


def schedule_position(schedules, schedule_id):
    for position, schedule in enumerate(schedules):
        if schedule.get("id") == schedule_id:
            return position
    raise ApiError(404, "Schedule not found")


def update_schedule(request):
    schedule_id = request.query_id()
    with scheduler.LOCK:
        schedules = STATE.get("schedules", [])
        position = schedule_position(schedules, schedule_id)
        existing = schedules[position]
        with rejecting("Invalid schedule"):
            schedule = scheduler.validate_schedule({**existing, **request.json()})
        schedule["id"] = schedule_id
        schedule.update({key: existing.get(key) for key in ("lastRunKey", "lastRunAt", "lastRunStatus")})
        schedules[position] = schedule
        schedules_changed()
    live_updates.publish()
    return Response(200, schedule)


def delete_schedule(request):
    with scheduler.LOCK:
        schedules = STATE.get("schedules", [])
        schedules.pop(schedule_position(schedules, request.query_id()))
        schedules_changed()
    live_updates.publish()
    return Response(200, {"deleted": True})


def get_quiet_hours(request):
    return Response(200, quiet_hours.view())


def set_quiet_hours(request):
    require_robot()
    with rejecting("Invalid quiet hours"):
        data = quiet_hours.prepare(request.json())
    taskid = send("21001", data)
    STATE["cleaning_strategy"] = data
    STATE["cleaning_strategy_at"] = int(time.time() * 1000)
    save_state()
    live_updates.publish()
    return Response(202, {"accepted": True, "taskid": taskid, "quietHours": quiet_hours.view()})


def get_backup(request):
    try:
        content = backup.export_backup()
    except (ValueError, FileNotFoundError) as error:
        raise ApiError(409, str(error)) from error
    return Response(200, content,
                    'Content-Disposition: attachment; filename="360-local-backup.json"\r\n')


def restore_backup(request):
    if len(request.body) > MAX_BACKUP_BYTES:
        raise ApiError(413, "Backup files must be smaller than 32 MB")
    with rejecting("Invalid backup", TypeError):
        return Response(200, backup.import_backup(json.loads(request.body)))


def get_map(request):
    if time.time() - STATE.get("map_requested_at", 0) >= 30 and robot.is_online():
        STATE["map_requested_at"] = time.time()
        robot.send_command("20002", {}, usid="pwa")
    try:
        return Response(200, map_store.load_map())
    except (FileNotFoundError, ValueError) as error:
        raise ApiError(404, "Map is not available yet") from error


def get_maps(request):
    return Response(200, {"maps": [without_identity(entry)
                                   for entry in reversed(saved_maps.all_entries())]})


def save_map(request):
    with rejecting("Map could not be saved", FileNotFoundError):
        name = request.json().get("name", "")
        entry = saved_maps.save_snapshot(map_store.load_map(), name, collection=1)
    return Response(201, {"map": without_identity(entry)})


def require_saved_map(map_id):
    if saved_maps.find(map_id) is None:
        raise ApiError(404, "Saved map not found")


def saved_maps_changed():
    STATE["saved_maps_updated_at"] = int(time.time() * 1000)
    save_state()
    live_updates.publish()


def rename_map(request):
    map_id = request.query_id()
    require_saved_map(map_id)
    with rejecting("Invalid map name"):
        name = request.json().get("name", "").strip()
        if not name or len(name) > 60:
            raise ValueError("Map names must be between 1 and 60 characters")
    with saved_maps.LOCK:
        entries = saved_maps.all_entries()
        next(entry for entry in entries if entry.get("id") == map_id)["name"] = name
        atomic_json(settings.SAVED_MAPS_FILE, entries)
    saved_maps_changed()
    return Response(200, {"renamed": True, "name": name})


def delete_map(request):
    map_id = request.query_id()
    require_saved_map(map_id)
    with saved_maps.LOCK:
        entries = [entry for entry in saved_maps.all_entries() if entry.get("id") != map_id]
        atomic_json(settings.SAVED_MAPS_FILE, entries)
        with contextlib.suppress(FileNotFoundError):
            os.remove(saved_maps.path_of(map_id))
    saved_maps_changed()
    return Response(200, {"deleted": True})


def export_map(request):
    map_id = request.query_id()
    try:
        _, content = saved_maps.read(map_id)
    except (ValueError, FileNotFoundError) as error:
        raise ApiError(404, str(error)) from error
    return Response(200, content, f'Content-Disposition: attachment; filename="360-map-{map_id}.json"\r\n',
                    content_type="application/json")


def restore_map(request):
    require_robot()
    with rejecting("Invalid saved map", FileNotFoundError, KeyError):
        entry, _ = saved_maps.read(request.json().get("id"))
        saved_maps.archive_current_map()
        data = {"cmd": "changeMap", "cleanId": entry["cleanId"],
                "downUrl": saved_maps.download_url(entry), "md5": entry["md5"]}
    taskid = send("21025", data)
    log(f"   PWA map restore requested: id={entry['id']} cleanId={entry['cleanId']}")
    return Response(202, {"accepted": True, "taskid": taskid, "id": entry["id"]})


def save_rooms(clean_id, map_id, area_setting):
    taskid = secrets.token_hex(8)
    if not cleaning.save_area_setting(clean_id, area_setting, "pwa", taskid, cmd="", map_id=map_id):
        raise ApiError(503, "Command could not be sent")
    room_naming.remember_room_names(map_id, area_setting)
    return taskid


def edit_room_geometry(request):
    require_robot()
    with rejecting("Invalid room geometry"):
        edit = request.json()
        clean_id, map_id, area_setting = room_editing.prepare_room_geometry(edit)
    taskid = save_rooms(clean_id, map_id, area_setting)
    log(f"   PWA room {edit['action']}: cleanId={clean_id} mapId={map_id}")
    return Response(200, {"sent": True, "action": edit["action"], "taskid": taskid})


def rename_rooms(request):
    with rejecting("Invalid room names"):
        names = request.json().get("rooms")
        clean_id, map_id, area_setting = room_editing.prepare_room_names(names)
    require_robot()
    save_rooms(clean_id, map_id, area_setting)
    log(f"   PWA room names saved: cleanId={clean_id} mapId={map_id}")
    return Response(200, {"sent": True, "count": len(names)})


def set_restrictions(request):
    require_robot()
    with rejecting("Invalid map restrictions", KeyError, TypeError):
        restrictions = request.json()["restrictions"]
        cleaning.prepare_restrictions(restrictions)
    if not cleaning.save_restrictions(restrictions, "pwa", secrets.token_hex(8)):
        raise ApiError(409, "Robot is offline")
    return Response(200, {"sent": True, "count": len(restrictions)})


def clean_rooms(request):
    with rejecting("Invalid room selection"):
        selection = request.json()
        room_ids = selection.get("roomIds")
        clean_id, area_setting = cleaning.prepare_room_cleaning(room_ids, selection.get("repeats", 1))
    require_robot()
    taskid = secrets.token_hex(8)
    if not cleaning.start_room_cleaning(clean_id, area_setting, "pwa", taskid):
        raise ApiError(503, "Command could not be sent")
    log(f"   PWA room cleaning requested: cleanId={clean_id} rooms={room_ids}")
    return Response(202, {"accepted": True, "taskid": taskid, "roomIds": room_ids})


def clean_zones(request):
    taskid = secrets.token_hex(8)
    with rejecting("Invalid zone selection"):
        selection = request.json()
        zones, repeats = selection.get("zones"), selection.get("repeats", 1)
        require_robot()
        if not cleaning.start_zone_cleaning(zones, repeats, "pwa", taskid):
            raise ApiError(503, "Command could not be sent")
    log(f"   PWA zone cleaning requested: zones={zones} repeats={repeats}")
    return Response(202, {"accepted": True, "taskid": taskid, "zones": zones, "repeats": repeats})


def run_command(request):
    try:
        info_type, data = COMMANDS[request.json().get("action")]
    except (ValueError, AttributeError, KeyError) as error:
        raise ApiError(400, "Unknown command") from error
    require_robot()
    return Response(202, {"accepted": True, "taskid": send(info_type, data)})


def run_raw_command(request):
    """Any robot command, e.g. {"infoType":"21024","data":{"cmd":"reboot","value":1000}}."""
    try:
        command = request.json()
        info_type = str(int(command["infoType"]))
        data = command.get("data", {})
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ApiError(400, "Send infoType and data") from error
    taskid = secrets.token_hex(8)
    if not robot.send_command(info_type, data, usid="pwa", taskid=taskid):
        raise ApiError(409, "Robot is offline")
    return Response(202, {"accepted": True, "taskid": taskid})


def set_power(request):
    mode = optional_field(request, "mode")
    if mode not in POWER_MODES:
        raise ApiError(400, "Unknown suction mode")
    require_robot()
    return Response(202, {"accepted": True, "taskid": send("21022", {"cmd": mode}), "mode": mode})


def change_setting(request):
    with rejecting("Unknown setting", KeyError):
        change = request.json()
        setting, value = change.get("setting"), change.get("value")
        command = SETTINGS[setting]
        if not is_integer(value):
            raise ValueError("Setting value must be an integer")
        if setting == "volume" and not 0 <= value <= 10:
            raise ValueError("Volume must be between 0 and 10")
        if setting != "volume" and value not in (0, 1):
            raise ValueError("Switch value must be 0 or 1")
        if setting in SETTING_FIELDS and SETTING_FIELDS[setting] not in (STATE.get("last_status") or {}):
            raise ValueError("This preference is not reported by the robot")
    require_robot()
    taskid = send("21024", {"cmd": command, "value": value})
    return Response(202, {"accepted": True, "taskid": taskid, "setting": setting, "value": value})


def reset_consumable(request):
    part = optional_field(request, "part")
    if not isinstance(part, str) or part not in CONSUMABLE_PARTS:
        raise ApiError(400, "Unknown consumable part")
    require_robot()
    return Response(202, {"accepted": True, "part": part, "taskid": send("21016", {part: 0})})


def start_driving():
    session_id, ready = remote_control.open_session()

    def send_or_close(info_type, data, message, raw=False):
        if not robot.send_command(info_type, data, usid="pwa", taskid=secrets.token_hex(8), raw=raw):
            remote_control.close(session_id)
            raise ApiError(503, message)

    send_or_close("21026", "", "Remote control could not be started", raw=True)
    status = STATE.get("last_status") or {}
    if runs.is_docked(status) or status.get("state") == 2:
        send_or_close("21012", {"cmd": "stop"}, "Charging could not be stopped")
    elif status.get("state") == 1:
        send_or_close(*COMMANDS["pause"], "Cleaning could not be paused")
    if not ready.wait(remote_control.START_TIMEOUT):
        remote_control.close(session_id)
        raise ApiError(503, "The robot did not open remote control; try again")
    return Response(202, {"accepted": True, "active": True, "session": session_id})


def drive(request):
    with rejecting("Invalid remote-control request"):
        control = request.json()
        action = control.get("action")
        if action not in ("start", "move", "release", "stop"):
            raise ValueError("Unknown remote-control action")
    require_robot()
    if action == "start":
        return start_driving()
    session_id = control.get("session")
    if not isinstance(session_id, str):
        raise ApiError(400, "Remote-control session is required")
    if action == "stop":
        if not remote_control.close(session_id):
            raise ApiError(503, "Remote control could not be stopped")
        return Response(200, {"active": False})
    speed = (0.0, 0.0)
    if action == "move":
        with rejecting("Invalid joystick position"):
            speed = remote_control.joystick_speed(control.get("x"), control.get("y"))
    order = control.get("order")
    if not is_integer(order):
        raise ApiError(400, "Remote-control request order is required")
    if not remote_control.set_speed(session_id, order, speed, moving=action == "move"):
        raise ApiError(409, "Remote-control session has expired")
    return Response(202, {"accepted": True, "active": True})


ROUTES = {
    ("GET", "status"): get_status,
    ("GET", "history"): get_history,
    ("GET", "history/detail"): get_history_detail,
    ("GET", "schedules"): get_schedules,
    ("POST", "schedules"): add_schedule,
    ("PUT", "schedule"): update_schedule,
    ("DELETE", "schedule"): delete_schedule,
    ("GET", "quiet-hours"): get_quiet_hours,
    ("POST", "quiet-hours"): set_quiet_hours,
    ("GET", "backup"): get_backup,
    ("POST", "backup"): restore_backup,
    ("GET", "map"): get_map,
    ("PUT", "map"): rename_map,
    ("DELETE", "map"): delete_map,
    ("GET", "map/export"): export_map,
    ("POST", "map/restore"): restore_map,
    ("GET", "maps"): get_maps,
    ("POST", "maps"): save_map,
    ("POST", "rooms"): rename_rooms,
    ("POST", "rooms/geometry"): edit_room_geometry,
    ("POST", "restrictions"): set_restrictions,
    ("POST", "clean-rooms"): clean_rooms,
    ("POST", "clean-zones"): clean_zones,
    ("POST", "command"): run_command,
    ("POST", "raw"): run_raw_command,
    ("POST", "power"): set_power,
    ("POST", "settings"): change_setting,
    ("POST", "consumables/reset"): reset_consumable,
    ("POST", "remote"): drive,
}


def stream_events(conn, request):
    if request.method != "GET":
        raise ApiError(405, "Method not allowed")
    require_token()
    require_login(request)
    with live_updates.subscription() as events, contextlib.suppress(OSError):
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                     b"Cache-Control: no-store\r\nX-Accel-Buffering: no\r\n"
                     b"Connection: close\r\n\r\nretry: 3000\r\n\r\n")
        conn.sendall(status_event(live_updates.snapshot()))
        while True:
            try:
                message = status_event(events.get(timeout=15))
            except queue.Empty:
                message = b": keepalive\n\n"
            conn.sendall(message)


def status_event(snapshot):
    return f"event: status\ndata: {json.dumps(snapshot)}\n\n".encode()


def static_file(request, name):
    if request.method not in ("GET", "HEAD"):
        raise ApiError(405, "Method not allowed")
    try:
        filename, content_type = STATIC_FILES[name]
        with open(os.path.join(settings.PWA_DIR, filename), "rb") as f:
            return Response(200, f.read(), content_type=content_type)
    except (KeyError, FileNotFoundError) as error:
        raise ApiError(404, "Not found") from error


def answer(request, clean_path):
    if clean_path == "/pwa":
        return Response(308, b"", "Location: /pwa/\r\n", content_type="text/plain; charset=utf-8")
    if clean_path == "/pwa/api/session":
        return session(request)
    if not clean_path.startswith("/pwa/api/"):
        return static_file(request, clean_path.removeprefix("/pwa/"))
    require_login(request)
    method = "GET" if request.method == "HEAD" else request.method
    handler = ROUTES.get((method, clean_path.removeprefix("/pwa/api/")))
    if handler is None:
        raise ApiError(404, "Not found")
    return handler(request)


def handle(conn, method, path, headers, body, peer):
    """Answers a web app request; returns False when the path belongs to the 360 cloud."""
    if path != "/pwa" and not path.startswith("/pwa/"):
        return False
    clean_path = path.split("?", 1)[0]
    log(f"PWA {method} {clean_path} from={peer}")
    request = Request(method, path, headers, body)
    try:
        if clean_path == "/pwa/api/events":
            stream_events(conn, request)
            return True
        response = answer(request, clean_path)
    except ApiError as error:
        response = Response(error.status, {"error": str(error)})
    conn.sendall(response.encode(with_body=method != "HEAD"))
    return True
