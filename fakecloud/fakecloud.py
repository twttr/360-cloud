#!/usr/bin/env python3
"""
fakecloud.py v2.1 — fake/hybrid 360 cloud for the S7 (research tool).

One process, stdlib only. Listens on a plain and a TLS port; each connection is
auto-detected by first bytes: TLS ClientHello / HTTP / push 0x0005 / raw.

Features:
  * answers the robot's endpoints (register issues OUR sid+pushKey; list/get
    points the push channel at us; OTA blocked hasNew:0; errno:0 acks elsewhere)
  * ClientHello fingerprinting on every TLS attempt
  * TLS splice-relay to the REAL cloud for connections we don't terminate
  * auto-hybrid: terminate by default; a strict-client UNKNOWN_CA alert flips us
    into relay mode for relay_window seconds (bootstrap passes, steady-state stays
    local) — the flip validated manually 2026-12-13
  * reset_fps: instantly TCP-reset matching ClientHellos (plaintext-fallback probe)
  * dual certs: self-signed (default) or publicly-trusted (CERT_LE) chosen
    per-connection via config "cert" (public-CA acceptance probe)
  * HTTP relay: non-faked paths reverse-proxied to the real host (app keeps working)
  * push channel: local parse+ack (+decrypt with issued pushKey) or relay+tap
  * installable PWA: authenticated status, consumables, controls, and live events
  * live config: /tmp/fakecloud_config.json re-read on every connection:

    {
      "relay_unknown_tls": false,        // force-relay all non-lenient TLS
      "lenient_fps": [],                 // fps always terminated locally
      "auto_hybrid": true,               // relay window on strict alert
      "relay_window": 120,
      "reset_fps": [],                   // RST these fps instantly
      "cert": "selfsign",                // or "le"
      "push_upstream": null,             // e.g. "47.254.151.104:443" -> relay+tap
      "http_relay": true,                // relay non-faked HTTP to real host
      "list_get_answer": null,           // default "<FAKE_IP>:<TLS_PORT>"
      "debug_capture": false             // raw HTTP/push captures + verbose headers
    }

Static env: HTTP_PORT(18080) TLS_PORT(18443, 0=off) FAKE_IP CERT KEY
CERT_LE KEY_LE (default /tmp/ts_cert/...) INJECT_FILE PUSHKEY_FILE LOGDIR
"""

import base64
import copy
import datetime
import hashlib
import ipaddress
import json
import math
import os
import queue
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.request
from fractions import Fraction
from urllib.parse import parse_qs, urlencode
from zoneinfo import ZoneInfo

D = os.path.dirname(os.path.abspath(__file__))

HTTP_PORT = int(os.environ.get("HTTP_PORT", "18080"))
TLS_PORT = int(os.environ.get("TLS_PORT", "18443"))
FAKE_IP = os.environ.get("FAKE_IP", "")
TAILNET_IP = os.environ.get("TAILNET_IP", "")   # if set, tailnet clients get this in list/get
CERT = os.environ.get("CERT", os.path.join(D, "fakecloud.crt"))
KEY = os.environ.get("KEY", os.path.join(D, "fakecloud.key"))
CERT_LE = os.environ.get("CERT_LE", "/tmp/ts_cert/le.crt")
KEY_LE = os.environ.get("KEY_LE", "/tmp/ts_cert/le.key")
INJECT_FILE = os.environ.get("INJECT_FILE", "/tmp/fakecloud_inject.json")
DATA_DIR = os.environ.get("DATA_DIR", D)
os.makedirs(DATA_DIR, exist_ok=True)
PUSHKEY_FILE = os.environ.get("PUSHKEY_FILE", os.path.join(DATA_DIR, "pushkey.txt"))
STATE_FILE = os.path.join(DATA_DIR, "state.json")
MAP_FILE = os.path.join(DATA_DIR, "map.json")
MAPS_DIR = os.path.join(DATA_DIR, "maps")
SAVED_MAPS_FILE = os.path.join(DATA_DIR, "maps.json")
os.makedirs(MAPS_DIR, exist_ok=True)
LOGDIR = os.environ.get("LOGDIR", os.path.join(DATA_DIR, "fc_logs"))
CONFIG_FILE = os.environ.get("CONFIG_FILE", "/tmp/fakecloud_config.json")
ROBOT_SN = os.environ.get("ROBOT_SN", "")
APP_QID = os.environ.get("APP_QID", "")
PWA_TOKEN = os.environ.get("PWA_TOKEN", "")
SCHEDULE_TIMEZONE = os.environ.get("SCHEDULE_TIMEZONE", "Europe/Berlin")
PWA_DIR = os.path.join(D, "pwa")

os.makedirs(LOGDIR, exist_ok=True)
LOG = open(os.path.join(LOGDIR, "hits.log"), "a", buffering=1)
_LOCK = threading.Lock()

try:
    from Crypto.Cipher import AES
    HAVE_AES = True
except Exception:
    HAVE_AES = False


def log(msg):
    line = datetime.datetime.now().isoformat(timespec="milliseconds") + " " + msg
    with _LOCK:
        print(line, flush=True)
        LOG.write(line + "\n")


# ------------------------------------------------------------- live config

_CFG = {"mtime": 0, "cfg": {}}
DEFAULT_CFG = {
    "relay_unknown_tls": False,   # manual override: relay ALL non-whitelisted TLS
    "lenient_fps": [],
    "auto_hybrid": True,          # terminate by default; on strict-client alert,
                                  # relay everything for relay_window seconds
    "relay_window": 120,
    "reset_fps": [],              # TCP-reset these ClientHello fps instantly
                                  # (probes robot plaintext fallback)
    "cert": "selfsign",           # or "le" -> use CERT_LE/KEY_LE
    "push_upstream": None,
    "http_relay": True,
    "list_get_answer": None,      # None -> f"{FAKE_IP}:{TLS_PORT}"
    "debug_capture": False,
}

# auto-hybrid state (per process; single robot is fine)
HYBRID = {"relay_until": 0.0}


def cfg():
    try:
        m = os.path.getmtime(CONFIG_FILE)
        if m != _CFG["mtime"]:
            with open(CONFIG_FILE) as f:
                _CFG["cfg"] = json.load(f)
            _CFG["mtime"] = m
            log(f"config reloaded: {_CFG['cfg']}")
    except FileNotFoundError:
        _CFG["cfg"] = {}
    except Exception as e:
        log(f"config error: {e}")
    out = dict(DEFAULT_CFG)
    out.update(_CFG["cfg"])
    return out


# ------------------------------------------------------------- DNS (DoH)

_DNS_CACHE = {}
DNS_FALLBACK = {
    "q.smart.360.cn": ["104.192.110.218", "47.254.134.172", "47.254.131.120"],
    "mdm.openapi.360.cn": ["104.192.110.216"],
    "ota5.jia.360.cn": ["104.192.110.244", "101.198.192.69"],
}


