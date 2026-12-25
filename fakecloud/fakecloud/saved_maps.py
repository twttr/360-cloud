"""Map snapshots kept on disk."""

import hashlib
import json
import os
import re
import secrets
import threading
import time

from . import live_updates, settings
from .logs import log
from .state import STATE, atomic_json, load_json, save_state

LOCK = threading.Lock()


def map_identity(document):
    if not isinstance(document, dict):
        return None
    clean_id = document.get("cleanId") or document.get("cleanId2")
    map_id = document.get("mapId")
    if clean_id is None and map_id is None:
        return None
    return f"{clean_id or ''}:{map_id if map_id is not None else ''}"


def all_entries():
    entries = load_json(settings.SAVED_MAPS_FILE, [])
    return entries if isinstance(entries, list) else []


def find(map_id):
    if not isinstance(map_id, str) or not re.fullmatch(r"[0-9a-f]{24}", map_id):
        return None
    return next((entry for entry in all_entries()
                 if isinstance(entry, dict) and entry.get("id") == map_id), None)


def path_of(map_id):
    if not isinstance(map_id, str) or not re.fullmatch(r"[0-9a-f]{24}", map_id):
        raise ValueError("Invalid saved map ID")
    return os.path.join(settings.MAPS_DIR, map_id + ".json")


def read(map_id):
    entry = find(map_id)
    if entry is None:
        raise ValueError("Saved map not found")
    with open(path_of(map_id), "rb") as f:
        content = f.read()
    if hashlib.md5(content).hexdigest() != entry.get("md5"):
        raise ValueError("Saved map failed its integrity check")
    return entry, content


def save_snapshot(document, name="", collection=0):
    if not isinstance(document, dict) or not document.get("map"):
        raise ValueError("Map is not available")
    if not isinstance(name, str) or len(name.strip()) > 60:
        raise ValueError("Map names must be at most 60 characters")
    content = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
    digest = hashlib.md5(content).hexdigest()
    identity = map_identity(document)
    with LOCK:
        entries = all_entries()
        existing = next((entry for entry in entries
                         if entry.get("identity") == identity and entry.get("md5") == digest), None)
        if existing:
            return existing
        map_id = secrets.token_hex(12)
        entry = {
            "id": map_id,
            "name": name.strip() or f"Map {len(entries) + 1}",
            "identity": identity,
            "cleanId": str(document.get("cleanId") or document.get("cleanId2") or map_id),
            "mapId": document.get("mapId"),
            "createdAt": int(time.time() * 1000),
            "isCollection": 1 if collection else 0,
            "md5": digest,
            "size": len(content),
        }
        temporary = path_of(map_id) + ".tmp"
        with open(temporary, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path_of(map_id))
        entries.append(entry)
        atomic_json(settings.SAVED_MAPS_FILE, entries)
    STATE["saved_maps_updated_at"] = int(time.time() * 1000)
    save_state()
    live_updates.publish()
    log(f"   -> saved map snapshot {map_id} ({len(content)} bytes)")
    return entry


def archive_current_map():
    document = load_json(settings.MAP_FILE)
    if document and document.get("map"):
        clean_id = document.get("cleanId") or document.get("cleanId2") or "previous"
        save_snapshot(document, f"Previous map {clean_id}")


def download_url(entry):
    return f"http://{settings.FAKE_IP}:{settings.HTTP_PORT}/clean/record/downloadMap?id={entry['id']}"
