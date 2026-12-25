"""Checks for renaming, splitting and merging rooms."""

import base64
import copy

from . import geometry, map_store
from .validation import is_integer


def prepare_room_names(room_names):
    if not isinstance(room_names, list) or not room_names or len(room_names) > 64:
        raise ValueError("Choose one or more rooms to rename")
    try:
        document = map_store.load_map()
        area_setting = copy.deepcopy(document["smartArea"])
        rooms = area_setting["value"]
        map_id = document["mapId"]
        clean_id = document.get("cleanId") or document.get("cleanId2")
        if (not isinstance(rooms, list) or not rooms or not clean_id
                or not is_integer(map_id) or map_id < 0):
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("The current map has no editable rooms") from None
    available = {room.get("id"): room for room in rooms
                 if isinstance(room, dict) and isinstance(room.get("id"), int)}
    seen = set()
    for item in room_names:
        if not isinstance(item, dict):
            raise ValueError("Invalid room name")
        room_id = item.get("id")
        name = item.get("name")
        if (not is_integer(room_id)
                or room_id not in available or room_id in seen):
            raise ValueError("Selected rooms are not on the current map")
        if (not isinstance(name, str) or not name.strip() or len(name.strip()) > 60
                or len(name.strip().encode("utf-8")) > 180
                or any(ord(character) < 32 or ord(character) == 127 for character in name)):
            raise ValueError("Room names must be between 1 and 60 characters")
        seen.add(room_id)
        available[room_id]["name"] = base64.b64encode(name.strip().encode("utf-8")).decode("ascii")
    return str(clean_id), map_id, area_setting


def prepare_room_geometry(request):
    if not isinstance(request, dict) or request.get("action") not in ("split", "merge"):
        raise ValueError("Choose split or merge")
    action = request["action"]
    room_ids = request.get("roomIds")
    expected = 1 if action == "split" else 2
    if (not isinstance(room_ids, list) or len(room_ids) != expected
            or any(not is_integer(room_id) for room_id in room_ids)
            or len(set(room_ids)) != len(room_ids)):
        raise ValueError("Select the required room or rooms")
    try:
        document = map_store.load_map()
        area_setting = copy.deepcopy(document["smartArea"])
        rooms = area_setting["value"]
        map_id = document["mapId"]
        clean_id = document.get("cleanId") or document.get("cleanId2")
        if not isinstance(rooms, list) or not clean_id or not isinstance(map_id, int) or map_id < 0:
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("The current map has no editable rooms") from None
    by_id = {room.get("id"): room for room in rooms if isinstance(room, dict)}
    if any(room_id not in by_id for room_id in room_ids):
        raise ValueError("Selected rooms are not on the current map")
    if action == "split":
        source = by_id[room_ids[0]]
        pieces = geometry.split_polygon(source.get("vertexs") or source.get("vertices"), request.get("line"))
        replacement = copy.deepcopy(source)
        used_ids = set(by_id)
        new_id = next((candidate for candidate in range(max(used_ids) + 1, max(used_ids) + 65)
                       if candidate not in used_ids), None)
        if new_id is None:
            raise ValueError("No room IDs are available")
        replacement["vertexs"] = pieces[0]
        replacement.pop("vertices", None)
        added = copy.deepcopy(source)
        added.update({"id": new_id, "vertexs": pieces[1]})
        added.pop("vertices", None)
        area_setting["value"] = [item for room in rooms
                                 for item in ((replacement, added) if room is source else (room,))]
    else:
        first, second = (by_id[room_id] for room_id in room_ids)
        merged = geometry.merge_polygons(first.get("vertexs") or first.get("vertices"),
                                     second.get("vertexs") or second.get("vertices"))
        replacement = copy.deepcopy(first)
        replacement["vertexs"] = merged
        replacement.pop("vertices", None)
        area_setting["value"] = [replacement if room is first else room
                                 for room in rooms if room is not second]
    area_setting["activeIds"] = []
    return str(clean_id), map_id, area_setting