def real_ip(host):
    """Resolve via DoH (local DNS is poisoned by our own rewrites)."""
    ent = _DNS_CACHE.get(host)
    if ent and time.time() < ent[1]:
        return ent[0]
    ip = None
    try:
        req = urllib.request.Request(
            f"https://1.1.1.1/dns-query?name={host}&type=A",
            headers={"accept": "application/dns-json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            for a in json.loads(r.read()).get("Answer", []):
                if a.get("type") == 1:
                    ip = a["data"]
                    break
    except Exception as e:
        log(f"DoH failed for {host}: {e}")
    if not ip:
        ip = (DNS_FALLBACK.get(host) or [None])[0]
    if ip:
        _DNS_CACHE[host] = (ip, time.time() + 300)
    return ip


# ------------------------------------------------------------- TCP splice

def splice(client, upstream_host, upstream_port, tag=""):
    """Byte-transparent bidirectional relay. Client socket may have peeked
    but unconsumed data — fine, it stays in its kernel buffer."""
    try:
        up = socket.create_connection((upstream_host, upstream_port), timeout=10)
    except Exception as e:
        log(f"SPLICE{tag} upstream {upstream_host}:{upstream_port} failed: {e}")
        try:
            client.close()
        except Exception:
            pass
        return
    log(f"SPLICE{tag} -> {upstream_host}:{upstream_port}")
    client.settimeout(None)
    up.settimeout(None)
    counts = {"up": 0, "down": 0}

    def pump(a, b, name):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                counts[name] += len(data)
                b.sendall(data)
        except Exception:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

    t = threading.Thread(target=pump, args=(up, client, "down"), daemon=True)
    t.start()
    pump(client, up, "up")
    t.join(timeout=5)
    log(f"SPLICE{tag} closed: up={counts['up']}B down={counts['down']}B")


# ------------------------------------------------------------- ClientHello

def parse_client_hello(buf):
    """Minimal parse -> (sni, fingerprint) or (None, None)."""
    try:
        if buf[0] != 0x16:
            return None, None
        rec_len = int.from_bytes(buf[3:5], "big")
        hs = buf[5:5 + rec_len]
        if hs[0] != 0x01:
            return None, None
        p = 4 + 2 + 32                      # hs type+len(3), version(2), random(32)
        ver = int.from_bytes(hs[4:6], "big")
        sid_len = hs[p]; p += 1 + sid_len
        cs_len = int.from_bytes(hs[p:p + 2], "big"); p += 2
        ciphers = [int.from_bytes(hs[i:i + 2], "big") for i in range(p, p + cs_len, 2)]
        p += cs_len
        comp_len = hs[p]; p += 1 + comp_len
        exts = []
        sni = None
        if p + 2 <= len(hs):
            ext_len = int.from_bytes(hs[p:p + 2], "big"); p += 2
            end = p + ext_len
            while p + 4 <= end:
                et = int.from_bytes(hs[p:p + 2], "big")
                el = int.from_bytes(hs[p + 2:p + 4], "big")
                ed = hs[p + 4:p + 4 + el]
                exts.append(et)
                if et == 0 and el >= 5:     # server_name
                    ln = int.from_bytes(ed[3:5], "big")
                    sni = ed[5:5 + ln].decode("latin1")
                p += 4 + el
        fp = f"{ver}|{','.join(hex(c)[2:] for c in ciphers)}|{','.join(hex(e)[2:] for e in exts)}"
        return sni, fp
    except Exception:
        return None, None


# ------------------------------------------------------------- AES helpers
# (pycryptodome if present, else builtin pure-python tables)

_SBOX = []
_INV_SBOX = []
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _init_aes_tables():
    if _SBOX:
        return
    exp = [0] * 512
    log_ = [0] * 256
    p = 1
    for i in range(255):
        exp[i] = p
        log_[p] = i
        p ^= (p << 1) ^ (0x1B if p & 0x80 else 0)
        p &= 0xFF
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    for i in range(256):
        inv = exp[255 - log_[i]] if i else 0
        x = inv
        for _ in range(4):
            inv = ((inv << 1) | (inv >> 7)) & 0xFF
            x ^= inv
        _SBOX.append(x ^ 0x63)
    inv = [0] * 256
    for i, v in enumerate(_SBOX):
        inv[v] = i
    _INV_SBOX.extend(inv)


def _gf_mul(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return r


def _key_expand(key):
    _init_aes_tables()
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return w


def _ark(s, w, rnd):
    for c in range(4):
        for r in range(4):
            s[r][c] ^= w[rnd * 4 + c][r]


def _sb(s):
    for r in range(4):
        for c in range(4):
            s[r][c] = _SBOX[s[r][c]]


def _isb(s):
    for r in range(4):
        for c in range(4):
            s[r][c] = _INV_SBOX[s[r][c]]


def _sr(s):
    for r in range(1, 4):
        s[r] = s[r][r:] + s[r][:r]


def _isr(s):
    for r in range(1, 4):
        s[r] = s[r][-r:] + s[r][:-r]


def _mc(s):
    for c in range(4):
        a = [s[r][c] for r in range(4)]
        s[0][c] = _gf_mul(a[0], 2) ^ _gf_mul(a[1], 3) ^ a[2] ^ a[3]
        s[1][c] = a[0] ^ _gf_mul(a[1], 2) ^ _gf_mul(a[2], 3) ^ a[3]
        s[2][c] = a[0] ^ a[1] ^ _gf_mul(a[2], 2) ^ _gf_mul(a[3], 3)
        s[3][c] = _gf_mul(a[0], 3) ^ a[1] ^ a[2] ^ _gf_mul(a[3], 2)


def _imc(s):
    for c in range(4):
        a = [s[r][c] for r in range(4)]
        s[0][c] = _gf_mul(a[0], 14) ^ _gf_mul(a[1], 11) ^ _gf_mul(a[2], 13) ^ _gf_mul(a[3], 9)
        s[1][c] = _gf_mul(a[0], 9) ^ _gf_mul(a[1], 14) ^ _gf_mul(a[2], 11) ^ _gf_mul(a[3], 13)
        s[2][c] = _gf_mul(a[0], 13) ^ _gf_mul(a[1], 9) ^ _gf_mul(a[2], 14) ^ _gf_mul(a[3], 11)
        s[3][c] = _gf_mul(a[0], 11) ^ _gf_mul(a[1], 13) ^ _gf_mul(a[2], 9) ^ _gf_mul(a[3], 14)


def _b2s(b):
    return [[b[r + 4 * c] for c in range(4)] for r in range(4)]


def _s2b(s):
    return bytes(s[r][c] for c in range(4) for r in range(4))


def _enc_block(w, block):
    s = _b2s(block)
    _ark(s, w, 0)
    for rnd in range(1, 10):
        _sb(s); _sr(s); _mc(s); _ark(s, w, rnd)
    _sb(s); _sr(s); _ark(s, w, 10)
    return _s2b(s)


def _dec_block(w, block):
    s = _b2s(block)
    _ark(s, w, 10)
    for rnd in range(9, 0, -1):
        _isr(s); _isb(s); _ark(s, w, rnd); _imc(s)
    _isr(s); _isb(s); _ark(s, w, 0)
    return _s2b(s)


def aes128_cbc(key, iv, data, encrypt):
    w = _key_expand(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        if encrypt:
            blk = bytes(a ^ b for a, b in zip(blk, prev))
            prev = _enc_block(w, blk)
            out += prev
        else:
            dec = _dec_block(w, blk)
            out += bytes(a ^ b for a, b in zip(dec, prev))
            prev = blk
    return bytes(out)


def _key_bytes(pushkey):
    return pushkey[:16].encode("utf-8")


def aes_decrypt_b64(pushkey, b64):
    import base64
    k = _key_bytes(pushkey)
    raw = base64.b64decode(b64)
    if HAVE_AES:
        pt = AES.new(k, AES.MODE_CBC, k).decrypt(raw)
    else:
        pt = aes128_cbc(k, k, raw, encrypt=False)
    return pt[: -pt[-1]].decode("utf-8", "replace")


def aes_encrypt_b64(pushkey, plaintext):
    import base64
    k = _key_bytes(pushkey)
    raw = plaintext.encode()
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    if HAVE_AES:
        ct = AES.new(k, AES.MODE_CBC, k).encrypt(raw)
    else:
        ct = aes128_cbc(k, k, raw, encrypt=True)
    return base64.b64encode(ct).decode()


# ------------------------------------------------------------- state

STATE = {"sid": None, "pushkey": None, "app_pushkey": None,
         "last_status": None, "last_map_meta": None, "map_requested_at": 0}
APP_PUSH_CLIENTS = []          # sockets of app push connections (product 60009)
APP_PUSH_LOCK = threading.Lock()
ROBOT_PUSH = {"conn": None, "lock": threading.Lock(), "seq": {"seq": 0x5A61111111111111}}
SCHEDULE_LOCK = threading.Lock()
SAVED_MAPS_LOCK = threading.Lock()


def atomic_json(path, value):
    temporary = path + ".tmp"
    with open(temporary, "w") as f:
        json.dump(value, f, ensure_ascii=False, separators=(",", ":"))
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
        try:
            consumed[part] = max(0, int(material[field]))
        except (KeyError, TypeError, ValueError):
            pass
    return consumed


def load_state():
    try:
        with open(PUSHKEY_FILE) as f:
            STATE["pushkey"] = f.read().strip()
            log(f"loaded pushkey: {STATE['pushkey'][:8]}...")
    except FileNotFoundError:
        pass
    try:
        with open(STATE_FILE) as f:
            saved = json.load(f)
        STATE.update({k: v for k, v in saved.items() if v is not None})
        STATE.setdefault("material_status", {}).update(
            material_consumption(STATE.get("material") or {}))
        log(f"loaded state: keys {[k for k in saved if saved[k] is not None]}")
    except FileNotFoundError:
        pass


def save_state():
    try:
        atomic_json(STATE_FILE, {k: v for k, v in STATE.items() if k != "pushkey"})
    except Exception as e:
        log(f"state save failed: {e}")


def save_pushkey(k):
    STATE["pushkey"] = k
    with open(PUSHKEY_FILE, "w") as f:
        f.write(k)


PWA_SUBSCRIBERS = []
PWA_SUBSCRIBERS_LOCK = threading.Lock()
PWA_COMMANDS = {
    "start": ("21005", {"mode": "smartClean", "globalCleanTimes": 1}),
    "pause": ("21017", {"cmd": "pause"}),
    "dock": ("21012", {"cmd": "start"}),
    "find": ("21020", {"ctrlCode": 3010}),
}
PWA_POWER_MODES = {"quiet", "auto", "strong", "max"}
PWA_CONSUMABLE_PARTS = {"mainBrush", "sideBrush", "filter"}
PWA_SETTINGS = {
    "volume": "setVolume",
    "led": "setledswitch",
    "carpetBoost": "setAutoBoost",
    "softAlongWall": "setSoftAlongWall",
    "avoidFallingDown": "setAvoidFallingDown",
    "batteryProtection": "setBatteryProtection",
    "carpetAutoRecognize": "carpetAutoRecognize",
    "carpetDepthClean": "setCarpetDepthClean",
    "carpetMop": "setCarpetMop",
    "hallwayDoubleClean": "hallwaySweepTwoCount",
    "kitchenBathroomLast": "kitchenToiletLastSweep",
    "roomMaterial": "roomMaterial",
}
PWA_SETTING_FIELDS = {
    "avoidFallingDown": "avoidFallingDown",
    "batteryProtection": "BPSwitch",
    "carpetAutoRecognize": "carpetAutoRecognize",
    "carpetDepthClean": "carpetDepthClean",
    "carpetMop": "mopCarpet",
    "hallwayDoubleClean": "hallwaySweepTwoCount",
    "kitchenBathroomLast": "kitchenToiletLastSweep",
    "roomMaterial": "roomMaterial",
}
PWA_REMOTE_DIRECTIONS = {
    "forward": (0.3, 0.0),
    "left": (0.0, 1.5),
    "right": (0.0, -1.5),
}
REMOTE_CONTROL = {"session": None, "moving": False, "last_move": 0.0, "packet_id": 0,
                  "udp": None}
REMOTE_CONTROL_LOCK = threading.Lock()
PWA_STATIC = {
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "map.js": ("map.js", "text/javascript; charset=utf-8"),
    "map3d.js": ("map3d.js", "text/javascript; charset=utf-8"),
    "theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "styles.css": ("styles.css", "text/css; charset=utf-8"),
    "manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "icon-180.png": ("icon-180.png", "image/png"),
    "icon-192.png": ("icon-192.png", "image/png"),
    "icon-512.png": ("icon-512.png", "image/png"),
}


def update_cleaning_history(status):
    previous = STATE.get("last_status") or {}
    duration = previous.get("cleanTime")
    if not previous.get("cleanId") or not isinstance(duration, (int, float)) or duration <= 0:
        return
    current_time = status.get("cleanTime")
    finished = status.get("cleanId") != previous.get("cleanId")
    if isinstance(current_time, (int, float)) and current_time < duration:
        finished = True
    if not finished:
        return
    ended_at = (status.get("timeStamp", 0) * 1000
                if isinstance(status.get("timeStamp"), (int, float))
                else int(time.time() * 1000))
    track = STATE.get("track") or {}
    started_at = track.get("startedAt") or int(ended_at - duration * 1000)
    record_id = f"{previous['cleanId']}:{started_at}"
    history = STATE.setdefault("history", [])
    if any(record.get("id") == record_id for record in history):
        return
    try:
        with open(MAP_FILE) as f:
            map_document = json.load(f)
    except (FileNotFoundError, ValueError):
        map_document = None
    history.append({
        "id": record_id,
        "startedAt": started_at,
        "endedAt": ended_at,
        "cleanArea": previous.get("cleanArea", 0),
        "cleanTime": duration,
        "mode": previous.get("lastSubMode") or previous.get("subMode"),
        "track": track.get("points", []),
        "map": map_document,
    })
    del history[:-100]
    STATE["history_updated_at"] = int(time.time() * 1000)


def import_cloud_history(payload):
    data = payload.get("data") if isinstance(payload, dict) else None
    records = data.get("list") if isinstance(data, dict) else None
    if not isinstance(records, list):
        return 0
    history = STATE.setdefault("history", [])
    known_ids = {record.get("id") for record in history if isinstance(record, dict)}
    imported = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        clean_id = record.get("cleanId")
        started = record.get("startTime")
        duration = record.get("cleanTime")
        if (not clean_id
                or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                       or not math.isfinite(value) for value in (started, duration))
                or started < 0 or duration < 0):
            continue
        started_at = int(started * 1000)
        record_id = f"{clean_id}:{started_at}"
        if record_id in known_ids:
            continue
        history.append({
            "id": record_id,
            "startedAt": started_at,
            "endedAt": int((started + duration) * 1000),
            "cleanArea": record.get("cleanArea", 0),
            "cleanTime": duration,
            "mode": record.get("subMode") or record.get("mode"),
            "track": [],
        })
        known_ids.add(record_id)
        imported += 1
    if imported:
        history.sort(key=lambda record: record.get("startedAt", 0))
        del history[:-100]
        STATE["history_updated_at"] = int(time.time() * 1000)
        save_state()
        pwa_publish()
        log(f"   -> imported {imported} cloud history run(s)")
    return imported


def load_cloud_history():
    path = os.path.join(DATA_DIR, "cloud_history.json")
    try:
        with open(path) as f:
            import_cloud_history(json.load(f))
        os.remove(path)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError) as error:
        log(f"cloud history import failed: {error!r}")


def find_history_record(record_id):
    if not isinstance(record_id, str) or len(record_id) > 200:
        return None
    return next((record for record in STATE.get("history", [])
                 if record.get("id") == record_id), None)


def import_cloud_record(payload, clean_id=""):
    data = payload.get("data") if isinstance(payload, dict) else None
    cloud_record = data.get("record") if isinstance(data, dict) else None
    if not isinstance(cloud_record, dict):
        return None
    clean_id = cloud_record.get("cleanId") or clean_id
    if not clean_id:
        return None
    record = next((item for item in STATE.get("history", [])
                   if item.get("id", "").rsplit(":", 1)[0] == clean_id), None)
    if record is None:
        return None
    points = cloud_record.get("posArray")
    track = []
    if isinstance(points, list):
        for point in points[:10000]:
            if (isinstance(point, list) and len(point) >= 2
                    and all(isinstance(value, (int, float)) and not isinstance(value, bool)
                            and math.isfinite(value) for value in point[:2])):
                track.append(point[:2])
    map_document = copy.deepcopy(cloud_record)
    map_document.pop("posArray", None)
    map_document["cleanId"] = clean_id
    if map_document.get("map") and map_document.get("width") and map_document.get("height"):
        record["map"] = map_document
        record["track"] = track
    if isinstance(cloud_record.get("start"), (int, float)):
        record["startedAt"] = int(cloud_record["start"] * 1000)
    if isinstance(cloud_record.get("end"), (int, float)):
        record["endedAt"] = int(cloud_record["end"] * 1000)
    if isinstance(cloud_record.get("sweep"), (int, float)):
        record["cleanArea"] = cloud_record["sweep"]
    if isinstance(cloud_record.get("cleanTime"), (int, float)):
        record["cleanTime"] = cloud_record["cleanTime"]
    save_state()
    pwa_publish()
    log(f"   -> imported recording {clean_id} with {len(track)} trail point(s)")
    return record


def validate_map_document(document):
    if not isinstance(document, dict):
        raise ValueError("Invalid map document")
    width, height = document.get("width"), document.get("height")
    encoded = document.get("map")
    if (not isinstance(width, int) or isinstance(width, bool)
            or not isinstance(height, int) or isinstance(height, bool)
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


def validate_imported_history(record):
    if not isinstance(record, dict):
        raise ValueError("Invalid cleaning history entry")
    record_id = record.get("id")
    started = record.get("startedAt")
    ended = record.get("endedAt")
    if (not isinstance(record_id, str) or len(record_id) > 200
            or not all(isinstance(value, int) and not isinstance(value, bool)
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
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or not 0 <= value <= 100000000):
            raise ValueError(f"Invalid {key}")
    if result["mode"] is not None and (not isinstance(result["mode"], str) or len(result["mode"]) > 60):
        raise ValueError("Invalid cleaning mode")
    track = result["track"]
    if not isinstance(track, list) or len(track) > 10000:
        raise ValueError("Invalid cleaning trail")
    for point in track:
        if (not isinstance(point, list) or len(point) != 2
                or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                       or not math.isfinite(value) or abs(value) > 100000000 for value in point)):
            raise ValueError("Invalid cleaning trail coordinates")
    if record.get("map") is not None:
        result["map"] = validate_map_document(record["map"])
    return result


def export_local_backup():
    maps = []
    for entry in saved_map_entries():
        _, content = read_saved_map(entry["id"])
        maps.append({"name": entry.get("name", "Saved map"),
                     "document": json.loads(content)})
    return {"format": "360-local-backup", "version": 1,
            "exportedAt": int(time.time() * 1000), "maps": maps,
            "history": STATE.get("history", [])}


def import_local_backup(payload):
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
        existing = saved_map_entries()
        before = len(existing)
        save_map_snapshot(document, item.get("name", ""), collection=1)
        imported_maps += len(saved_map_entries()) - before
    known = {record.get("id"): record for record in STATE.get("history", [])}
    imported_history = 0
    for item in history:
        record = validate_imported_history(item)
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
    pwa_publish()
    return {"maps": imported_maps, "history": imported_history}


def update_track(status):
    position = status.get("pos")
    clean_id = status.get("cleanId")
    if (not clean_id or not isinstance(position, list) or len(position) < 2
            or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                   or not math.isfinite(value) for value in position[:2])):
        return
    point = [int(value) if float(value).is_integer() else value for value in position[:2]]
    previous = STATE.get("last_status") or {}
    track = STATE.get("track") or {}
    clean_time = status.get("cleanTime")
    previous_time = previous.get("cleanTime")
    restarted = (isinstance(clean_time, (int, float))
                 and isinstance(previous_time, (int, float))
                 and clean_time < previous_time)
    if track.get("cleanId") != clean_id or restarted:
        started_at = int(time.time() * 1000)
        if isinstance(status.get("timeStamp"), (int, float)):
            started_at = int(status["timeStamp"] * 1000)
        if isinstance(clean_time, (int, float)):
            started_at -= int(clean_time * 1000)
        track = {"cleanId": clean_id, "points": [], "startedAt": started_at}
    points = track.setdefault("points", [])
    if not points or points[-1] != point:
        points.append(point)
        del points[:-10000]
    STATE["track"] = track


def update_remote_position(data):
    if not isinstance(data, dict):
        return
    x, y = data.get("x"), data.get("y")
    if any(not isinstance(value, (int, float)) or isinstance(value, bool)
           or not math.isfinite(value) for value in (x, y)):
        return
    status = dict(STATE.get("last_status") or {})
    status["pos"] = [x, y]
    angle = data.get("angle")
    if (isinstance(angle, (int, float)) and not isinstance(angle, bool)
            and math.isfinite(angle)):
        status["phi"] = angle
    STATE["last_status"] = status
    STATE["remote_position"] = {"pos": [x, y], "phi": status.get("phi")}
    STATE["last_status_at"] = int(time.time() * 1000)


def pwa_snapshot():
    return {
        "online": ROBOT_PUSH.get("conn") is not None,
        "robot": {
            "sn": ROBOT_SN,
            "model": "360 S7",
            "version": STATE.get("version"),
        },
        "status": STATE.get("last_status") or {},
        "track": (STATE.get("track") or {}).get("points", []),
        "consumables": STATE.get("material_status") or {},
        "updatedAt": STATE.get("last_status_at"),
        "mapUpdatedAt": STATE.get("map_updated_at"),
        "savedMapsUpdatedAt": STATE.get("saved_maps_updated_at"),
        "historyUpdatedAt": STATE.get("history_updated_at"),
        "schedulesUpdatedAt": STATE.get("schedules_updated_at"),
        "quietHours": quiet_hours_view(),
        "serverTime": int(time.time() * 1000),
    }


def pwa_publish():
    event = pwa_snapshot()
    with PWA_SUBSCRIBERS_LOCK:
        subscribers = list(PWA_SUBSCRIBERS)
    for subscriber in subscribers:
        try:
            subscriber.put_nowait(event)
        except queue.Full:
            try:
                subscriber.get_nowait()
                subscriber.put_nowait(event)
            except (queue.Empty, queue.Full):
                pass


def remote_udp_packet(control, data, receive=False):
    command = data.get("data", {})
    if data.get("infoType") == 21020 and command.get("ctrlCode") == 3013:
        params = command["ctrlParams"]
        payload = ('{"infoType":21020,"data":{"ctrlCode":3013,"ctrlParams":'
                   '{"speedV":%f,"speedW":%f,"time":%d}},"packId":%d}'
                   % (params["speedV"], params["speedW"], params["time"],
                      data["packId"])).encode()
    else:
        payload = json.dumps(data, separators=(",", ":")).encode()
    try:
        with control["lock"]:
            control["socket"].sendto(payload, control["endpoint"])
            if not receive:
                return True
            response = json.loads(control["socket"].recvfrom(4096)[0].decode())
    except TimeoutError:
        control["missed_replies"] += 1
        if control["missed_replies"] >= 10:
            control["cloud_fallback"] = True
        return None
    except (OSError, ValueError, UnicodeDecodeError) as error:
        log(f"   PWA remote UDP error: {error}")
        return False
    if not isinstance(response, dict):
        return False
    control["missed_replies"] = 0
    control["cloud_fallback"] = False
    if not control.get("reply_logged"):
        log(f"   PWA remote UDP reply: {json.dumps(response, ensure_ascii=False)}")
        control["reply_logged"] = True
    update_remote_position(response)
    pwa_publish()
    return True


def close_remote_udp(control):
    if control:
        with control["lock"]:
            control["socket"].close()


def remote_control_worker(control, session):
    while not control["stop_event"].is_set():
        started = time.monotonic()
        with REMOTE_CONTROL_LOCK:
            current = REMOTE_CONTROL.get("session")
            if (not current or not secrets.compare_digest(current, session)
                    or REMOTE_CONTROL.get("udp") is not control):
                break
            REMOTE_CONTROL["packet_id"] += 1
            packet_id = REMOTE_CONTROL["packet_id"]
            speed_v, speed_w = control["speed_v"], control["speed_w"]
        data = {"infoType": 21020,
                "data": {"ctrlCode": 3013,
                         "ctrlParams": {"speedV": speed_v, "speedW": speed_w,
                                        "time": int(time.time() * 1000)}},
                "packId": packet_id}
        sent = remote_udp_packet(control, data, receive=True)
        if sent is False:
            close_remote_control(session)
            break
        if control["cloud_fallback"]:
            cloud_data = dict(data["data"], packId=packet_id)
            if not send_robot_command("21037", cloud_data, usid="pwa",
                                      taskid=secrets.token_hex(8)):
                close_remote_control(session)
                break
        if time.monotonic() - control["last_arm"] >= 3.0:
            if not send_robot_command("21026", "", usid="pwa",
                                      taskid=secrets.token_hex(8), raw=True):
                close_remote_control(session)
                break
            control["last_arm"] = time.monotonic()
        control["stop_event"].wait(max(0.0, 0.2 - (time.monotonic() - started)))


def configure_remote_endpoint(data):
    if not isinstance(data, dict) or str(data.get("protocol", "")).lower() != "udp":
        return False
    sock = None
    try:
        address = ipaddress.ip_address(data.get("ip", ""))
        port = data.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("invalid UDP port")
        sock = socket.socket(socket.AF_INET if address.version == 4 else socket.AF_INET6,
                             socket.SOCK_DGRAM)
        sock.settimeout(0.2)
    except (ValueError, OSError) as error:
        if sock:
            sock.close()
        log(f"   PWA remote endpoint rejected: {error}")
        return False
    control = {"socket": sock, "lock": threading.Lock(),
               "endpoint": (str(address), port), "missed_replies": 0,
               "cloud_fallback": False, "speed_v": 0.0, "speed_w": 0.0,
               "last_arm": time.monotonic(), "stop_event": threading.Event()}
    with REMOTE_CONTROL_LOCK:
        session = REMOTE_CONTROL.get("session")
        if not session:
            close_remote_udp(control)
            return False
        previous = REMOTE_CONTROL.get("udp")
        if previous and previous["endpoint"] == control["endpoint"]:
            previous["last_arm"] = time.monotonic()
            close_remote_udp(control)
            return True
        REMOTE_CONTROL["udp"] = control
    if previous:
        previous["stop_event"].set()
    close_remote_udp(previous)
    log(f"   PWA remote UDP endpoint {address}:{port}")
    threading.Thread(target=remote_control_worker, args=(control, session),
                     daemon=True).start()
    return True


def close_remote_control(expected_session=None):
    with REMOTE_CONTROL_LOCK:
        session = REMOTE_CONTROL.get("session")
        if expected_session is not None:
            if not session or not secrets.compare_digest(session, expected_session):
                return False
        if not session:
            return True
        control = REMOTE_CONTROL.get("udp")
        REMOTE_CONTROL.update({"session": None, "moving": False, "last_move": 0.0,
                               "udp": None})
        remote_position = STATE.pop("remote_position", None)
        if remote_position:
            status = dict(STATE.get("last_status") or {})
            status.update(remote_position)
            STATE["last_status"] = status
        packet_id = REMOTE_CONTROL["packet_id"]
        REMOTE_CONTROL["packet_id"] += 3
    sent = True
    if control:
        control["stop_event"].set()
        if control["cloud_fallback"]:
            data = {"ctrlCode": 4000, "time": int(time.time() * 1000),
                    "packId": packet_id}
            sent = send_robot_command("21037", data, usid="pwa",
                                      taskid=secrets.token_hex(8))
        try:
            for offset in range(3):
                data = {"infoType": 21020, "data": {"ctrlCode": 4000},
                        "packId": packet_id + offset}
                sent = remote_udp_packet(control, data) and sent
        finally:
            close_remote_udp(control)
    return sent


def remote_control_watchdog():
    while True:
        with REMOTE_CONTROL_LOCK:
            session = REMOTE_CONTROL.get("session")
            stale = (session and REMOTE_CONTROL["moving"]
                     and time.monotonic() - REMOTE_CONTROL["last_move"] > 1.5)
        if stale:
            log("   PWA remote control heartbeat expired; stopping movement")
            close_remote_control(session)
        time.sleep(0.2)


def remember_room_names(map_id, area_setting):
    if not isinstance(map_id, int) or isinstance(map_id, bool) or map_id < 0:
        return
    rooms = area_setting.get("value") if isinstance(area_setting, dict) else None
    if not isinstance(rooms, list):
        return
    names = {str(room["id"]): room["name"] for room in rooms
             if isinstance(room, dict) and isinstance(room.get("id"), int)
             and isinstance(room.get("name"), str)}
    STATE.setdefault("room_names", {})[str(map_id)] = names
    save_state()


def persistent_room_names(map_id):
    if not isinstance(map_id, int) or isinstance(map_id, bool) or map_id < 0:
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


def load_map_document():
    with open(MAP_FILE) as f:
        document = json.load(f)
    pending = STATE.get("room_cleaning") or {}
    clean_id = document.get("cleanId") or document.get("cleanId2")
    if (pending.get("cleanId") == str(clean_id)
            and isinstance(pending.get("areaSetting"), dict)):
        document["smartArea"] = pending["areaSetting"]
    names = persistent_room_names(document.get("mapId"))
    smart_area = document.get("smartArea")
    rooms = smart_area.get("value") if isinstance(smart_area, dict) else None
    if names and isinstance(rooms, list):
        for room in rooms:
            if isinstance(room, dict) and str(room.get("id")) in names:
                room["name"] = names[str(room["id"])]
    return document


def prepare_room_cleaning(room_ids, repeats=1):
    if (not isinstance(room_ids, list) or not room_ids or len(room_ids) > 64
            or any(not isinstance(room_id, int) or isinstance(room_id, bool)
                   for room_id in room_ids)
            or len(set(room_ids)) != len(room_ids)):
        raise ValueError("Choose one or more distinct rooms")
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats not in (1, 2):
        raise ValueError("Choose one or two cleaning passes")
    try:
        document = load_map_document()
    except (FileNotFoundError, ValueError):
        raise ValueError("Map is not available yet")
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
    return send_robot_command("26100", data, usid=usid, taskid=taskid, raw=True)


def start_room_cleaning(clean_id, area_setting, usid, taskid):
    return save_area_setting(clean_id, area_setting, usid, taskid)


def prepare_room_names(room_names):
    if not isinstance(room_names, list) or not room_names or len(room_names) > 64:
        raise ValueError("Choose one or more rooms to rename")
    try:
        document = load_map_document()
        area_setting = copy.deepcopy(document["smartArea"])
        rooms = area_setting["value"]
        map_id = document["mapId"]
        clean_id = document.get("cleanId") or document.get("cleanId2")
        if (not isinstance(rooms, list) or not rooms or not clean_id
                or not isinstance(map_id, int) or isinstance(map_id, bool) or map_id < 0):
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("The current map has no editable rooms")
    available = {room.get("id"): room for room in rooms
                 if isinstance(room, dict) and isinstance(room.get("id"), int)}
    seen = set()
    for item in room_names:
        if not isinstance(item, dict):
            raise ValueError("Invalid room name")
        room_id = item.get("id")
        name = item.get("name")
        if (not isinstance(room_id, int) or isinstance(room_id, bool)
                or room_id not in available or room_id in seen):
            raise ValueError("Selected rooms are not on the current map")
        if (not isinstance(name, str) or not name.strip() or len(name.strip()) > 60
                or len(name.strip().encode("utf-8")) > 180
                or any(ord(character) < 32 or ord(character) == 127 for character in name)):
            raise ValueError("Room names must be between 1 and 60 characters")
        seen.add(room_id)
        available[room_id]["name"] = base64.b64encode(name.strip().encode("utf-8")).decode("ascii")
    return str(clean_id), map_id, area_setting


def polygon_ring(vertices):
    if not isinstance(vertices, list) or not 3 <= len(vertices) <= 512:
        raise ValueError("Room polygons must have between 3 and 512 vertices")
    ring = []
    for point in vertices:
        if (not isinstance(point, list) or len(point) != 2
                or any(not isinstance(value, int) or isinstance(value, bool) or abs(value) > 10000000
                       for value in point)):
            raise ValueError("Room polygon coordinates must be integer millimetres")
        point = list(point)
        if not ring or ring[-1] != point:
            ring.append(point)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    changed = True
    while changed and len(ring) >= 3:
        changed = False
        for index in range(len(ring)):
            previous = ring[index - 1]
            current = ring[index]
            following = ring[(index + 1) % len(ring)]
            if ((current[0] - previous[0]) * (following[1] - current[1])
                    == (current[1] - previous[1]) * (following[0] - current[0])):
                ring.pop(index)
                changed = True
                break
    if len(ring) < 3 or polygon_area(ring) == 0:
        raise ValueError("Room polygon has no area")
    return ring


def polygon_area(ring):
    return sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(ring, ring[1:] + ring[:1]))


def point_on_segment(point, a, b):
    return ((point[0] - a[0]) * (b[1] - a[1]) == (point[1] - a[1]) * (b[0] - a[0])
            and min(a[0], b[0]) <= point[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= point[1] <= max(a[1], b[1]))


def segments_intersect(a, b, c, d):
    ab_c = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    ab_d = (b[0] - a[0]) * (d[1] - a[1]) - (b[1] - a[1]) * (d[0] - a[0])
    cd_a = (d[0] - c[0]) * (a[1] - c[1]) - (d[1] - c[1]) * (a[0] - c[0])
    cd_b = (d[0] - c[0]) * (b[1] - c[1]) - (d[1] - c[1]) * (b[0] - c[0])
    if ((ab_c > 0) != (ab_d > 0) and ab_c and ab_d
            and (cd_a > 0) != (cd_b > 0) and cd_a and cd_b):
        return True
    return ((ab_c == 0 and point_on_segment(c, a, b))
            or (ab_d == 0 and point_on_segment(d, a, b))
            or (cd_a == 0 and point_on_segment(a, c, d))
            or (cd_b == 0 and point_on_segment(b, c, d)))


def validate_simple_polygon(ring):
    count = len(ring)
    for first in range(count):
        a, b = ring[first], ring[(first + 1) % count]
        for second in range(first + 1, count):
            if second == first or second == (first + 1) % count or first == (second + 1) % count:
                continue
            c, d = ring[second], ring[(second + 1) % count]
            if segments_intersect(a, b, c, d):
                raise ValueError("Room polygon intersects itself")
    return ring


def clip_polygon(ring, start, end, side):
    direction = (end[0] - start[0], end[1] - start[1])

    def distance(point):
        return (direction[0] * (point[1] - start[1])
                - direction[1] * (point[0] - start[0])) * side

    output = []
    previous = ring[-1]
    previous_distance = distance(previous)
    for current in ring:
        current_distance = distance(current)
        previous_inside = previous_distance >= 0
        current_inside = current_distance >= 0
        if previous_inside != current_inside:
            fraction = Fraction(previous_distance, previous_distance - current_distance)
            output.append([
                round(Fraction(previous[0]) + fraction * (current[0] - previous[0])),
                round(Fraction(previous[1]) + fraction * (current[1] - previous[1])),
            ])
        if current_inside:
            output.append(list(current))
        previous, previous_distance = current, current_distance
    return output


def polygon_fragments(vertices):
    fragments = []
    pending = [vertices]
    while pending:
        ring = pending.pop()
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring.pop()
        simplified = []
        for point in ring:
            if not simplified or simplified[-1] != point:
                simplified.append(point)
        positions = {}
        repeated = None
        for index, point in enumerate(simplified):
            key = tuple(point)
            if key in positions:
                repeated = (positions[key], index)
                break
            positions[key] = index
        if repeated:
            first, second = repeated
            pending.extend((simplified[first:second], simplified[second:] + simplified[:first]))
            continue
        try:
            ring = validate_simple_polygon(polygon_ring(simplified))
        except ValueError:
            continue
        fragments.append(ring)
    return fragments


def split_room_polygon(vertices, line):
    ring = validate_simple_polygon(polygon_ring(vertices))
    if (not isinstance(line, list) or len(line) != 4
            or any(not isinstance(value, int) or isinstance(value, bool) or abs(value) > 10000000
                   for value in line)):
        raise ValueError("Draw a cut line using integer millimetre coordinates")
    start, end = line[:2], line[2:]
    if start == end:
        raise ValueError("The cut line must have two different endpoints")
    fragments = polygon_fragments(clip_polygon(ring, start, end, 1))
    fragments += polygon_fragments(clip_polygon(ring, start, end, -1))
    if len(fragments) != 2:
        raise ValueError("The cut must divide the room into exactly two connected areas")
    if sum(abs(polygon_area(fragment)) for fragment in fragments) != abs(polygon_area(ring)):
        raise ValueError("The cut geometry is too small or imprecise; draw a different line")
    return fragments


def merge_room_polygons(first, second):
    rings = [validate_simple_polygon(polygon_ring(vertices)) for vertices in (first, second)]
    rings = [ring if polygon_area(ring) > 0 else list(reversed(ring)) for ring in rings]
    split_edges = []
    for source, other in ((rings[0], rings[1]), (rings[1], rings[0])):
        for index, a in enumerate(source):
            b = source[(index + 1) % len(source)]
            direction = (b[0] - a[0], b[1] - a[1])
            points = {tuple(a), tuple(b)}
            for other_index, c in enumerate(other):
                d = other[(other_index + 1) % len(other)]
                if direction[0] * (d[1] - c[1]) != direction[1] * (d[0] - c[0]):
                    continue
                if direction[0] * (c[1] - a[1]) != direction[1] * (c[0] - a[0]):
                    continue
                for point in (c, d):
                    if point_on_segment(point, a, b):
                        points.add(tuple(point))
            ordered = sorted(points, key=lambda point: Fraction(
                (point[0] - a[0]) * direction[0] + (point[1] - a[1]) * direction[1],
                direction[0] ** 2 + direction[1] ** 2))
            split_edges.extend(zip(ordered, ordered[1:]))
    counts = {}
    for edge in split_edges:
        counts[edge] = counts.get(edge, 0) + 1
    if any(count > 1 for count in counts.values()):
        raise ValueError("Rooms overlap and cannot be merged")
    exterior = []
    shared = 0
    for edge in split_edges:
        if (edge[1], edge[0]) in counts:
            if edge < (edge[1], edge[0]):
                shared += 1
            continue
        exterior.append(edge)
    if not shared:
        raise ValueError("Rooms must share a boundary to be merged")
    outgoing = {}
    for edge in exterior:
        outgoing.setdefault(edge[0], []).append(edge)
    if any(len(edges) != 1 for edges in outgoing.values()):
        raise ValueError("The merged room would have holes, fragments, or an ambiguous boundary")
    start = min(exterior)
    current = start
    used = set()
    ring = [list(start[0])]
    while current not in used:
        used.add(current)
        ring.append(list(current[1]))
        candidates = outgoing.get(current[1], [])
        if len(candidates) != 1:
            raise ValueError("The merged room has an incomplete boundary")
        current = candidates[0]
    if current != start or len(used) != len(exterior):
        raise ValueError("Rooms must form one connected area without holes")
    return validate_simple_polygon(polygon_ring(ring))


def prepare_room_geometry(request):
    if not isinstance(request, dict) or request.get("action") not in ("split", "merge"):
        raise ValueError("Choose split or merge")
    action = request["action"]
    room_ids = request.get("roomIds")
    expected = 1 if action == "split" else 2
    if (not isinstance(room_ids, list) or len(room_ids) != expected
            or any(not isinstance(room_id, int) or isinstance(room_id, bool) for room_id in room_ids)
            or len(set(room_ids)) != len(room_ids)):
        raise ValueError("Select the required room or rooms")
    try:
        document = load_map_document()
        area_setting = copy.deepcopy(document["smartArea"])
        rooms = area_setting["value"]
        map_id = document["mapId"]
        clean_id = document.get("cleanId") or document.get("cleanId2")
        if not isinstance(rooms, list) or not clean_id or not isinstance(map_id, int) or map_id < 0:
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("The current map has no editable rooms")
    by_id = {room.get("id"): room for room in rooms if isinstance(room, dict)}
    if any(room_id not in by_id for room_id in room_ids):
        raise ValueError("Selected rooms are not on the current map")
    if action == "split":
        source = by_id[room_ids[0]]
        pieces = split_room_polygon(source.get("vertexs") or source.get("vertices"), request.get("line"))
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
        merged = merge_room_polygons(first.get("vertexs") or first.get("vertices"),
                                     second.get("vertexs") or second.get("vertices"))
        replacement = copy.deepcopy(first)
        replacement["vertexs"] = merged
        replacement.pop("vertices", None)
        area_setting["value"] = [replacement if room is first else room
                                 for room in rooms if room is not second]
    area_setting["activeIds"] = []
    return str(clean_id), map_id, area_setting


def prepare_zone_cleaning(zones, repeats):
    if (not isinstance(zones, list) or not zones or len(zones) > 8
            or not isinstance(repeats, int) or isinstance(repeats, bool)
            or repeats not in (1, 2)):
        raise ValueError("Choose up to eight zones and one or two cleaning passes")
    normalized = []
    for zone in zones:
        if (not isinstance(zone, list) or len(zone) != 4
                or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                       or not math.isfinite(value) or abs(value) > 100000 for value in zone)):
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
        with open(MAP_FILE) as f:
            document = json.load(f)
        map_id = document["mapId"]
        if not isinstance(map_id, int) or isinstance(map_id, bool) or map_id < 0:
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("Map is not available yet")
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
    return send_robot_command("30000", payload, usid=usid, taskid=taskid)


def prepare_restrictions(restrictions):
    if not isinstance(restrictions, list) or len(restrictions) > 30:
        raise ValueError("Choose up to 30 no-go zones and virtual walls")
    try:
        with open(MAP_FILE) as f:
            document = json.load(f)
        map_id = document["mapId"]
        if not isinstance(map_id, int) or isinstance(map_id, bool) or map_id < 0:
            raise ValueError
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        raise ValueError("Map is not available yet")
    areas = []
    for index, restriction in enumerate(restrictions):
        if not isinstance(restriction, dict):
            raise ValueError("Invalid map restriction")
        kind = restriction.get("type")
        coordinates = restriction.get("zone" if kind == "forbid" else "points")
        if (kind not in ("forbid", "line") or not isinstance(coordinates, list)
                or len(coordinates) != 4
                or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                       or not math.isfinite(value) or abs(value) > 100000 for value in coordinates)):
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
    return send_robot_command("30000", payload, usid=usid, taskid=taskid)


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
            or any(not isinstance(day, int) or isinstance(day, bool) or day < 0 or day > 6
                   for day in days)
            or len(set(days)) != len(days)):
        raise ValueError("Choose one or more distinct weekdays")
    target = request.get("target")
    if not isinstance(target, dict):
        raise ValueError("Choose a cleaning target")
    target_type = target.get("type")
    repeats = target.get("repeats", 1)
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats not in (1, 2):
        raise ValueError("Choose one or two cleaning passes")
    normalized_target = {"type": target_type, "repeats": repeats}
    if target_type == "rooms":
        room_ids = target.get("roomIds")
        prepare_room_cleaning(room_ids, repeats)
        normalized_target["roomIds"] = room_ids
    elif target_type == "zone":
        _, zones, _ = prepare_zone_cleaning(target.get("zones"), repeats)
        normalized_target["zones"] = zones
    elif target_type != "all":
        raise ValueError("Unknown cleaning target")
    enabled = request.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("Invalid enabled state")
    return {"name": name, "time": at, "days": sorted(days),
            "target": normalized_target, "enabled": enabled}


