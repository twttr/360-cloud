"""The server's state, kept in state.json."""

import contextlib
import json
import os
import threading
import time

from . import settings
from .logs import log

STATE = {"sid": None, "pushkey": None, "app_pushkey": None,
         "last_status": None, "last_map_meta": None, "map_requested_at": 0}


def atomic_json(path, value):
    temporary = f"{path}.{threading.get_ident()}.tmp"   # per thread: concurrent writers never share it
    # dumps (C encoder, one call) instead of dump: no thread switch mid-encode, so
    # other threads cannot change STATE under it ("dict changed size" errors)
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    with open(temporary, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def load_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def material_consumption(material):
    consumed = {}
    fields = {"mainBrush": "mainBrushConsume", "sideBrush": "sideBrushConsume",
              "filter": "filterConsume", "sensors": "sensorConsume"}
    for part, field in fields.items():
        with contextlib.suppress(KeyError, TypeError, ValueError):
            consumed[part] = max(0, int(material[field]))
    return consumed


def load_state():
    try:
        with open(settings.PUSHKEY_FILE) as f:
            STATE["pushkey"] = f.read().strip()
            log(f"loaded pushkey: {STATE['pushkey'][:8]}...")
    except FileNotFoundError:
        pass
    try:
        with open(settings.STATE_FILE) as f:
            saved = json.load(f)
        STATE.update({k: v for k, v in saved.items() if v is not None})
        STATE.setdefault("material_status", {}).update(
            material_consumption(STATE.get("material") or {}))
        log(f"loaded state: keys {[k for k in saved if saved[k] is not None]}")
    except FileNotFoundError:
        pass


STATE_SAVE = {"lock": threading.Lock(), "at": 0.0}


def save_state():
    with STATE_SAVE["lock"]:
        try:
            atomic_json(settings.STATE_FILE, {k: v for k, v in STATE.items() if k != "pushkey"})
            STATE_SAVE["at"] = time.monotonic()
        except Exception as e:
            log(f"state save failed: {e}")


def save_state_soon():
    """For per-second status reports: write at most every 30s (SIGTERM saves the rest)."""
    if time.monotonic() - STATE_SAVE["at"] >= 30:
        save_state()


def save_pushkey(k):
    STATE["pushkey"] = k
    with open(settings.PUSHKEY_FILE, "w") as f:
        f.write(k)
