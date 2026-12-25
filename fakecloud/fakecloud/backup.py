"""Export and import of the saved maps and the cleaning history."""

import base64
import copy
import json
import time

from . import live_updates, saved_maps
from .state import STATE, save_state
from .validation import is_integer, is_number


def validate_map_document(document):
    if not isinstance(document, dict):
        raise ValueError("Invalid map document")
    width, height = document.get("width"), document.get("height")
    encoded = document.get("map")
    if (not is_integer(width)
            or not is_integer(height)
            or not 1 <= width <= 4096 or not 1 <= height <= 4096
            or width * height > 16777216
            or not isinstance(encoded, str) or not 1 <= len(encoded) <= 24000000):
        raise ValueError("Invalid map dimensions or compressed data")
    try:
        base64.b64decode(encoded.replace(" ", "+"), validate=True)
    except (ValueError, TypeError) as error:
        raise ValueError("Invalid compressed map data") from error
    clean_id = document.get("cleanId") or document.get("cleanId2")
    if clean_id is not None and (not isinstance(clean_id, (str, int)) or len(str(clean_id)) > 180):
        raise ValueError("Invalid map cleaning ID")
    return copy.deepcopy(document)


def validate_run(record):
    if not isinstance(record, dict):
        raise ValueError("Invalid cleaning history entry")
    record_id = record.get("id")
    started = record.get("startedAt")
    ended = record.get("endedAt")
    if (not isinstance(record_id, str) or len(record_id) > 200
            or not all(is_integer(value)
                       for value in (started, ended))
            or not 0 <= started <= ended <= 4102444800000
            or not record_id.endswith(f":{started}")):
        raise ValueError("Invalid cleaning history identity or timestamps")
    result = {"id": record_id, "startedAt": started, "endedAt": ended,
              "cleanArea": record.get("cleanArea", 0),
              "cleanTime": record.get("cleanTime", 0), "mode": record.get("mode"),
              "track": record.get("track", [])}
    for key in ("cleanArea", "cleanTime"):
        value = result[key]
        if (not is_number(value) or not 0 <= value <= 100000000):
            raise ValueError(f"Invalid {key}")
    if result["mode"] is not None and (not isinstance(result["mode"], str) or len(result["mode"]) > 60):
        raise ValueError("Invalid cleaning mode")
    track = result["track"]
    if not isinstance(track, list) or len(track) > 10000:
        raise ValueError("Invalid cleaning trail")
    for point in track:
        if (not isinstance(point, list) or len(point) != 2
                or any(not is_number(value) or abs(value) > 100000000 for value in point)):
            raise ValueError("Invalid cleaning trail coordinates")
    if record.get("map") is not None:
        result["map"] = validate_map_document(record["map"])
    return result


def export_backup():
    maps = []
    for entry in saved_maps.all_entries():
        _, content = saved_maps.read(entry["id"])
        maps.append({"name": entry.get("name", "Saved map"),
                     "document": json.loads(content)})
    return {"format": "360-local-backup", "version": 1,
            "exportedAt": int(time.time() * 1000), "maps": maps,
            "history": STATE.get("history", [])}


def import_backup(payload):
    if not isinstance(payload, dict) or payload.get("format") != "360-local-backup" or payload.get("version") != 1:
        raise ValueError("Choose a 360 Local version 1 backup")
    maps, history = payload.get("maps"), payload.get("history")
    if (not isinstance(maps, list) or not isinstance(history, list)
            or len(maps) > 100 or len(history) > 100):
        raise ValueError("Backups can contain at most 100 maps and 100 cleaning runs")
    imported_maps = 0
    for item in maps:
        if not isinstance(item, dict) or not isinstance(item.get("name", ""), str):
            raise ValueError("Invalid saved map entry")
        document = validate_map_document(item.get("document"))
        existing = saved_maps.all_entries()
        before = len(existing)
        saved_maps.save_snapshot(document, item.get("name", ""), collection=1)
        imported_maps += len(saved_maps.all_entries()) - before
    known = {record.get("id"): record for record in STATE.get("history", [])}
    imported_history = 0
    for item in history:
        record = validate_run(item)
        current = known.get(record["id"])
        if current is None:
            STATE.setdefault("history", []).append(record)
            known[record["id"]] = record
            imported_history += 1
        elif record.get("map") and not current.get("map"):
            current.update(record)
            imported_history += 1
    STATE["history"].sort(key=lambda record: record.get("startedAt", 0))
    del STATE["history"][:-100]
    if imported_history:
        STATE["history_updated_at"] = int(time.time() * 1000)
    save_state()
    live_updates.publish()
    return {"maps": imported_maps, "history": imported_history}
