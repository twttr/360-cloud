"""The current cleaning run, its path, and the cleaning history."""

import json
import time

from . import robot, settings
from .logs import log
from .state import STATE, save_state
from .validation import is_integer, is_number


def is_docked(status):
    return (status or {}).get("mode") in ("charge", "charging")


def save_run(run, ended_at):
    duration = run.get("cleanTime")
    if not run.get("cleanId") or not isinstance(duration, (int, float)) or duration <= 0:
        return
    if not run.get("cleanArea") and duration < 60:
        return
    track = STATE.get("track") or {}
    started_at = track.get("startedAt") or int(ended_at - duration * 1000)
    record_id = f"{run['cleanId']}:{started_at}"
    if any(record.get("startedAt") == started_at and record.get("cleanTime") == duration
           for record in STATE.get("history", [])):
        return
    existing = find_run(record_id)
    try:
        with open(settings.MAP_FILE) as f:
            map_document = json.load(f)
    except (FileNotFoundError, ValueError):
        map_document = None
    record = {
        "id": record_id,
        "startedAt": started_at,
        "endedAt": ended_at,
        "cleanArea": run.get("cleanArea", 0),
        "cleanTime": duration,
        "mode": run.get("lastSubMode") or run.get("subMode"),
        "track": run_points(track),
        "map": map_document,
    }
    if existing:
        existing.update(record)
    else:
        history = STATE.setdefault("history", [])
        history.append(record)
        del history[:-100]
    STATE["history_updated_at"] = int(time.time() * 1000)


def reported_at(status):
    if isinstance(status.get("timeStamp"), (int, float)):
        return int(status["timeStamp"] * 1000)
    return int(time.time() * 1000)


def save_replaced_run(status):
    """Saves a run that never reached the dock once the next one starts."""
    previous = STATE.get("last_status") or {}
    duration, current_time = previous.get("cleanTime"), status.get("cleanTime")
    restarted = (isinstance(current_time, (int, float)) and isinstance(duration, (int, float))
                 and current_time < duration)
    if restarted or status.get("cleanId") != previous.get("cleanId"):
        save_run(previous, reported_at(status))


def save_docked_run(status):
    track = STATE.get("track") or {}
    if (not is_docked(status) or track.get("cleanId") != status.get("cleanId")
            or not isinstance(status.get("cleanTime"), (int, float))):
        return
    ended_at = reported_at(status)
    if is_docked(STATE.get("last_status")):
        ended_at = int(track["startedAt"] + status["cleanTime"] * 1000)
    save_run(status, ended_at)


def find_run(record_id):
    if not isinstance(record_id, str) or len(record_id) > 200:
        return None
    return next((record for record in STATE.get("history", [])
                 if record.get("id") == record_id), None)


def update_track(status):
    position = status.get("pos")
    clean_id = status.get("cleanId")
    if (not clean_id or not isinstance(position, list) or len(position) < 2
            or any(not is_number(value) for value in position[:2])):
        return
    point = [int(value) if float(value).is_integer() else value for value in position[:2]]
    previous = STATE.get("last_status") or {}
    track = STATE.get("track") or {}
    clean_time = status.get("cleanTime")
    previous_time = previous.get("cleanTime")
    restarted = (isinstance(clean_time, (int, float))
                 and isinstance(previous_time, (int, float))
                 and clean_time < previous_time)
    # Once its report is accepted the robot reports the finished run under a new cleanId.
    same_run = track.get("cleanId") == clean_id or (is_number(clean_time) and clean_time == previous_time)
    if not track or restarted or not same_run:
        started_at = int(time.time() * 1000)
        if isinstance(status.get("timeStamp"), (int, float)):
            started_at = int(status["timeStamp"] * 1000)
        if isinstance(clean_time, (int, float)):
            started_at -= int(clean_time * 1000)
        track = {"cleanId": clean_id, "points": [], "startedAt": started_at,
                 "previousPathId": (track.get("path") or {}).get("id")}
    if not is_docked(status):
        track.pop("pathComplete", None)
    points = track.setdefault("points", [])
    if not points or points[-1] != point:
        points.append(point)
        del points[:-10000]
    STATE["track"] = track


MAX_PATH_POINTS = 10000
PATH_POLL = {"run_state": None, "attempts": 0}


def run_points(track):
    """The robot's own path, or the reported positions while that is missing."""
    positions = track.get("points", [])
    path = (track.get("path") or {}).get("points", [])
    return path if len(path) > len(positions) else positions


def is_position(point):
    return (isinstance(point, list) and len(point) == 2
            and all(is_number(value) for value in point))


def store_path(data):
    track = STATE.get("track")
    if not track or track.get("pathComplete") or not isinstance(data, dict):
        return
    path_id, start, total = (data.get(key) for key in ("pathID", "startPos", "totalPoints"))
    received = data.get("posArray") or []
    if (any(not is_integer(value) or value < 0
            for value in (path_id, start, total))
            or path_id == track.get("previousPathId")
            or not isinstance(received, list) or not all(map(is_position, received))):
        return
    path = track.get("path") or {}
    known = path.get("points", [])
    if path.get("id") != path_id or total < len(known):
        known = []
    if start <= len(known) < start + len(received):
        known = (known[:start] + received)[:MAX_PATH_POINTS]
    track["path"] = {"id": path_id, "points": known}
    if is_docked(STATE.get("last_status")) and len(known) >= min(total, MAX_PATH_POINTS):
        track["pathComplete"] = True
        record = find_run(f"{track['cleanId']}:{track['startedAt']}")
        if record:
            record["track"] = run_points(track)
            STATE["history_updated_at"] = int(time.time() * 1000)
        save_state()


def request_path():
    """Asks for the points still missing; gives up when an idle robot does not answer."""
    track, status = STATE.get("track") or {}, STATE.get("last_status") or {}
    if (not robot.is_online() or not track or track.get("pathComplete")
            or not status.get("cleanTime")
            or (status.get("cleanId") != track.get("cleanId") and not is_docked(status))):
        return
    run_state = (track["startedAt"], status["cleanTime"], is_docked(status))
    if PATH_POLL["run_state"] != run_state:
        PATH_POLL.update(run_state=run_state, attempts=0)
    if PATH_POLL["attempts"] >= 6:
        return
    PATH_POLL["attempts"] += 1
    known = (track.get("path") or {}).get("points", [])
    robot.send_command("21011", {"startPos": len(known), "userId": "0", "mask": 0}, usid="pwa")


def path_worker():
    while True:
        time.sleep(10)
        try:
            request_path()
        except Exception as error:
            log(f"   path request failed: {error!r}")
