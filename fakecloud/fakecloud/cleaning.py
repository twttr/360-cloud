"""Room, zone and no-go commands for the robot."""

import copy
import json
import math

from . import map_store, robot, settings
from .state import STATE, save_state
from .validation import is_integer, is_number


def prepare_room_cleaning(room_ids, repeats=1):
    if (not isinstance(room_ids, list) or not room_ids or len(room_ids) > 64
            or any(not is_integer(room_id)
                   for room_id in room_ids)
            or len(set(room_ids)) != len(room_ids)):
        raise ValueError("Choose one or more distinct rooms")
    if not is_integer(repeats) or repeats not in (1, 2):
        raise ValueError("Choose one or two cleaning passes")
    try:
        document = map_store.load_map()
    except (FileNotFoundError, ValueError):
        raise ValueError("Map is not available yet") from None
    smart_area = document.get("smartArea")
    rooms = smart_area.get("value") if isinstance(smart_area, dict) else None
    if not isinstance(rooms, list) or not rooms:
        raise ValueError("This map has no selectable rooms")
    available = {room.get("id") for room in rooms
                 if isinstance(room, dict) and isinstance(room.get("id"), int)}
    if any(room_id not in available for room_id in room_ids):
        raise ValueError("Selected rooms are not on the current map")
    clean_id = document.get("cleanId") or document.get("cleanId2")
    if not clean_id:
        raise ValueError("The current map has no cleaning ID")
    area_setting = copy.deepcopy(smart_area)
    area_setting["activeIds"] = room_ids
    area_setting["autoOrder"] = False
    area_setting["cleanTimes"] = repeats
    for room in area_setting.get("value", []):
        if room.get("id") in room_ids:
            room["cleanTimes"] = repeats
    return str(clean_id), area_setting


def save_area_setting(clean_id, area_setting, usid, taskid, cmd="start", map_id=0):
    STATE["room_cleaning"] = {"cleanId": str(clean_id), "areaSetting": area_setting}
    save_state()
    data = {"cleanid": str(clean_id), "cmd": cmd, "mapId": map_id, "mapUrl": ""}
    return robot.send_command("26100", data, usid=usid, taskid=taskid, raw=True)


def start_room_cleaning(clean_id, area_setting, usid, taskid):
    return save_area_setting(clean_id, area_setting, usid, taskid)


def prepare_zone_cleaning(zones, repeats):
    if (not isinstance(zones, list) or not zones or len(zones) > 8
            or not is_integer(repeats)
            or repeats not in (1, 2)):
        raise ValueError("Choose up to eight zones and one or two cleaning passes")
    normalized = []
    for zone in zones:
        if (not isinstance(zone, list) or len(zone) != 4
                or any(not is_number(value) or abs(value) > 100000 for value in zone)):
            raise ValueError("Invalid zone coordinates")
        x1, y1, x2, y2 = (round(value) for value in zone)
        left, right = sorted((x1, x2))
        top, bottom = sorted((y1, y2))
        if right - left < 250 or bottom - top < 250:
            raise ValueError("Each zone must be at least 0.25 m wide and high")
        if right - left > 20000 or bottom - top > 20000:
            raise ValueError("Each zone must be smaller than 20 m in both directions")
        normalized.append([left, top, right, bottom])
    try:
        with open(settings.MAP_FILE) as f:
            document = json.load(f)
        map_id = document["mapId"]
        if not is_integer(map_id) or map_id < 0:
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("Map is not available yet") from None
    return map_id, normalized, repeats


def start_zone_cleaning(zones, repeats, usid, taskid):
    map_id, normalized, repeats = prepare_zone_cleaning(zones, repeats)
    areas = []
    for index, (left, top, right, bottom) in enumerate(normalized):
        area = {
            "active": "depth",
            "forbidType": "all",
            "vertexs": [[right, top], [left, top], [left, bottom], [right, bottom]],
            "id": index + 1,
            "tag": "",
            "name": f"rect{index + 1}",
            "relativeRoom": -1,
        }
        if repeats == 2:
            area["cleanTimes"] = repeats
        areas.append(area)
    payload = {
        "cmds": [
            {"infoType": "21023", "data": {
                "mapId": map_id, "cleanId": [-2], "extraAreas": areas,
            }},
            {"infoType": "21005", "data": {"mode": "reAppointClean"}},
        ],
        "mainCmds": ["21005"],
    }
    return robot.send_command("30000", payload, usid=usid, taskid=taskid)


def prepare_restrictions(restrictions):
    if not isinstance(restrictions, list) or len(restrictions) > 30:
        raise ValueError("Choose up to 30 no-go zones and virtual walls")
    try:
        with open(settings.MAP_FILE) as f:
            document = json.load(f)
        map_id = document["mapId"]
        if not is_integer(map_id) or map_id < 0:
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("Map is not available yet") from None
    areas = []
    for index, restriction in enumerate(restrictions):
        if not isinstance(restriction, dict):
            raise ValueError("Invalid map restriction")
        kind = restriction.get("type")
        coordinates = restriction.get("zone" if kind == "forbid" else "points")
        if (kind not in ("forbid", "line") or not isinstance(coordinates, list)
                or len(coordinates) != 4
                or any(not is_number(value) or abs(value) > 100000 for value in coordinates)):
            raise ValueError("Invalid restriction coordinates")
        x1, y1, x2, y2 = (round(value) for value in coordinates)
        area = {
            "active": kind,
            "forbidType": "all",
            "id": index + 1,
            "tag": "forever",
            "relativeRoom": -1,
        }
        if kind == "forbid":
            left, right = sorted((x1, x2))
            top, bottom = sorted((y1, y2))
            if right - left < 250 or bottom - top < 250:
                raise ValueError("Each no-go zone must be at least 0.25 m wide and high")
            if right - left > 20000 or bottom - top > 20000:
                raise ValueError("Each no-go zone must be smaller than 20 m in both directions")
            area.update({
                "name": f"rect{index + 1}",
                "vertexs": [[right, top], [left, top], [left, bottom], [right, bottom]],
            })
        else:
            length = math.hypot(x2 - x1, y2 - y1)
            if length < 100 or length > 20000:
                raise ValueError("Each virtual wall must be between 0.1 m and 20 m long")
            area.update({"name": f"LineForbid{index + 1}", "vertexs": [[x1, y1], [x2, y2]]})
        areas.append(area)
    return map_id, areas


def save_restrictions(restrictions, usid, taskid):
    map_id, areas = prepare_restrictions(restrictions)
    payload = {
        "cmds": [
            {"infoType": "21003", "data": {"value": areas, "mapId": map_id}},
            {"infoType": "21023", "data": {
                "cleanId": [area["id"] for area in areas] + [-1],
                "extraAreas": [], "mapId": map_id,
            }},
        ],
        "mainCmds": [""],
    }
    return robot.send_command("30000", payload, usid=usid, taskid=taskid)