def run_scheduled_target(target, schedule_id):
    taskid = secrets.token_hex(8)
    usid = f"schedule:{schedule_id}"
    if target["type"] == "all":
        return send_robot_command("21005", {"mode": "smartClean", "globalCleanTimes": target["repeats"]},
                                  usid=usid, taskid=taskid)
    if target["type"] == "rooms":
        clean_id, area_setting = prepare_room_cleaning(target["roomIds"], target["repeats"])
        return start_room_cleaning(clean_id, area_setting, usid, taskid)
    return start_zone_cleaning(target["zones"], target["repeats"], usid, taskid)


def schedule_worker():
    try:
        timezone = ZoneInfo(SCHEDULE_TIMEZONE)
    except Exception as error:
        log(f"schedule timezone {SCHEDULE_TIMEZONE!r} unavailable: {error}; using UTC")
        timezone = datetime.timezone.utc
    time.sleep(10)
    while True:
        now = datetime.datetime.now(timezone)
        run_key = now.strftime("%Y-%m-%dT%H:%M")
        due = []
        with SCHEDULE_LOCK:
            for schedule in STATE.get("schedules", []):
                if (schedule.get("enabled") and now.weekday() in schedule.get("days", [])
                        and schedule.get("time") == now.strftime("%H:%M")
                        and schedule.get("lastRunKey") != run_key):
                    schedule["lastRunKey"] = run_key
                    due.append(copy.deepcopy(schedule))
            if due:
                save_state()
        for schedule in due:
            if not ROBOT_PUSH.get("conn"):
                result = "Robot was offline"
            else:
                try:
                    sent = run_scheduled_target(schedule["target"], schedule["id"])
                    result = "Command sent" if sent else "Command could not be sent"
                except (ValueError, AttributeError, KeyError, TypeError) as error:
                    result = f"Failed: {error}"
            with SCHEDULE_LOCK:
                current = next((item for item in STATE.get("schedules", [])
                                if item.get("id") == schedule["id"]), None)
                if current:
                    current["lastRunAt"] = int(time.time() * 1000)
                    current["lastRunStatus"] = result
                    save_state()
            log(f"   schedule {schedule['id']} ({schedule.get('name') or schedule['time']}): {result}")
            pwa_publish()
        time.sleep(15)


