"""Cleaning schedules."""

import copy
import datetime
import re
import secrets
import threading
import time
from zoneinfo import ZoneInfo

from . import cleaning, live_updates, robot, settings
from .logs import log
from .state import STATE, save_state
from .validation import is_integer

LOCK = threading.Lock()


def validate_schedule(request):
    if not isinstance(request, dict):
        raise ValueError("Invalid schedule")
    name = request.get("name", "")
    if not isinstance(name, str):
        raise ValueError("Invalid schedule name")
    name = name.strip()[:60]
    at = request.get("time")
    if not isinstance(at, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
        raise ValueError("Choose a valid time")
    days = request.get("days")
    if (not isinstance(days, list) or not days or len(days) > 7
            or any(not is_integer(day) or day < 0 or day > 6
                   for day in days)
            or len(set(days)) != len(days)):
        raise ValueError("Choose one or more distinct weekdays")
    target = request.get("target")
    if not isinstance(target, dict):
        raise ValueError("Choose a cleaning target")
    target_type = target.get("type")
    repeats = target.get("repeats", 1)
    if not is_integer(repeats) or repeats not in (1, 2):
        raise ValueError("Choose one or two cleaning passes")
    normalized_target = {"type": target_type, "repeats": repeats}
    if target_type == "rooms":
        room_ids = target.get("roomIds")
        cleaning.prepare_room_cleaning(room_ids, repeats)
        normalized_target["roomIds"] = room_ids
    elif target_type == "zone":
        _, zones, _ = cleaning.prepare_zone_cleaning(target.get("zones"), repeats)
        normalized_target["zones"] = zones
    elif target_type != "all":
        raise ValueError("Unknown cleaning target")
    enabled = request.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("Invalid enabled state")
    return {"name": name, "time": at, "days": sorted(days),
            "target": normalized_target, "enabled": enabled}


def run_target(target, schedule_id):
    taskid = secrets.token_hex(8)
    usid = f"schedule:{schedule_id}"
    if target["type"] == "all":
        return robot.send_command("21005", {"mode": "smartClean", "globalCleanTimes": target["repeats"]},
                                  usid=usid, taskid=taskid)
    if target["type"] == "rooms":
        clean_id, area_setting = cleaning.prepare_room_cleaning(target["roomIds"], target["repeats"])
        return cleaning.start_room_cleaning(clean_id, area_setting, usid, taskid)
    return cleaning.start_zone_cleaning(target["zones"], target["repeats"], usid, taskid)


def take_due(now):
    """Returns the schedules to run in this minute, each of them once."""
    run_key = now.strftime("%Y-%m-%dT%H:%M")
    due = []
    with LOCK:
        for schedule in STATE.get("schedules", []):
            if (schedule.get("enabled") and now.weekday() in schedule.get("days", [])
                    and schedule.get("time") == now.strftime("%H:%M")
                    and schedule.get("lastRunKey") != run_key):
                schedule["lastRunKey"] = run_key
                due.append(copy.deepcopy(schedule))
        if due:
            save_state()
    return due


def run(schedule):
    if not robot.is_online():
        result = "Robot was offline"
    else:
        try:
            sent = run_target(schedule["target"], schedule["id"])
            result = "Command sent" if sent else "Command could not be sent"
        except (ValueError, AttributeError, KeyError, TypeError) as error:
            result = f"Failed: {error}"
    with LOCK:
        current = next((item for item in STATE.get("schedules", [])
                        if item.get("id") == schedule["id"]), None)
        if current:
            current["lastRunAt"] = int(time.time() * 1000)
            current["lastRunStatus"] = result
            save_state()
    log(f"   schedule {schedule['id']} ({schedule.get('name') or schedule['time']}): {result}")
    live_updates.publish()


def worker():
    try:
        timezone = ZoneInfo(settings.SCHEDULE_TIMEZONE)
    except Exception as error:
        log(f"schedule timezone {settings.SCHEDULE_TIMEZONE!r} unavailable: {error}; using UTC")
        timezone = datetime.UTC
    time.sleep(10)
    while True:
        for schedule in take_due(datetime.datetime.now(timezone)):
            run(schedule)
        time.sleep(15)
