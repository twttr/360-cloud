"""Custom room names, which the robot forgets when it re-saves its map."""

from . import saved_maps, settings
from .logs import log
from .state import STATE, load_json, save_state
from .validation import is_integer


def map_rooms(document):
    smart_area = document.get("smartArea") if isinstance(document, dict) else None
    rooms = smart_area.get("value") if isinstance(smart_area, dict) else None
    return [room for room in rooms if isinstance(room, dict)] if isinstance(rooms, list) else []


def robot_room_names(document):
    return {str(room.get("id")): room.get("name") for room in map_rooms(document)}


def room_shapes(document):
    return {str(room.get("id")): len(room.get("vertexs") or []) for room in map_rooms(document)}


def custom_room_names(names, document):
    robot_names = robot_room_names(document)
    return {room_id: name for room_id, name in names.items() if name != robot_names.get(room_id)}


def carry_room_names(previous, document):
    """The robot gives a rotated or re-saved map a new id; names must follow the rooms."""
    saved = STATE.setdefault("room_names", {})
    map_id, previous_id = str(document.get("mapId")), str(previous.get("mapId"))
    if (map_id == previous_id or not room_shapes(document)
            or room_shapes(document) != room_shapes(previous)
            or custom_room_names(saved.get(map_id, {}), document)):
        return False
    names = custom_room_names(saved.get(previous_id, {}), document)
    if not names:
        return False
    saved[map_id] = names
    log(f"   room names carried from map {previous_id} to {map_id}")
    return True


def restore_lost_room_names():
    """Once: names set before carry_room_names existed stayed behind on an older map id."""
    document = load_json(settings.MAP_FILE)
    if STATE.get("room_names_restored") or not isinstance(document, dict):
        return
    for entry in reversed(saved_maps.all_entries()):
        try:
            previous = load_json(saved_maps.path_of(entry["id"]))
        except ValueError:
            continue
        if isinstance(previous, dict) and carry_room_names(previous, document):
            break
    STATE["room_names_restored"] = True
    save_state()


def remember_room_names(map_id, area_setting):
    if not is_integer(map_id) or map_id < 0:
        return
    rooms = area_setting.get("value") if isinstance(area_setting, dict) else None
    if not isinstance(rooms, list):
        return
    names = {str(room["id"]): room["name"] for room in rooms
             if isinstance(room, dict) and isinstance(room.get("id"), int)
             and isinstance(room.get("name"), str)}
    document = load_json(settings.MAP_FILE, {})
    if document.get("mapId") == map_id:
        names = custom_room_names(names, document)
    STATE.setdefault("room_names", {})[str(map_id)] = names
    save_state()


def persistent_room_names(map_id):
    if not is_integer(map_id) or map_id < 0:
        return {}
    saved = STATE.get("room_names", {})
    if str(map_id) in saved:
        return saved[str(map_id)]
    pending = STATE.get("room_cleaning") or {}
    area_setting = pending.get("areaSetting") or {}
    if area_setting.get("mapId") == map_id:
        remember_room_names(map_id, area_setting)
        return STATE.get("room_names", {}).get(str(map_id), {})
    return {}
