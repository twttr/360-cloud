"""The current map, as the robot uploads it and as the clients see it."""

import email.policy
import json
import time
from email.parser import BytesParser

from . import live_updates, room_naming, saved_maps, settings
from .logs import log
from .state import STATE, atomic_json, load_json, save_state


def load_map():
    with open(settings.MAP_FILE) as f:
        document = json.load(f)
    robot_names = room_naming.robot_room_names(document)
    pending = STATE.get("room_cleaning") or {}
    clean_id = document.get("cleanId") or document.get("cleanId2")
    if (pending.get("cleanId") == str(clean_id)
            and isinstance(pending.get("areaSetting"), dict)):
        document["smartArea"] = pending["areaSetting"]
    names = room_naming.persistent_room_names(document.get("mapId"))
    for room in room_naming.map_rooms(document):
        room_id = str(room.get("id"))
        room["name"] = names.get(room_id) or robot_names.get(room_id) or room.get("name")
    return document


def store_map(document):
    if not isinstance(document, dict) or not document.get("map"):
        return False
    if not document.get("width") or not document.get("height"):
        return False
    previous = load_json(settings.MAP_FILE)
    if previous and saved_maps.map_identity(previous) != saved_maps.map_identity(document):
        saved_maps.archive_current_map()
        room_naming.carry_room_names(previous, document)
    atomic_json(settings.MAP_FILE, document)
    STATE["map_updated_at"] = int(time.time() * 1000)
    save_state()
    live_updates.publish()
    log(f"   -> stored map {document['width']}x{document['height']}")
    return True


def store_map_upload(content_type, body):
    message = BytesParser(policy=email.policy.default).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    for part in message.iter_parts():
        payload = part.get_payload(decode=True) or b""
        try:
            document = json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            continue
        if store_map(document):
            return True
    return False
