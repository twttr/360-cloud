"""Settings from the environment, and the live config file."""

import datetime
import json
import os

from .logs import log

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTTP_PORT = int(os.environ.get("HTTP_PORT", "18080"))
TLS_PORT = int(os.environ.get("TLS_PORT", "18443"))
FAKE_IP = os.environ.get("FAKE_IP", "")
TAILNET_IP = os.environ.get("TAILNET_IP", "")   # if set, tailnet clients get this in list/get
# publicly trusted chain: the robot's bootstrap client validates it (not the hostname)
CERT = os.environ.get("CERT", os.path.join(BASE_DIR, "le.crt"))
KEY = os.environ.get("KEY", os.path.join(BASE_DIR, "le.key"))
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR)
PUSHKEY_FILE = os.environ.get("PUSHKEY_FILE", os.path.join(DATA_DIR, "pushkey.txt"))
STATE_FILE = os.path.join(DATA_DIR, "state.json")
MAP_FILE = os.path.join(DATA_DIR, "map.json")
MAPS_DIR = os.path.join(DATA_DIR, "maps")
SAVED_MAPS_FILE = os.path.join(DATA_DIR, "maps.json")
LOGDIR = os.environ.get("LOGDIR", os.path.join(DATA_DIR, "fc_logs"))
CONFIG_FILE = os.environ.get("CONFIG_FILE", "/tmp/fakecloud_config.json")
ROBOT_SN = os.environ.get("ROBOT_SN", "")
APP_QID = os.environ.get("APP_QID", "")
PWA_TOKEN = os.environ.get("PWA_TOKEN", "")
SCHEDULE_TIMEZONE = os.environ.get("SCHEDULE_TIMEZONE", "Europe/Berlin")
PWA_DIR = os.path.join(BASE_DIR, "pwa")
LIVE_CONFIG = {"mtime": 0, "cfg": {}}
DEFAULTS = {
    "list_get_answer": None,      # None -> f"{FAKE_IP}:{TLS_PORT}"
    "debug_capture": False,
    "path_reply_test": False,
}


def create_directories():
    for directory in (DATA_DIR, MAPS_DIR, LOGDIR):
        os.makedirs(directory, exist_ok=True)


def live_config():
    try:
        m = os.path.getmtime(CONFIG_FILE)
        if m != LIVE_CONFIG["mtime"]:
            with open(CONFIG_FILE) as f:
                LIVE_CONFIG["cfg"] = json.load(f)
            LIVE_CONFIG["mtime"] = m
            log(f"config reloaded: {LIVE_CONFIG['cfg']}")
    except FileNotFoundError:
        LIVE_CONFIG["cfg"] = {}
    except Exception as e:
        log(f"config error: {e}")
    out = dict(DEFAULTS)
    out.update(LIVE_CONFIG["cfg"])
    return out


def capture(kind, data):
    """Save one message to LOGDIR while debug_capture is on; never break the reply over it."""
    if not live_config().get("debug_capture"):
        return
    path = os.path.join(LOGDIR, f"{kind}_{datetime.datetime.now():%Y%m%d_%H%M%S_%f}.bin")
    try:
        with open(path, "wb") as f:
            f.write(data)
    except OSError as e:
        log(f"   capture failed: {e}")
        return
    log(f"   {kind}[{len(data)}] -> {path}")