def quiet_hours_view():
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


def prepare_quiet_hours(request):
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
        timezone = ZoneInfo(SCHEDULE_TIMEZONE)
        offset = datetime.datetime.now(timezone).utcoffset().total_seconds() / 3600
    except Exception:
        offset = 0.0
    return {"timeZone": offset, "appendMode": True, "value": timers + [quiet]}


def pwa_authenticated(headers):
    if len(PWA_TOKEN) < 16:
        return False
    scheme, separator, token = headers.get("authorization", "").partition(" ")
    if separator and scheme.lower() == "bearer" and secrets.compare_digest(token, PWA_TOKEN):
        return True
    for part in headers.get("cookie", "").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == "pwa_session":
            return secrets.compare_digest(value, PWA_TOKEN)
    return False


def pwa_handle_http(conn, method, path, headers, body, peer):
    if path != "/pwa" and not path.startswith("/pwa/"):
        return False
    clean_path = path.split("?", 1)[0]
    log(f"PWA {method} {clean_path} from={peer}")

    def respond(status, content_type, payload, extra_headers=""):
        if isinstance(payload, str):
            payload = payload.encode()
        out = (f"HTTP/1.1 {status} OK\r\nContent-Type: {content_type}\r\n"
               f"Content-Length: {len(payload)}\r\nCache-Control: no-store\r\n"
               f"X-Content-Type-Options: nosniff\r\nConnection: close\r\n"
               f"{extra_headers}\r\n").encode() + payload
        if method == "HEAD":
            out = out.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
        conn.sendall(out)
        return True

    def json_response(status, value, extra_headers=""):
        return respond(status, "application/json; charset=utf-8",
                       json.dumps(value, ensure_ascii=False).encode(), extra_headers)

    if clean_path == "/pwa":
        return respond(308, "text/plain; charset=utf-8", b"", "Location: /pwa/\r\n")
    if clean_path == "/pwa/api/events":
        if method != "GET":
            return json_response(405, {"error": "Method not allowed"})
        if len(PWA_TOKEN) < 16:
            return json_response(503, {"error": "PWA access token is not configured"})
        if not pwa_authenticated(headers):
            return json_response(401, {"error": "Authentication required"})
        subscriber = queue.Queue(maxsize=16)
        with PWA_SUBSCRIBERS_LOCK:
            PWA_SUBSCRIBERS.append(subscriber)
        try:
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                         b"Cache-Control: no-store\r\nX-Accel-Buffering: no\r\n"
                         b"Connection: close\r\n\r\nretry: 3000\r\n\r\n")
            initial = f"event: status\ndata: {json.dumps(pwa_snapshot())}\n\n".encode()
            conn.sendall(initial)
            while True:
                try:
                    event = subscriber.get(timeout=15)
                    payload = f"event: status\ndata: {json.dumps(event)}\n\n".encode()
                except queue.Empty:
                    payload = b": keepalive\n\n"
                conn.sendall(payload)
        except (BrokenPipeError, ConnectionError, OSError, ssl.SSLError):
            pass
        finally:
            with PWA_SUBSCRIBERS_LOCK:
                if subscriber in PWA_SUBSCRIBERS:
                    PWA_SUBSCRIBERS.remove(subscriber)
        return True
    if clean_path.startswith("/pwa/api/"):
        if clean_path == "/pwa/api/session":
            if method == "GET":
                if len(PWA_TOKEN) < 16:
                    return json_response(503, {"error": "PWA access token is not configured"})
                return json_response(200, {"authenticated": pwa_authenticated(headers)})
            if method == "POST":
                try:
                    supplied = json.loads(body or b"{}").get("token", "")
                except (ValueError, AttributeError):
                    supplied = ""
                if len(PWA_TOKEN) < 16:
                    return json_response(503, {"error": "PWA access token is not configured"})
                if not isinstance(supplied, str) or not secrets.compare_digest(supplied, PWA_TOKEN):
                    return json_response(401, {"error": "Invalid access token"})
                cookie = (f"pwa_session={PWA_TOKEN}; Path=/pwa; HttpOnly; Secure; "
                          "SameSite=Strict; Max-Age=2592000\r\n")
                return json_response(200, {"authenticated": True}, f"Set-Cookie: {cookie}")
            if method == "DELETE":
                cookie = ("pwa_session=; Path=/pwa; HttpOnly; Secure; SameSite=Strict; "
                          "Max-Age=0\r\n")
                return json_response(200, {"authenticated": False}, f"Set-Cookie: {cookie}")
            return json_response(405, {"error": "Method not allowed"})
        if not pwa_authenticated(headers):
            return json_response(401, {"error": "Authentication required"})
        if clean_path == "/pwa/api/map" and method in ("GET", "HEAD"):
            if (time.time() - STATE.get("map_requested_at", 0) >= 30
                    and ROBOT_PUSH.get("conn")):
                STATE["map_requested_at"] = time.time()
                send_robot_command("20002", {}, usid="pwa")
            try:
                return json_response(200, load_map_document())
            except (FileNotFoundError, ValueError):
                return json_response(404, {"error": "Map is not available yet"})
        if clean_path == "/pwa/api/status" and method in ("GET", "HEAD"):
            if not STATE.get("material_status") and ROBOT_PUSH.get("conn"):
                send_robot_command("21015", {}, usid="pwa")
            if (ROBOT_PUSH.get("conn")
                    and time.time() - STATE.get("cleaning_strategy_at", 0) > 60):
                STATE["cleaning_strategy_at"] = time.time()
                send_robot_command("21002", {}, usid="pwa")
            return json_response(200, pwa_snapshot())
        if clean_path == "/pwa/api/history" and method in ("GET", "HEAD"):
            history = [{key: value for key, value in record.items()
                        if key not in ("track", "map")}
                       for record in reversed(STATE.get("history", [])[-50:])]
            return json_response(200, {"history": history})
        if clean_path == "/pwa/api/history/detail" and method in ("GET", "HEAD"):
            record_id = parse_qs(path.partition("?")[2]).get("id", [""])[0]
            record = find_history_record(record_id)
            if record is None:
                return json_response(404, {"error": "Cleaning run not found"})
            if not record.get("map"):
                return json_response(409, {
                    "error": "This older run has no locally captured map or trail. Only metadata is available."})
            return json_response(200, record)
        if clean_path == "/pwa/api/schedules" and method in ("GET", "HEAD"):
            return json_response(200, {"schedules": STATE.get("schedules", []),
                                       "timezone": SCHEDULE_TIMEZONE})
        if clean_path == "/pwa/api/schedules" and method == "POST":
            try:
                schedule = validate_schedule(json.loads(body or b"{}"))
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid schedule"})
            if len(STATE.get("schedules", [])) >= 50:
                return json_response(409, {"error": "A maximum of 50 schedules is supported"})
            schedule["id"] = secrets.token_hex(8)
            with SCHEDULE_LOCK:
                STATE.setdefault("schedules", []).append(schedule)
                STATE["schedules_updated_at"] = int(time.time() * 1000)
                save_state()
            pwa_publish()
            return json_response(201, schedule)
        if clean_path == "/pwa/api/schedule" and method in ("PUT", "DELETE"):
            schedule_id = parse_qs(path.partition("?")[2]).get("id", [""])[0]
            with SCHEDULE_LOCK:
                schedules = STATE.get("schedules", [])
                index = next((position for position, item in enumerate(schedules)
                              if item.get("id") == schedule_id), None)
                if index is None:
                    return json_response(404, {"error": "Schedule not found"})
                existing = schedules[index]
                if method == "DELETE":
                    schedules.pop(index)
                    result = {"deleted": True}
                else:
                    try:
                        request = json.loads(body or b"{}")
                        schedule = validate_schedule({**existing, **request})
                    except (ValueError, AttributeError) as error:
                        return json_response(400, {"error": str(error) or "Invalid schedule"})
                    schedule.update({"id": schedule_id,
                                     "lastRunKey": existing.get("lastRunKey"),
                                     "lastRunAt": existing.get("lastRunAt"),
                                     "lastRunStatus": existing.get("lastRunStatus")})
                    schedules[index] = schedule
                    result = schedule
                STATE["schedules_updated_at"] = int(time.time() * 1000)
                save_state()
            pwa_publish()
            return json_response(200, result)
        if clean_path == "/pwa/api/backup" and method in ("GET", "HEAD"):
            try:
                backup = export_local_backup()
            except (ValueError, FileNotFoundError) as error:
                return json_response(409, {"error": str(error)})
            return json_response(200, backup, 'Content-Disposition: attachment; filename="360-local-backup.json"\r\n')
        if clean_path == "/pwa/api/backup" and method == "POST":
            if len(body) > 33554432:
                return json_response(413, {"error": "Backup files must be smaller than 32 MB"})
            try:
                result = import_local_backup(json.loads(body))
            except (ValueError, AttributeError, TypeError) as error:
                return json_response(400, {"error": str(error) or "Invalid backup"})
            return json_response(200, result)
        if clean_path == "/pwa/api/maps" and method in ("GET", "HEAD"):
            maps = [{key: value for key, value in entry.items() if key != "identity"}
                    for entry in reversed(saved_map_entries())]
            return json_response(200, {"maps": maps})
        if clean_path == "/pwa/api/maps" and method == "POST":
            try:
                request = json.loads(body or b"{}")
                entry = save_map_snapshot(load_map_document(), request.get("name", ""), collection=1)
            except (ValueError, AttributeError, FileNotFoundError) as error:
                return json_response(400, {"error": str(error) or "Map could not be saved"})
            return json_response(201, {"map": {key: value for key, value in entry.items()
                                                   if key != "identity"}})
        if clean_path == "/pwa/api/map" and method in ("PUT", "DELETE"):
            map_id = parse_qs(path.partition("?")[2]).get("id", [""])[0]
            entry = saved_map_entry(map_id)
            if entry is None:
                return json_response(404, {"error": "Saved map not found"})
            if method == "DELETE":
                with SAVED_MAPS_LOCK:
                    entries = [item for item in saved_map_entries() if item.get("id") != map_id]
                    atomic_json(SAVED_MAPS_FILE, entries)
                    try:
                        os.remove(saved_map_path(map_id))
                    except FileNotFoundError:
                        pass
                result = {"deleted": True}
            else:
                try:
                    name = json.loads(body or b"{}").get("name", "").strip()
                    if not name or len(name) > 60:
                        raise ValueError("Map names must be between 1 and 60 characters")
                except (ValueError, AttributeError) as error:
                    return json_response(400, {"error": str(error) or "Invalid map name"})
                with SAVED_MAPS_LOCK:
                    entries = saved_map_entries()
                    current = next(item for item in entries if item.get("id") == map_id)
                    current["name"] = name
                    atomic_json(SAVED_MAPS_FILE, entries)
                result = {"renamed": True, "name": name}
            STATE["saved_maps_updated_at"] = int(time.time() * 1000)
            save_state()
            pwa_publish()
            return json_response(200, result)
        if clean_path == "/pwa/api/map/export" and method in ("GET", "HEAD"):
            map_id = parse_qs(path.partition("?")[2]).get("id", [""])[0]
            try:
                entry, content = read_saved_map(map_id)
            except (ValueError, FileNotFoundError) as error:
                return json_response(404, {"error": str(error)})
            disposition = f'Content-Disposition: attachment; filename="360-map-{map_id}.json"\r\n'
            return respond(200, "application/json", content, disposition)
        if clean_path == "/pwa/api/map/restore" and method == "POST":
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            try:
                request = json.loads(body or b"{}")
                entry, content = read_saved_map(request.get("id"))
                archive_current_map()
                data = {"cmd": "changeMap", "cleanId": entry["cleanId"],
                        "downUrl": saved_map_download(entry), "md5": entry["md5"]}
            except (ValueError, AttributeError, FileNotFoundError, KeyError) as error:
                return json_response(400, {"error": str(error) or "Invalid saved map"})
            taskid = secrets.token_hex(8)
            if not send_robot_command("21025", data, usid="pwa", taskid=taskid):
                return json_response(503, {"error": "Command could not be sent"})
            log(f"   PWA map restore requested: id={entry['id']} cleanId={entry['cleanId']}")
            return json_response(202, {"accepted": True, "taskid": taskid, "id": entry["id"]})
        if clean_path == "/pwa/api/rooms/geometry" and method == "POST":
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            try:
                request = json.loads(body or b"{}")
                clean_id, map_id, area_setting = prepare_room_geometry(request)
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid room geometry"})
            taskid = secrets.token_hex(8)
            if not save_area_setting(clean_id, area_setting, "pwa", taskid, cmd="", map_id=map_id):
                return json_response(503, {"error": "Command could not be sent"})
            remember_room_names(map_id, area_setting)
            log(f"   PWA room {request['action']}: cleanId={clean_id} mapId={map_id}")
            return json_response(200, {"sent": True, "action": request["action"], "taskid": taskid})
        if clean_path == "/pwa/api/rooms" and method == "POST":
            try:
                request = json.loads(body or b"{}")
                clean_id, map_id, area_setting = prepare_room_names(request.get("rooms"))
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid room names"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            taskid = secrets.token_hex(8)
            if not save_area_setting(clean_id, area_setting, "pwa", taskid, cmd="", map_id=map_id):
                return json_response(503, {"error": "Command could not be sent"})
            remember_room_names(map_id, area_setting)
            log(f"   PWA room names saved: cleanId={clean_id} mapId={map_id}")
            return json_response(200, {"sent": True, "count": len(request["rooms"])})
        if clean_path == "/pwa/api/restrictions" and method == "POST":
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            try:
                request = json.loads(body or b"{}")
                restrictions = request["restrictions"]
                prepare_restrictions(restrictions)
            except (ValueError, AttributeError, KeyError, TypeError) as error:
                return json_response(400, {"error": str(error) or "Invalid map restrictions"})
            taskid = secrets.token_hex(8)
            if not save_restrictions(restrictions, "pwa", taskid):
                return json_response(409, {"error": "Robot is offline"})
            return json_response(200, {"sent": True, "count": len(restrictions)})
        if clean_path == "/pwa/api/command" and method == "POST":
            try:
                action = json.loads(body or b"{}").get("action")
                info_type, data = PWA_COMMANDS[action]
            except (ValueError, AttributeError, KeyError):
                return json_response(400, {"error": "Unknown command"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            taskid = secrets.token_hex(8)
            if not send_robot_command(info_type, data, usid="pwa", taskid=taskid):
                return json_response(503, {"error": "Command could not be sent"})
            return json_response(202, {"accepted": True, "taskid": taskid})
        if clean_path == "/pwa/api/power" and method == "POST":
            try:
                mode = json.loads(body or b"{}").get("mode")
            except (ValueError, AttributeError):
                mode = None
            if mode not in PWA_POWER_MODES:
                return json_response(400, {"error": "Unknown suction mode"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            taskid = secrets.token_hex(8)
            if not send_robot_command("21022", {"cmd": mode}, usid="pwa", taskid=taskid):
                return json_response(503, {"error": "Command could not be sent"})
            return json_response(202, {"accepted": True, "taskid": taskid, "mode": mode})
        if clean_path == "/pwa/api/quiet-hours" and method in ("GET", "HEAD"):
            return json_response(200, quiet_hours_view())
        if clean_path == "/pwa/api/quiet-hours" and method == "POST":
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            try:
                data = prepare_quiet_hours(json.loads(body or b"{}"))
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid quiet hours"})
            taskid = secrets.token_hex(8)
            if not send_robot_command("21001", data, usid="pwa", taskid=taskid):
                return json_response(503, {"error": "Command could not be sent"})
            STATE["cleaning_strategy"] = data
            STATE["cleaning_strategy_at"] = int(time.time() * 1000)
            save_state()
            pwa_publish()
            return json_response(202, {"accepted": True, "taskid": taskid,
                                       "quietHours": quiet_hours_view()})
        if clean_path == "/pwa/api/settings" and method == "POST":
            try:
                request = json.loads(body or b"{}")
                setting = request.get("setting")
                value = request.get("value")
                command = PWA_SETTINGS[setting]
                if not isinstance(value, int) or isinstance(value, bool):
                    raise ValueError("Setting value must be an integer")
                if setting == "volume" and not 0 <= value <= 10:
                    raise ValueError("Volume must be between 0 and 10")
                if setting != "volume" and value not in (0, 1):
                    raise ValueError("Switch value must be 0 or 1")
                if (setting in PWA_SETTING_FIELDS
                        and PWA_SETTING_FIELDS[setting] not in (STATE.get("last_status") or {})):
                    raise ValueError("This preference is not reported by the robot")
            except (ValueError, AttributeError, KeyError) as error:
                return json_response(400, {"error": str(error) or "Unknown setting"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            taskid = secrets.token_hex(8)
            data = {"cmd": command, "value": value}
            if not send_robot_command("21024", data, usid="pwa", taskid=taskid):
                return json_response(503, {"error": "Command could not be sent"})
            return json_response(202, {"accepted": True, "taskid": taskid,
                                       "setting": setting, "value": value})
        if clean_path == "/pwa/api/consumables/reset" and method == "POST":
            try:
                part = json.loads(body or b"{}").get("part")
            except (ValueError, AttributeError):
                part = None
            if not isinstance(part, str) or part not in PWA_CONSUMABLE_PARTS:
                return json_response(400, {"error": "Unknown consumable part"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            taskid = secrets.token_hex(8)
            if not send_robot_command("21016", {part: 0}, usid="pwa", taskid=taskid):
                return json_response(503, {"error": "Command could not be sent"})
            return json_response(202, {"accepted": True, "part": part, "taskid": taskid})
        if clean_path == "/pwa/api/remote" and method == "POST":
            try:
                request = json.loads(body or b"{}")
                action = request.get("action")
                if action not in ("start", "move", "release", "stop"):
                    raise ValueError("Unknown remote-control action")
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid remote-control request"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            if action == "start":
                close_remote_control()
                STATE.pop("remote_position", None)
                session = secrets.token_hex(16)
                with REMOTE_CONTROL_LOCK:
                    REMOTE_CONTROL.update({"session": session, "moving": False, "last_move": 0.0,
                                           "udp": None})
                if not send_robot_command("21026", "", usid="pwa", taskid=secrets.token_hex(8), raw=True):
                    close_remote_control(session)
                    return json_response(503, {"error": "Remote control could not be started"})
                status = STATE.get("last_status") or {}
                if status.get("mode") in ("charge", "charging") or status.get("state") == 2:
                    if not send_robot_command("21012", {"cmd": "stop"}, usid="pwa",
                                              taskid=secrets.token_hex(8)):
                        close_remote_control(session)
                        return json_response(503, {"error": "Charging could not be stopped"})
                return json_response(202, {"accepted": True, "active": True, "session": session})
            session = request.get("session")
            if not isinstance(session, str):
                return json_response(400, {"error": "Remote-control session is required"})
            with REMOTE_CONTROL_LOCK:
                current = REMOTE_CONTROL.get("session")
                if not current or not secrets.compare_digest(current, session):
                    return json_response(409, {"error": "Remote-control session has expired"})
                control = REMOTE_CONTROL.get("udp")
                if action == "move":
                    direction = request.get("direction")
                    if direction not in PWA_REMOTE_DIRECTIONS:
                        return json_response(400, {"error": "Unknown remote-control direction"})
                    speed_v, speed_w = PWA_REMOTE_DIRECTIONS[direction]
                    REMOTE_CONTROL["moving"] = True
                    REMOTE_CONTROL["last_move"] = time.monotonic()
                else:
                    speed_v, speed_w = 0.0, 0.0
                    REMOTE_CONTROL["moving"] = False
                if control:
                    control["speed_v"], control["speed_w"] = speed_v, speed_w
            if action == "stop":
                if not close_remote_control(session):
                    return json_response(503, {"error": "Remote control could not be stopped"})
                return json_response(200, {"active": False})
            if not control:
                return json_response(503, {"error": "Local remote-control channel is connecting; try again"})
            return json_response(202, {"accepted": True, "active": True,
                                       "transport": "cloud" if control["cloud_fallback"] else "udp"})
        if clean_path == "/pwa/api/clean-rooms" and method == "POST":
            try:
                request = json.loads(body or b"{}")
                room_ids = request.get("roomIds")
                repeats = request.get("repeats", 1)
                clean_id, area_setting = prepare_room_cleaning(room_ids, repeats)
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid room selection"})
            if not ROBOT_PUSH.get("conn"):
                return json_response(409, {"error": "Robot is offline"})
            taskid = secrets.token_hex(8)
            if not start_room_cleaning(clean_id, area_setting, "pwa", taskid):
                return json_response(503, {"error": "Command could not be sent"})
            log(f"   PWA room cleaning requested: cleanId={clean_id} rooms={room_ids}")
            return json_response(202, {"accepted": True, "taskid": taskid, "roomIds": room_ids})
        if clean_path == "/pwa/api/clean-zones" and method == "POST":
            try:
                request = json.loads(body or b"{}")
                zones = request.get("zones")
                repeats = request.get("repeats", 1)
                if not ROBOT_PUSH.get("conn"):
                    return json_response(409, {"error": "Robot is offline"})
                taskid = secrets.token_hex(8)
                if not start_zone_cleaning(zones, repeats, "pwa", taskid):
                    return json_response(503, {"error": "Command could not be sent"})
            except (ValueError, AttributeError) as error:
                return json_response(400, {"error": str(error) or "Invalid zone selection"})
            log(f"   PWA zone cleaning requested: zones={zones} repeats={repeats}")
            return json_response(202, {"accepted": True, "taskid": taskid,
                                       "zones": zones, "repeats": repeats})
        return json_response(404, {"error": "Not found"})
    if method not in ("GET", "HEAD"):
        return json_response(405, {"error": "Method not allowed"})
    static = PWA_STATIC.get(clean_path[len("/pwa/"):])
    if static:
        filename, content_type = static
        try:
            with open(os.path.join(PWA_DIR, filename), "rb") as f:
                return respond(200, content_type, f.read())
        except FileNotFoundError:
            pass
    return json_response(404, {"error": "Not found"})


# ------------------------------------------------------------- HTTP layer

FAKED_PREFIXES = (
    "/clean/", "/common/", "/app/", "/list/get",
    "/upgrade/getNewVersion", "/ca/",
)

# template from the real GetList (captured live 2026-12-13); fields updated from STATE
SUPPORT_BLOB = "{\"carpetMode\":1,\"cleanTimesInTimer\":1,\"deleteMap\":1,\"led\":1,\"logReport\":1,\"maxBanArea30\":1,\"maxMode\":1,\"mop\":1,\"mopBanArea\":1,\"multiQuietHours\":1,\"reboot\":1,\"remoteControl\":1,\"remoteControlWithMap\":1,\"restoreMap\":1,\"roomSweep\":1,\"rotateMap\":1,\"rssi\":1,\"saveMap\":1,\"setRoomAttrib\":1,\"smartArea\":1,\"softAlongWall\":1,\"sweepAreaInTimer\":1,\"timedSweepMode\":1,\"virtualWall\":1,\"voicePacket\":1,\"volume\":1}"


def jbody(errno=0, data=None, errmsg="Succeeded"):
    return json.dumps({"errno": errno, "errmsg": errmsg, "data": data or {}},
                      ensure_ascii=False).encode()


def map_identity(document):
    if not isinstance(document, dict):
        return None
    clean_id = document.get("cleanId") or document.get("cleanId2")
    map_id = document.get("mapId")
    if clean_id is None and map_id is None:
        return None
    return f"{clean_id or ''}:{map_id if map_id is not None else ''}"


def saved_map_entries():
    entries = load_json(SAVED_MAPS_FILE, [])
    return entries if isinstance(entries, list) else []


def saved_map_entry(map_id):
    if not isinstance(map_id, str) or not re.fullmatch(r"[0-9a-f]{24}", map_id):
        return None
    return next((entry for entry in saved_map_entries()
                 if isinstance(entry, dict) and entry.get("id") == map_id), None)


def saved_map_path(map_id):
    if not isinstance(map_id, str) or not re.fullmatch(r"[0-9a-f]{24}", map_id):
        raise ValueError("Invalid saved map ID")
    return os.path.join(MAPS_DIR, map_id + ".json")


def read_saved_map(map_id):
    entry = saved_map_entry(map_id)
    if entry is None:
        raise ValueError("Saved map not found")
    with open(saved_map_path(map_id), "rb") as f:
        content = f.read()
    if hashlib.md5(content).hexdigest() != entry.get("md5"):
        raise ValueError("Saved map failed its integrity check")
    return entry, content


def save_map_snapshot(document, name="", collection=0):
    if not isinstance(document, dict) or not document.get("map"):
        raise ValueError("Map is not available")
    if not isinstance(name, str) or len(name.strip()) > 60:
        raise ValueError("Map names must be at most 60 characters")
    content = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
    digest = hashlib.md5(content).hexdigest()
    identity = map_identity(document)
    with SAVED_MAPS_LOCK:
        entries = saved_map_entries()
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
        temporary = saved_map_path(map_id) + ".tmp"
        with open(temporary, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, saved_map_path(map_id))
        entries.append(entry)
        atomic_json(SAVED_MAPS_FILE, entries)
    STATE["saved_maps_updated_at"] = int(time.time() * 1000)
    save_state()
    pwa_publish()
    log(f"   -> saved map snapshot {map_id} ({len(content)} bytes)")
    return entry


def archive_current_map():
    document = load_json(MAP_FILE)
    if document and document.get("map"):
        clean_id = document.get("cleanId") or document.get("cleanId2") or "previous"
        save_map_snapshot(document, f"Previous map {clean_id}")


def saved_map_download(entry):
    return f"http://{FAKE_IP}:{HTTP_PORT}/clean/record/downloadMap?id={entry['id']}"


def store_map(document):
    if not isinstance(document, dict) or not document.get("map"):
        return False
    if not document.get("width") or not document.get("height"):
        return False
    previous = load_json(MAP_FILE)
    if previous and map_identity(previous) != map_identity(document):
        archive_current_map()
    atomic_json(MAP_FILE, document)
    STATE["map_updated_at"] = int(time.time() * 1000)
    save_state()
    pwa_publish()
    log(f"   -> stored map {document['width']}x{document['height']}")
    return True


def store_map_upload(content_type, body):
    from email.parser import BytesParser
    from email.policy import default
    message = BytesParser(policy=default).parsebytes(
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


def send_robot_command(info_type, data, usid="app", taskid=None, raw=False):
    """Push a command to the robot NOW (its push channel must be connected).
    Returns True if sent."""
    conn = ROBOT_PUSH.get("conn")
    if not conn or not STATE.get("pushkey"):
        return False
    inner = {
        "data": data if raw or isinstance(data, str) else json.dumps(data, ensure_ascii=False),
        "extend": {"taskid": taskid or secrets.token_hex(8), "usid": usid},
        "infoType": str(info_type),
        "sn": ROBOT_SN,
    }
    try:
        pkt, ack_nr = build_push_packet(inner, STATE["pushkey"],
                                        seq_state=ROBOT_PUSH.setdefault("seq", {"seq": 0x5A61111111111111}))
        with ROBOT_PUSH["lock"]:
            conn.sendall(pkt)
        log(f"   !!! robot command sent via push: infoType={info_type} ack={ack_nr}")
        return True
    except Exception as e:
        log(f"   robot command failed: {e!r}")
        return False


def forward_to_apps(info_type, data_str, event=4, taskid=None, create_time=None):
    """Forward a robot status/event to all connected app push channels,
    wrapped the way the real cloud wraps it (stonegray's captured format)."""
    if not cfg().get("forward_apps", True):
        return
    with APP_PUSH_LOCK:
        clients = list(APP_PUSH_CLIENTS)
    if not clients:
        return
    envelope = {
        "createTime": str(create_time or int(time.time())),
        "data": data_str if isinstance(data_str, str) else json.dumps(data_str, ensure_ascii=False),
        "event": event,
        "sn": ROBOT_SN,
        "taskid": str(taskid or int(time.time() * 1000)),
    }
    try:
        pkt, _ = build_push_packet(envelope, STATE.get("app_pushkey") or "0" * 16,
                                   product_id=60009, encrypt=True)
    except Exception as e:
        log(f"   app-forward build failed: {e}")
        return
    dead = []
    for c_ in clients:
        try:
            c_.sendall(pkt)
        except Exception:
            dead.append(c_)
    if dead:
        with APP_PUSH_LOCK:
            for c_ in dead:
                if c_ in APP_PUSH_CLIENTS:
                    APP_PUSH_CLIENTS.remove(c_)
    log(f"   forwarded infoType={info_type} event={event} taskid={taskid} to {len(clients)} app client(s)")


def fake_response(method, path, headers, body, c, local_ip=""):
    host = headers.get("host", "?")
    params = parse_qs(body.decode("utf-8", "replace")) if body else {}
    # tailnet clients arrive via host DNAT to the bridge leg (not the LAN IP)
    tailnet_client = bool(TAILNET_IP) and local_ip != FAKE_IP

    # ---- shared robot/app ----
    if path.startswith("/list/get"):
        ans = c["list_get_answer"] or \
              (f"{TAILNET_IP}:{TLS_PORT}" if tailnet_client else f"{FAKE_IP}:{TLS_PORT}")
        resp = f"{ans}\n{ans}".encode()
        log(f"   -> list/get answered {resp!r} ({'tailnet' if tailnet_client else 'lan'} client)")
        return 200, "text/plain", resp
    if "cacert" in path or path.endswith(".pem") or path.startswith("/ca/"):
        try:
            with open(CERT, "rb") as f:
                return 200, "application/x-pem-file", f.read()
        except FileNotFoundError:
            pass
    if path.startswith("/upgrade/getNewVersion"):
        log("   -> getNewVersion answered hasNew=0 (update blocked)")
        return 200, "application/json", json.dumps(
            {"errorCode": 0, "errorMsg": "成功", "result": {"hasNew": 0}},
            ensure_ascii=False).encode()
    # real static files fetched from the cloud once (shipped in the image):
    # errorInfo_*.json, modelalias.json, ios_config_*.json, consume_s7_*.json
    base = os.path.basename(path.split("?")[0])
    if base.endswith(".json") and "_" in base or base == "modelalias.json":
        try:
            with open(os.path.join(D, base), "rb") as f:
                return 200, "application/json", f.read()
        except FileNotFoundError:
            pass

    # ---- robot endpoints ----
    if path.startswith("/clean/dev/register"):
        STATE["sid"] = secrets.token_hex(16)
        pk = secrets.token_hex(8)
        save_pushkey(pk)
        save_state()
        log(f"   !!! REGISTER -> issuing sid={STATE['sid']} pushKey={pk}")
        return 200, "application/json", jbody(0, {"sid": STATE["sid"], "pushKey": pk})
    if path.startswith("/clean/dev/sync"):
        # capture robot version info for GetList
        if params.get("version"):
            STATE["version"] = params["version"][0]
            STATE["versionCode"] = int(params.get("versionCode", ["0"])[0])
            save_state()
        setting = json.dumps(c.get("sync_setting") or
                             {"mapIntv": 1, "pathIntv": 1, "statusIntv": 1})
        return 200, "application/json", jbody(0, {"setting": setting})
    if path.startswith("/clean/dev/reportMaterialStatus"):
        STATE["material"] = {k: v[0] for k, v in params.items()}
        STATE.setdefault("material_status", {}).update(material_consumption(STATE["material"]))
        STATE["material_status_at"] = int(time.time() * 1000)
        save_state()
        pwa_publish()
        return 200, "application/json", jbody(0)
    if path.startswith("/clean/cmd/response") or path.startswith("/clean/dev/event"):
        # multipart upload (event=5, map file): echo the taskid if present
        if headers.get("content-type", "").startswith("multipart/form-data"):
            import re as _re
            store_map_upload(headers["content-type"], body)
            mtask = _re.search(rb'name="taskid"\r\n\r\n([^\r\n]+)', body)
            data = {"taskid": mtask.group(1).decode()} if mtask else {}
            mm = _re.search(rb'\{"infoType":20002.*?\}\r?\n', body, _re.S)
            if mm:
                try:
                    STATE["last_map_meta"] = json.loads(mm.group(0).decode())["data"]
                    save_state()
                except Exception:
                    pass
            return 200, "application/json", jbody(0, data)
        # urlencoded event/status: capture + forward to app clients
        try:
            evt = json.loads(params.get("data", ["{}"])[0])
            it = evt.get("infoType")
            if it == 20002:
                store_map(evt.get("data"))
            if it == 20001:
                status = evt.get("data")
                if isinstance(status, dict):
                    with REMOTE_CONTROL_LOCK:
                        remote_position = (STATE.get("remote_position")
                                           if REMOTE_CONTROL.get("session") else None)
                    if remote_position:
                        status = dict(status)
                        status.update(remote_position)
                    update_cleaning_history(status)
                    update_track(status)
                STATE["last_status"] = status
                STATE["last_status_at"] = int(time.time() * 1000)
                save_state()
            elif it in (21026, 21037, "21026", "21037"):
                log(f"   remote response infoType={it} data={json.dumps(evt.get('data'), ensure_ascii=False)}")
                if it in (21026, "21026"):
                    configure_remote_endpoint(evt.get("data"))
                else:
                    update_remote_position(evt.get("data"))
            elif it in (21002, "21002"):
                strategy = evt.get("data")
                if isinstance(strategy, dict):
                    STATE["cleaning_strategy"] = strategy
                    STATE["cleaning_strategy_at"] = int(time.time() * 1000)
                    save_state()
            elif it == 21015:
                STATE["material_status"] = evt.get("data")
                STATE["material_status_at"] = int(time.time() * 1000)
                save_state()
            if it:
                pwa_publish()
                forward_to_apps(
                    it, params["data"][0],
                    event=10 if path.startswith("/clean/cmd/response") else 4,
                    taskid=params.get("taskid", [None])[0],
                    create_time=params.get("createtime", [None])[0])
        except Exception:
            pass
        if os.path.exists(INJECT_FILE):
            try:
                with open(INJECT_FILE, "rb") as f:
                    payload = f.read()
                os.unlink(INJECT_FILE)
                log(f"   !!! INJECTING {len(payload)}B: {payload[:200]!r}")
                return 200, "application/json", payload
            except Exception as e:
                log(f"   inject failed: {e}")
        return 200, "application/json", jbody(0)

    # ---- app endpoints ----
    if path.startswith("/common/user/login") or path.startswith("/common/user/"):
        app_pk = secrets.token_hex(8)
        STATE["app_pushkey"] = app_pk
        app_sid = secrets.token_hex(16)
        STATE["app_sid"] = app_sid
        save_state()
        log(f"   app login -> sid={app_sid[:8]}... pushKey={app_pk}")
        return 200, "application/json", jbody(0, {
            "sid": app_sid, "pushKey": app_pk, "qid": APP_QID, "u": APP_QID,
            "q": "", "t": "", "nickname": "local", "username": "local",
            "avatarUrl": "", "mAvatarUrl": "", "sn": ROBOT_SN, "hardware": "S7",
            "support": SUPPORT_BLOB})
    if path.startswith("/clean/bind/bind"):
        return 200, "application/json", jbody(0, {
            "sn": ROBOT_SN, "imageUrl": "https://p.ssl.qhimg.com/t01047fcf6ee991aeb9.png",
            "nickName": "360 S7", "hardware": "S7", "support": SUPPORT_BLOB})
    if "GetList" in path or "getDevList" in path:
        st = STATE.get("last_status") or {}
        dev = {
            "sn": ROBOT_SN, "devType": 3,
            "icon": "https://p.ssl.qhimg.com/t01047fcf6ee991aeb9.png",
            "title": "360-robot", "hardware": "S7", "pkcode": "", "hwSn": "",
            "version": STATE.get("version", "1.8.9"),
            "versionCode": STATE.get("versionCode", 2976),
            "role": 1, "online": 1, "support": SUPPORT_BLOB, "alexaDefault": 0,
            "ownerQid": int(APP_QID or 0), "ownerImage": "", "ownerNickName": "local",
            "bindTime": 1588354637,
        }
        return 200, "application/json", jbody(0, {"list": [dev]})
    if "getModelInfo" in path:
        # verbatim shape from the real cloud (captured 2026-12-13)
        mi = {"model": "S7", "name": "360 S7", "type": "3",
              "iconList": [
                  {"func": "devShare", "icon": "https://p2.ssl.qhimg.com/t01e6295278883247e2.png"},
                  {"func": "recordShare", "icon": "https://p5.ssl.qhimg.com/t01f665adc72b23ebfe.png"},
                  {"func": "ota", "icon": "https://p2.ssl.qhimg.com/t01a1ec83b7f66e22a6.png"},
                  {"func": "devList", "icon": "https://p.ssl.qhimg.com/t01047fcf6ee991aeb9.png"}]}
        return 200, "application/json", jbody(0, {"modelInfo": mi})
    if path.startswith("/clean/cmd/send"):
        it = params.get("infoType", [""])[0]
        data = params.get("data", ["{}"])[0]
        taskid = params.get("taskid", [""])[0] or secrets.token_hex(8)
        app_sid = ""
        for part in headers.get("cookie", "").split(";"):
            part = part.strip()
            if part.startswith("sid="):
                app_sid = part[4:]
        if not ROBOT_PUSH.get("conn"):
            # errno:212 = "robot is offline" (the real cloud's answer shape)
            return 200, "application/json", jbody(212, {"taskid": taskid}, "Kehrroboter ist offline")
        if data == "" or data == "{}":   # bare status query (app polls 20001): just report online
            return 200, "application/json", jbody(0, {"taskid": taskid})
        ok = send_robot_command(it, data, usid=app_sid or "app", taskid=taskid)
        log(f"   app cmd/send infoType={it} -> {'sent' if ok else 'FAILED'}")
        return 200, "application/json", jbody(0 if ok else 212,
                                              {"taskid": taskid},
                                              "Succeeded" if ok else "Kehrroboter ist offline")
    if path.startswith("/clean/record/setAreaSetting"):
        taskid = params.get("taskid", [""])[0] or secrets.token_hex(8)
        clean_id = params.get("cleanId", [""])[0]
        try:
            area_setting = json.loads(params.get("areaSetting", [""])[0])
            map_id = int(params.get("mapId", ["0"])[0])
        except ValueError:
            return 200, "application/json", jbody(100, {"taskid": taskid}, "Invalid areaSetting")
        if not ROBOT_PUSH.get("conn"):
            return 200, "application/json", jbody(212, {"taskid": taskid}, "Kehrroboter ist offline")
        cmd = params.get("cmd", [""])[0]
        ok = save_area_setting(clean_id, area_setting, "app", taskid, cmd=cmd, map_id=map_id)
        log(f"   app area settings: cleanId={clean_id} mapId={map_id} -> {'sent' if ok else 'FAILED'}")
        return 200, "application/json", jbody(0 if ok else 212,
                                              {"taskid": taskid},
                                              "Succeeded" if ok else "Kehrroboter ist offline")
    if path.startswith("/clean/record/setAreaAndCleaning"):
        taskid = params.get("taskid", [""])[0] or secrets.token_hex(8)
        clean_id = params.get("cleanId", [""])[0]
        try:
            area_setting = json.loads(params.get("areaSetting", [""])[0])
        except ValueError:
            return 200, "application/json", jbody(100, {"taskid": taskid}, "Invalid areaSetting")
        if not ROBOT_PUSH.get("conn"):
            return 200, "application/json", jbody(212, {"taskid": taskid}, "Kehrroboter ist offline")
        ok = start_room_cleaning(clean_id, area_setting, "app", taskid)
        log(f"   app room cleaning: cleanId={params.get('cleanId', [''])[0]} -> {'sent' if ok else 'FAILED'}")
        return 200, "application/json", jbody(0 if ok else 212,
                                              {"taskid": taskid},
                                              "Succeeded" if ok else "Kehrroboter ist offline")
    if path.startswith("/clean/record/getAreaSetting"):
        pending = STATE.get("room_cleaning") or {}
        clean_id = params.get("cleanId", [""])[0]
        area_setting = pending.get("areaSetting") if pending.get("cleanId") == clean_id else None
        if area_setting is None:
            try:
                area_setting = load_map_document().get("smartArea")
            except (FileNotFoundError, ValueError):
                pass
        if not isinstance(area_setting, dict):
            return 200, "application/json", jbody(100, errmsg="Area settings are not available")
        return 200, "application/json", jbody(0, {
            "areaSetting": json.dumps(area_setting, separators=(",", ":"), ensure_ascii=False)})
    if path.startswith("/clean/record/getList"):
        records = [{"cleanId": record.get("id", "").rsplit(":", 1)[0],
                    "startTime": record.get("startedAt", 0) // 1000,
                    "cleanTime": record.get("cleanTime", 0),
                    "cleanArea": record.get("cleanArea", 0),
                    "subMode": record.get("mode") or "smart"}
                   for record in reversed(STATE.get("history", [])) if record.get("id")]
        return 200, "application/json", jbody(0, {"list": records})
    if path.startswith("/clean/record/getBackupMapList"):
        entries = []
        for entry in reversed(saved_map_entries()):
            entries.append({
                "cleanId": entry["cleanId"],
                "startTime": entry.get("createdAt", 0) // 1000,
                "isCollection": entry.get("isCollection", 0),
                "mapName": entry.get("name", "Saved map"),
                "record": {},
                "backupMap": {"downUrl": saved_map_download(entry),
                              "name": entry.get("name", "Saved map"),
                              "md5": entry["md5"]},
            })
        return 200, "application/json", jbody(0, {"list": entries})
    if path.startswith("/clean/record/downloadMap"):
        map_id = parse_qs(path.partition("?")[2]).get("id", [""])[0]
        try:
            _, content = read_saved_map(map_id)
        except (ValueError, FileNotFoundError):
            return 404, "application/json", jbody(404, errmsg="Saved map not found")
        return 200, "application/json", content
    if path.startswith("/clean/record/updateMapName"):
        clean_id = params.get("cleanId", [""])[0]
        name = params.get("mapName", [""])[0].strip()
        if not name or len(name) > 60:
            return 200, "application/json", jbody(100, errmsg="Invalid map name")
        with SAVED_MAPS_LOCK:
            entries = saved_map_entries()
            matches = [entry for entry in entries if entry.get("cleanId") == clean_id]
            if not matches:
                return 200, "application/json", jbody(404, errmsg="Saved map not found")
            matches[-1]["name"] = name
            atomic_json(SAVED_MAPS_FILE, entries)
        return 200, "application/json", jbody(0)
    if path.startswith("/clean/record/delMapByIds"):
        ids = set(params.get("ids", [""])[0].split(","))
        with SAVED_MAPS_LOCK:
            entries = saved_map_entries()
            removed = [entry for entry in entries if entry.get("id") in ids
                       or entry.get("cleanId") in ids]
            entries = [entry for entry in entries if entry not in removed]
            atomic_json(SAVED_MAPS_FILE, entries)
            for entry in removed:
                try:
                    os.remove(saved_map_path(entry["id"]))
                except FileNotFoundError:
                    pass
        return 200, "application/json", jbody(0)
    if path.startswith("/clean/record/collect") or path.startswith("/clean/record/unCollect"):
        clean_id = params.get("cleanId", [""])[0]
        collecting = path.startswith("/clean/record/collect")
        entries = saved_map_entries()
        matching = next((entry for entry in reversed(entries)
                         if entry.get("cleanId") == clean_id), None)
        if collecting and matching is None:
            try:
                document = load_map_document()
                if str(document.get("cleanId") or document.get("cleanId2")) == clean_id:
                    save_map_snapshot(document, collection=1)
                else:
                    return 200, "application/json", jbody(404, errmsg="Map is not available locally")
            except (FileNotFoundError, ValueError) as error:
                return 200, "application/json", jbody(404, errmsg=str(error))
        else:
            if matching is None:
                return 200, "application/json", jbody(404, errmsg="Saved map not found")
            with SAVED_MAPS_LOCK:
                matching["isCollection"] = 1 if collecting else 0
                atomic_json(SAVED_MAPS_FILE, entries)
        return 200, "application/json", jbody(0)
    if path.startswith("/clean/record/getOne"):
        clean_id = parse_qs(path.partition("?")[2]).get("cleanId", [""])[0]
        local = next((record for record in reversed(STATE.get("history", []))
                      if record.get("id", "").rsplit(":", 1)[0] == clean_id and record.get("map")), None)
        if local is not None:
            record = copy.deepcopy(local["map"])
            record["posArray"] = local.get("track", [])
        else:
            try:
                record = load_map_document()
            except (FileNotFoundError, ValueError):
                return 200, "application/json", jbody(100, errmsg="Map is not available")
        record["SN"] = ROBOT_SN
        return 200, "application/json", jbody(0, {"record": record})
    if path.startswith("/clean/ad/applist"):
        return 200, "application/json", jbody(0, {"data": []})
    if path.startswith("/clean/record/statis") or path.startswith("/clean/record/allStatis"):
        st = STATE.get("last_status") or {}
        if path.endswith("allStatis"):
            d = {"allCleanArea": st.get("allArea", 0), "allCleanCount": 0,
                 "allCleanTime": st.get("allTime", 0), "allMopArea": 0}
        else:
            d = {"cleanArea": st.get("allArea", 0), "cleanCount": 0,
                 "cleanTime": st.get("allTime", 0), "mopArea": 0, "clues": ""}
        return 200, "application/json", jbody(0, d)
    if path.startswith("/clean/record/"):
        return 200, "application/json", jbody(0, {"list": []})
    if path.startswith("/clean/dev/getMaterialStatus") or path.startswith("/clean/dev/getC60Material"):
        return 200, "application/json", jbody(0, {ROBOT_SN: []})
    if path.startswith("/clean/modelalias.json") or "errorinfo" in path.lower():
        return 200, "application/json", b"{}"

    # generic fallback for anything else
    return 200, "application/json", jbody(0)


def relay_http(method, path, headers, body, peer):
    """Reverse-proxy to the real host (DNS via DoH)."""
    host = headers.get("host", "").split(":")[0]
    if not host:
        return 502, "application/json", jbody(502, {"err": "no host"})
    ip = real_ip(host)
    if not ip:
        return 502, "application/json", jbody(502, {"err": f"no ip for {host}"})
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        s = socket.create_connection((ip, 443), timeout=10)
        ts = ctx.wrap_socket(s, server_hostname=host)
        ts.settimeout(15)
        hdrs = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        req = f"{method} {path} HTTP/1.1\r\n{hdrs}\r\n".encode() + body
        ts.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = ts.recv(65536)
            if not chunk:
                raise ConnectionError("short read")
            buf += chunk
        head, buf = buf.split(b"\r\n\r\n", 1)
        status = int(head.split(b" ")[1])
        rh = {}
        for ln in head.split(b"\r\n")[1:]:
            if b": " in ln:
                k, v = ln.split(b": ", 1)
                rh[k.decode("latin1").lower()] = v.decode("latin1")
        clen = int(rh.get("content-length", "-1"))
        rbody = buf
        if clen >= 0:
            while len(rbody) < clen:
                chunk = ts.recv(65536)
                if not chunk:
                    break
                rbody += chunk
            rbody = rbody[:clen]
        else:  # no length: read till close
            ts.settimeout(5)
            try:
                while True:
                    chunk = ts.recv(65536)
                    if not chunk:
                        break
                    rbody += chunk
            except Exception:
                pass
        ts.close()
        if path.startswith("/clean/record/getList"):
            cookie = headers.get("cookie", "")
            if cookie and len(cookie) <= 8192:
                STATE["app_cookie"] = cookie
                query = parse_qs(path.partition("?")[2])
                STATE["app_request_params"] = {
                    key: query[key][0] for key in ("countryId", "from", "lang", "mcc")
                    if query.get(key)}
                save_state()
            try:
                import_cloud_history(json.loads(rbody))
            except (ValueError, AttributeError) as error:
                log(f"   cloud history import failed: {error!r}")
        if path.startswith("/clean/record/getOne"):
            try:
                clean_id = parse_qs(path.partition("?")[2]).get("cleanId", [""])[0]
                import_cloud_record(json.loads(rbody), clean_id)
            except (ValueError, AttributeError) as error:
                log(f"   cloud recording import failed: {error!r}")
        if path.startswith("/common/user/login"):
            try:
                login_data = json.loads(rbody).get("data", {})
                if login_data.get("pushKey"):
                    STATE["app_pushkey"] = login_data["pushKey"]
                    STATE["app_sid"] = login_data.get("sid")
                    save_state()
                    log("   captured app pushKey from real login")
            except (ValueError, AttributeError) as e:
                log(f"   app login capture failed: {e!r}")
        if cfg().get("debug_capture"):
            try:
                fn = os.path.join(LOGDIR, "relay_%s.bin" % datetime.datetime.now().strftime("%H%M%S_%f"))
                with open(fn, "wb") as f:
                    f.write(rbody)
            except Exception:
                pass
        log(f"   -> RELAYED {method} {host}{path} -> {status} {len(rbody)}B  head: {rbody[:200]!r}")
        return status, rh.get("content-type", "application/octet-stream"), rbody
    except Exception as e:
        log(f"   relay {host} failed: {e!r}")
        return 502, "application/json", jbody(502, {"err": str(e)})


CRLF = b"\r\n"


def http_loop(conn, peer, first_chunk, tls_info=""):
    conn.settimeout(120)
    buf = first_chunk
    while True:
        try:
            while CRLF + CRLF not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            head, buf = buf.split(CRLF + CRLF, 1)
            lines = head.split(CRLF)
            try:
                method, path, _ver = lines[0].split(b" ", 2)
            except ValueError:
                return
            headers = {}
            for ln in lines[1:]:
                if b": " in ln:
                    k, v = ln.split(b": ", 1)
                    headers[k.decode("latin1").lower()] = v.decode("latin1")
            clen = int(headers.get("content-length", "0") or "0")
            if clen and headers.get("expect", "").lower() == "100-continue":
                conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            while len(buf) < clen:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            body, buf = buf[:clen], buf[clen:]
            m, p = method.decode(), path.decode("latin1")
            if pwa_handle_http(conn, m, p, headers, body, peer):
                return
            c = cfg()
            relay_forced = any(p.startswith(x) for x in (c.get("relay_paths") or []))
            faked = (any(p.startswith(x) for x in FAKED_PREFIXES) or "cacert" in p) and not relay_forced
            log(f"HTTP {m} {p}  Host={headers.get('host','?')}  from={peer}  len={len(body)}"
                f"{'  [FAKE]' if faked else '  [RELAY]' if c['http_relay'] else '  [FAKE/generic]'}")
            if c.get("debug_capture"):
                log(f"   hdrs: {json.dumps(headers)[:400]}")
            if body and c.get("debug_capture"):
                fn = os.path.join(LOGDIR, "body_%s.bin" % datetime.datetime.now().strftime("%H%M%S_%f"))
                with open(fn, "wb") as f:
                    f.write(body)
                log(f"   body[{len(body)}] -> {fn}  head: {body[:300]!r}")
            if faked:
                status, ctype, resp = fake_response(m, p, headers, body, c, conn.getsockname()[0])
            elif c["http_relay"]:
                status, ctype, resp = relay_http(m, p, headers, body, peer)
            else:
                status, ctype, resp = 200, "application/json", jbody(0)
            # uploads (multipart) get Connection: close — embedded clients often
            # read-to-close and mis-handle keep-alive on big posts
            is_upload = "multipart/form-data" in headers.get("content-type", "")
            close_after = is_upload or c.get("close_after_response")
            conn_hdr = b"close" if close_after else b"keep-alive"
            out = (b"HTTP/1.1 %d OK\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
                   b"Connection: %s\r\n\r\n") % (status, ctype.encode(), len(resp), conn_hdr) + resp
            conn.sendall(out)
            if faked:
                log(f"   -> {status} {len(resp)}B  {resp[:200]!r}")
            if close_after:
                try:
                    conn.close()
                except Exception:
                    pass
                return
        except (socket.timeout, ssl.SSLError, ConnectionResetError):
            return
        except Exception as e:
            log(f"HTTP error from {peer}: {e!r}")
            return


# ------------------------------------------------------------- push layer

def build_push_packet(inner: dict, pushkey: str, product_id: int = 60008,
                      seq_state: dict = None, encrypt: bool = True):
    """Frame a server->robot push packet (cavefire Server_Packet format)."""
    data = aes_encrypt_b64(pushkey, json.dumps(inner)) if encrypt else json.dumps(inner, ensure_ascii=False)
    payload = json.dumps({"data": data, "devType": 3, "encrypt": 1 if encrypt else 0},
                         ensure_ascii=False).encode()
    ack_nr = secrets.randbelow(90000) + 1000
    ack = f"ack:{ack_nr}".encode()
    if seq_state is None:
        seq_state = {"seq": 0x5A61111111111111}
    seq_state["seq"] = (seq_state["seq"] + ack_nr) & 0xFFFFFFFFFFFFFFFF
    pkt = bytearray()
    pkt += (0x0005).to_bytes(2, "big") + (0x0003).to_bytes(2, "big")
    pkt += len(ack).to_bytes(2, "big") + ack
    pkt += (len(payload) + 16).to_bytes(4, "big")
    pkt += seq_state["seq"].to_bytes(8, "big")
    pkt += product_id.to_bytes(4, "big")
    pkt += len(payload).to_bytes(4, "big") + payload
    return bytes(pkt), ack_nr


PUSH_CMD_FILE = os.environ.get("PUSH_CMD_FILE", "/tmp/fakecloud_pushcmd.json")


def _recv_into(conn, buf, n):
    """Read until buf has >= n bytes, tolerating idle timeouts (the 1s timeout
    exists only to keep the loop responsive; mid-frame stalls are fine)."""
    while len(buf) < n:
        try:
            chunk = conn.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            raise ConnectionError("closed mid-frame")
        buf += chunk


def push_local(conn, peer, first_chunk):
    """Terminate the robot's push channel: pong pings, parse/decrypt/ack data,
    and inject commands from PUSH_CMD_FILE ({\"infoType\":\"21020\",\"data\":{...}})."""
    conn.settimeout(1)
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 20), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, option):
            try:
                conn.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
            except OSError:
                pass
    buf = bytearray(first_chunk)
    log(f"PUSH(local) connect from {peer}")
    seq_state = {"seq": 0x5A61111111111111}
    pending_acks = []
    send_lock = ROBOT_PUSH["lock"]            # shared: file-inject + app cmd/send
    stop = threading.Event()
    session = {"robot": False, "activity": time.monotonic()}

    def cmd_watcher():
        while not stop.is_set():
            stop.wait(2)
            if stop.is_set():
                return
            if not os.path.exists(PUSH_CMD_FILE):
                continue
            try:
                with open(PUSH_CMD_FILE) as f:
                    cmd = json.load(f)
                os.unlink(PUSH_CMD_FILE)
                sn = cmd.get("sn", ROBOT_SN)
                inner = {
                    "data": json.dumps(cmd.get("data", {}), ensure_ascii=False),
                    "extend": {"taskid": cmd.get("taskid", secrets.token_hex(8)),
                               "usid": cmd.get("usid", "admin")},
                    "infoType": str(cmd["infoType"]),
                    "sn": sn,
                }
                if not STATE.get("pushkey"):
                    log("PUSH inject: no pushKey (robot didn't register with us?)")
                    continue
                pkt, ack_nr = build_push_packet(inner, STATE["pushkey"],
                                                seq_state=seq_state,
                                                encrypt=cmd.get("encrypt", 1) == 1)
                with send_lock:
                    conn.sendall(pkt)
                pending_acks.append(ack_nr)
                log(f"!!! PUSH injected infoType={cmd['infoType']} ack_nr={ack_nr}")
            except Exception as e:
                log(f"PUSH inject error: {e!r}")

    def keepalive_worker():
        while not stop.wait(20):
            if not session["robot"]:
                continue
            idle = time.monotonic() - session["activity"]
            if idle >= 90:
                log(f"PUSH {peer} no traffic for {idle:.0f}s; closing stale robot session")
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    threading.Thread(target=cmd_watcher, daemon=True).start()
    threading.Thread(target=keepalive_worker, daemon=True).start()

    try:
        while True:
            try:
                while len(buf) < 4:
                    chunk = conn.recv(65536)
                    if not chunk:
                        log(f"PUSH {peer} closed")
                        return
                    buf += chunk
            except socket.timeout:
                continue
            if buf[0:2] != b"\x00\x05":
                log(f"PUSH {peer} bad magic: {buf[:32].hex()}")
                return
            ptype = int.from_bytes(buf[2:4], "big")
            if ptype == 0x0000:                       # ping -> pong
                del buf[:4]
                session["activity"] = time.monotonic()
                with send_lock:
                    conn.sendall(b"\x00\x05\x00\x01")
                continue
            if ptype == 0x0001:                       # pong (unsolicited) — just log
                del buf[:4]
                session["activity"] = time.monotonic()
                log(f"PUSH {peer} pong")
                continue
            if ptype == 0x0002:                       # login: len(2) + text payload
                _recv_into(conn, buf, 6)
                plen = int.from_bytes(buf[4:6], "big")
                _recv_into(conn, buf, 6 + plen)
                text = bytes(buf[6:6 + plen]).decode("utf-8", "replace")
                del buf[:6 + plen]
                fields = dict(ln.split(":", 1) for ln in text.split("\n") if ":" in ln)
                product = 60008
                if "u" in fields and "@" in fields["u"]:
                    try:
                        product = int(fields["u"].rsplit("@", 1)[1])
                    except Exception:
                        pass
                is_robot = ROBOT_SN in fields.get("u", "")
                log(f"PUSH {peer} LOGIN: {text!r} (product={product}, role={'robot' if is_robot else 'app'})")
                resp = f"id:{product}\nr:0".encode()
                with send_lock:
                    conn.sendall(b"\x00\x05\x00\x06" + len(resp).to_bytes(2, "big") + resp)
                if is_robot:
                    session["robot"] = True
                    ROBOT_PUSH["conn"] = conn
                    ROBOT_PUSH["seq"] = seq_state
                    pwa_publish()
                    log(f"PUSH {peer} -> robot login accepted; command channel armed")
                else:
                    with APP_PUSH_LOCK:
                        APP_PUSH_CLIENTS.append(conn)
                    log(f"PUSH {peer} -> app login accepted; {len(APP_PUSH_CLIENTS)} app client(s)")
                session["activity"] = time.monotonic()
                continue
            # types 0x0003 (data) / 0x0004 (ack): len(2) + ack string
            _recv_into(conn, buf, 6)
            len_ack = int.from_bytes(buf[4:6], "big")
            _recv_into(conn, buf, 6 + len_ack)
            ack_str = bytes(buf[6:6 + len_ack]).decode("utf-8", "replace")
            if ptype == 0x0004:                       # ack frame
                del buf[:6 + len_ack]
                try:
                    nr = int(ack_str.split(":", 1)[1])
                    if nr in pending_acks:
                        pending_acks.remove(nr)
                        log(f"PUSH {peer} ACKed our command (ack:{nr})")
                    else:
                        log(f"PUSH {peer} ACK {ack_str}")
                except Exception:
                    log(f"PUSH {peer} ACK {ack_str}")
                session["activity"] = time.monotonic()
                continue
            if ptype != 0x0003:
                log(f"PUSH {peer} unknown type={ptype:#06x} ack_str={ack_str!r} buf_head={buf[:48].hex()}")
                return
            # data frame: remaining(4) seq(8) product(4) psize(4) payload
            _recv_into(conn, buf, 6 + len_ack + 20)
            off = 6 + len_ack
            remaining = int.from_bytes(buf[off:off + 4], "big")
            total = off + 4 + remaining
            _recv_into(conn, buf, total)
            seq = int.from_bytes(buf[off + 4:off + 12], "big")
            product = int.from_bytes(buf[off + 12:off + 16], "big")
            psize = int.from_bytes(buf[off + 16:off + 20], "big")
            payload = bytes(buf[off + 20:off + 20 + psize])
            del buf[:total]
            session["activity"] = time.monotonic()
            log(f"PUSH {peer} DATA type={ptype:#06x} {ack_str} seq={seq:#x} product={product} payload[{psize}]")
            if cfg().get("debug_capture"):
                fn = os.path.join(LOGDIR, "push_%s.bin" % datetime.datetime.now().strftime("%H%M%S_%f"))
                with open(fn, "wb") as f:
                    f.write(payload)
            try:
                pj = json.loads(payload)
                log(f"   payload json keys: {list(pj.keys())} encrypt={pj.get('encrypt')}")
                if pj.get("encrypt") == 1 and STATE.get("pushkey"):
                    try:
                        dec = aes_decrypt_b64(STATE["pushkey"], pj["data"])
                        log(f"   !!! decrypted: {dec[:500]}")
                    except Exception as e:
                        log(f"   decrypt failed: {e}")
                elif pj.get("encrypt") == 0:
                    log(f"   plaintext data: {str(pj.get('data'))[:300]}")
            except Exception:
                log(f"   payload not json, head: {payload[:64].hex()}")
            try:
                nr = ack_str.split(":", 1)[1]
            except Exception:
                nr = "0"
            ack = b"\x00\x05\x00\x04" + len_ack.to_bytes(2, "big") + b"ack:" + nr.encode()
            with send_lock:
                conn.sendall(ack)
    except (ConnectionResetError, BrokenPipeError):
        log(f"PUSH {peer} reset")
    except ConnectionError as e:
        log(f"PUSH {peer} {e}; partial buf: {bytes(buf[:80]).hex()}")
    except Exception as e:
        log(f"PUSH {peer} error: {e!r}")
    finally:
        stop.set()
        if ROBOT_PUSH.get("conn") is conn:
            ROBOT_PUSH["conn"] = None
            close_remote_control()
            pwa_publish()
            log(f"PUSH {peer} robot command channel disarmed")
        with APP_PUSH_LOCK:
            if conn in APP_PUSH_CLIENTS:
                APP_PUSH_CLIENTS.remove(conn)
                log(f"PUSH {peer} app client removed; {len(APP_PUSH_CLIENTS)} left")


def push_relay(conn, peer, first_chunk, upstream):
    """Splice the push channel to the real server while tapping bytes."""
    host, port = upstream.split(":")
    log(f"PUSH(relay) {peer} -> {upstream}")
    try:
        up = socket.create_connection((host, int(port)), timeout=10)
    except Exception as e:
        log(f"PUSH relay upstream failed: {e}")
        conn.close()
        return
    up.settimeout(None)
    conn.settimeout(None)

    def pump(a, b, name):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                if cfg().get("debug_capture"):
                    log(f"PUSH-tap {name} {len(data)}B: {data[:96].hex()}")
                    fn = os.path.join(LOGDIR, "push_relay_%s_%s.bin" % (
                        name.replace("->", "_"), datetime.datetime.now().strftime("%H%M%S_%f")))
                    with open(fn, "wb") as f:
                        f.write(data)
                b.sendall(data)
        except Exception:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

    t = threading.Thread(target=pump, args=(up, conn, "srv->robot"), daemon=True)
    t.start()
    if first_chunk:
        log(f"PUSH-tap robot->srv {len(first_chunk)}B: {first_chunk[:96].hex()}")
        up.sendall(first_chunk)
    pump(conn, up, "robot->srv")
    t.join(timeout=5)


# ------------------------------------------------------------- raw logger

def raw_handle(conn, peer, first_chunk):
    log(f"RAW connection from {peer}, first bytes: {first_chunk[:64].hex()}")
    conn.settimeout(10)
    data = bytearray(first_chunk)
    try:
        while len(data) < 4096:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
    except Exception:
        pass
    log(f"RAW {peer} total {len(data)}B: {bytes(data[:256]).hex()}")


# ------------------------------------------------------------- TLS + mux

HTTP_METHODS = (b"GET ", b"POST", b"PUT ", b"HEAD", b"DELE", b"OPTI")


def make_ssl_ctxs():
    """Returns {'selfsign': ctx, 'le': ctx|None}."""
    out = {}
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT, KEY)
    ctx.set_servername_callback(lambda sslobj, sn, c: None)
    out["selfsign"] = ctx
    try:
        le = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        le.load_cert_chain(CERT_LE, KEY_LE)
        le.set_servername_callback(lambda sslobj, sn, c: None)
        out["le"] = le
        log(f"loaded LE cert from {CERT_LE}")
    except Exception as e:
        out["le"] = None
        log(f"no LE cert ({CERT_LE}): {e}")
    return out


def decide_verdict(c, fp):
    if fp in c["lenient_fps"]:
        return "terminate"
    if c["relay_unknown_tls"]:
        return "RELAY"
    if c["auto_hybrid"] and time.time() < HYBRID["relay_until"]:
        return "RELAY(auto)"
    return "terminate"


class Mux:
    def __init__(self, port, ssl_ctxs=None):
        self.port = port
        self.ssl_ctxs = ssl_ctxs
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.listen(64)
        self.sock = s

    def serve(self):
        log(f"mux listening on :{self.port} ({'TLS-capable' if self.ssl_ctxs else 'plain'})")
        while True:
            try:
                conn, addr = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.dispatch, args=(conn, addr), daemon=True).start()

    def dispatch(self, conn, addr):
        peer = f"{addr[0]}:{addr[1]}"
        try:
            conn.settimeout(15)
            first = conn.recv(4096, socket.MSG_PEEK)
            if not first:
                conn.close()
                return
            if first[:1] == b"\x16" and first[1:2] == b"\x03":
                if not self.ssl_ctxs:
                    log(f"TLS attempt on plain port from {peer} - closing")
                    conn.close()
                    return
                sni, fp = parse_client_hello(first)
                c = cfg()
                if fp and fp in c["reset_fps"]:
                    log(f"TLS hello {peer} sni={sni!r} fp={fp} -> RESET (reset_fps)")
                    try:
                        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                        struct.pack("ii", 1, 0))
                    except Exception:
                        pass
                    conn.close()
                    return
                verdict = decide_verdict(c, fp)
                log(f"TLS hello {peer} sni={sni!r} fp={fp} -> {verdict}")
                if verdict.startswith("RELAY"):
                    host = sni or "q.smart.360.cn"
                    ip = real_ip(host)
                    if ip:
                        splice(conn, ip, 443, tag=f"(tls {host})")
                    else:
                        conn.close()
                    return
                try:
                    sel = self.ssl_ctxs.get(c["cert"]) or self.ssl_ctxs["selfsign"]
                    tls = sel.wrap_socket(conn, server_side=True)
                    log(f"TLS HANDSHAKE OK {peer} ver={tls.version()} cipher={tls.cipher()[0]} cert={c['cert']}")
                    data = tls.recv(65536)
                    if not data:
                        tls.close()
                        return
                    if data[:4] in HTTP_METHODS:
                        http_loop(tls, peer, data, tls_info=tls.version())
                    elif data[:2] == b"\x00\x05":
                        c = cfg()
                        if c["push_upstream"]:
                            push_relay(tls, peer, data, c["push_upstream"])
                        else:
                            push_local(tls, peer, data)
                    else:
                        raw_handle(tls, peer, data)
                    try:
                        tls.close()
                    except Exception:
                        pass
                except ssl.SSLError as e:
                    log(f"TLS HANDSHAKE FAIL {peer} sni={sni!r} fp={fp}: {e}")
                    if "UNKNOWN_CA" in str(e) and c["auto_hybrid"]:
                        HYBRID["relay_until"] = time.time() + c["relay_window"]
                        log(f"auto-hybrid: strict client hit us -> relaying all "
                            f"non-lenient TLS for {c['relay_window']}s")
                    try:
                        conn.close()
                    except Exception:
                        pass
            elif first[:4] in HTTP_METHODS:
                data = conn.recv(65536)
                http_loop(conn, peer, data)
            elif first[:2] == b"\x00\x05":
                data = conn.recv(65536)
                c = cfg()
                if c["push_upstream"]:
                    push_relay(conn, peer, data, c["push_upstream"])
                else:
                    push_local(conn, peer, data)
            else:
                data = conn.recv(4096)
                raw_handle(conn, peer, data)
        except socket.timeout:
            log(f"{peer}: peek timeout")
            try:
                conn.close()
            except Exception:
                pass
        except Exception as e:
            log(f"{peer}: dispatch error {e!r}")
            try:
                conn.close()
            except Exception:
                pass


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    global FAKE_IP
    if not FAKE_IP:
        FAKE_IP = lan_ip()
    load_state()
    load_cloud_history()
    log(f"=== fakecloud v3.0 up  http=:{HTTP_PORT} tls=:{TLS_PORT} fake_ip={FAKE_IP} "
        f"aes={'pycryptodome' if HAVE_AES else 'builtin'} cert={CERT}")
    ctxs = make_ssl_ctxs() if TLS_PORT > 0 else None
    threading.Thread(target=Mux(HTTP_PORT, None).serve, daemon=True).start()
    if ctxs:
        threading.Thread(target=Mux(TLS_PORT, ctxs).serve, daemon=True).start()
    else:
        log("TLS listener DISABLED (TLS_PORT=0)")
    threading.Thread(target=nextdns_watchdog, daemon=True).start()
    threading.Thread(target=schedule_worker, daemon=True).start()
    threading.Thread(target=remote_control_watchdog, daemon=True).start()
    while True:
        time.sleep(3600)


def nextdns_watchdog():
    """Self-heal the NextDNS linked-IP (Starlink CGNAT rotates; without this the
    profile silently stops applying and the robot re-homes to the real cloud)."""
    url = os.environ.get("NEXTDNS_LINKIP_URL", "")
    if not url:
        return
    time.sleep(60)
    while True:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                body = r.read().decode().strip()
            log(f"nextdns linkip refresh -> {body}")
        except Exception as e:
            log(f"nextdns linkip refresh failed: {e!r}")
        time.sleep(300)


if __name__ == "__main__":
    main()
