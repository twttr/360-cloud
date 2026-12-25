"""The robot's do-not-disturb time."""

import copy
import datetime
import re
from zoneinfo import ZoneInfo

from . import settings
from .state import STATE


def view():
    strategy = STATE.get("cleaning_strategy") or {}
    entries = strategy.get("value") if isinstance(strategy, dict) else None
    quiet = next((entry for entry in entries or []
                  if isinstance(entry, dict) and entry.get("active") is False), None)
    if quiet is None:
        return {"available": bool(entries), "enabled": False, "start": "22:00", "end": "08:00"}

    def clock(value):
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            return "00:00"
        return f"{seconds // 3600 % 24:02d}:{seconds // 60 % 60:02d}"

    return {"available": True, "enabled": bool(quiet.get("unlock")),
            "start": clock(quiet.get("startTime")), "end": clock(quiet.get("endTime"))}


def prepare(request):
    if not isinstance(request, dict) or not isinstance(request.get("enabled"), bool):
        raise ValueError("Choose whether quiet hours are enabled")
    start, end = request.get("start"), request.get("end")
    if (not isinstance(start, str) or not isinstance(end, str)
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start)
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end)):
        raise ValueError("Choose valid 24-hour start and end times")
    if start == end:
        raise ValueError("Quiet-hour start and end times must differ")

    def seconds(clock):
        hour, minute = (int(part) for part in clock.split(":"))
        return hour * 3600 + minute * 60

    strategy = copy.deepcopy(STATE.get("cleaning_strategy") or {})
    entries = strategy.get("value") if isinstance(strategy.get("value"), list) else []
    timers = [entry for entry in entries if isinstance(entry, dict) and entry.get("active") is True]
    quiet = {"active": False, "startTime": seconds(start), "endTime": seconds(end),
             "unlock": request["enabled"], "period": list(range(7))}
    try:
        timezone = ZoneInfo(settings.SCHEDULE_TIMEZONE)
        offset = datetime.datetime.now(timezone).utcoffset().total_seconds() / 3600
    except Exception:
        offset = 0.0
    return {"timeZone": offset, "appendMode": True, "value": timers + [quiet]}
