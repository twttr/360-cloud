"""Messages to the official apps: forwarded robot replies, and the fixes those apps need."""

import collections
import itertools
import json
import threading
import time

from . import push_protocol, settings
from .logs import log
from .state import STATE, load_json

CLIENTS = []          # sockets of app push connections (product 60009)
CLIENTS_LOCK = threading.Lock()
COMPOSITE_REQUESTS = {}
AUTO_UPDATE_REQUESTS = collections.deque(maxlen=32)
PATH_REPLY_VARIANTS = itertools.cycle(
    ("unchanged", "string-type", "robot-header", "extend", "delayed", "empty-http-data", "all"))
PATH_REPLY_TESTS = {}
HELD_REPLIES = []
HELD_REPLY_SECONDS = 30


def remember_composite_request(taskid, data):
    try:
        requested = [str(command["infoType"]) for command in json.loads(data)["cmds"]]
    except (ValueError, KeyError, TypeError):
        return
    while len(COMPOSITE_REQUESTS) >= 32:
        COMPOSITE_REQUESTS.pop(next(iter(COMPOSITE_REQUESTS)), None)
    COMPOSITE_REQUESTS[taskid] = requested
    log(f"   composite 30000 taskid={taskid} requests={','.join(requested)}")


COMPOSITE_REPLY_TYPES = {"21014": "20002"}


def stored_composite_answers():
    document = load_json(settings.MAP_FILE)
    if not isinstance(document, dict) or not document.get("map"):
        return {}
    answers = {"21014": document}
    if document.get("chargeHandlePos"):
        answers["21008"] = {"pos": document["chargeHandlePos"],
                            "head": document.get("chargeHandlePhi", 0)}
    return answers


def complete_composite_reply(taskid, reply):
    """The robot leaves the map (21014) and charger (21008) out of its 30000
    reply and uploads the map as a separate event, so the app's request times out.
    The Android app reads the map under 20002, the type the robot uploads it with."""
    requested = COMPOSITE_REQUESTS.pop(taskid, None)
    result = reply.get("data")
    if not requested or not isinstance(result, dict):
        return reply
    commands = result.get("cmds") or []
    answered = [str(command.get("infoType")) for command in commands]
    stored = stored_composite_answers()
    filled = {COMPOSITE_REPLY_TYPES.get(it, it): stored[it]
              for it in requested if it in stored and it not in answered}
    filled = {it: data for it, data in filled.items() if it not in answered}
    log(f"   composite 30000 taskid={taskid} robot answered={','.join(answered)} "
        f"filled from stored map={','.join(filled) or '-'}")
    if not filled:
        return reply
    return {**reply, "data": {
        **result,
        "cmds": commands + [{"message": "ok", "infoType": int(it), "data": data}
                            for it, data in filled.items()],
        "fastCmds": (result.get("fastCmds") or []) + [int(it) for it in filled]}}


def answer_auto_update_request(taskid, reply):
    """The robot answers 21034 with a 99999 that has no code, which leaves the
    Android app's 21034 pending; code 0 is that app's own default (no update prompt)."""
    AUTO_UPDATE_REQUESTS.remove(taskid)
    log(f"   21034 taskid={taskid} robot answered=99999 sent as 21034 code=0")
    return {**reply, "infoType": 21034, "data": {"code": 0}}


def start_path_reply_test(taskid):
    while len(PATH_REPLY_TESTS) >= 32:
        PATH_REPLY_TESTS.pop(next(iter(PATH_REPLY_TESTS)), None)
    variant = PATH_REPLY_TESTS[taskid] = next(PATH_REPLY_VARIANTS)
    log(f"   path reply test taskid={taskid} variant={variant} requested")
    return variant


def send_path_reply_variant(taskid, params, reply):
    """The iPhone app shows the data of every reply but still times the command out
    after 45 s. Each variant restores one difference from the robot's own reply or
    from the real cloud, so the phone log shows which one the app accepts."""
    variant = PATH_REPLY_TESTS.pop(taskid)
    changes = {}
    if variant in ("string-type", "all"):
        changes["infoType"] = str(reply["infoType"])
    if variant in ("extend", "all"):
        changes["extend"] = {"taskid": taskid, "usid": params.get("usid", [""])[0]}
    header = {}
    if variant in ("robot-header", "all"):
        header = {name: params[name][0] for name in
                  ("infoType", "devType", "usid", "cmd_recv_time", "cmd_resp_time") if name in params}
    data = json.dumps({**reply, **changes}, ensure_ascii=False) if changes else params["data"][0]

    def send():
        log(f"   path reply test taskid={taskid} variant={variant} sent")
        forward(21011, data, event=10, taskid=taskid, header=header)

    if variant in ("delayed", "all"):
        threading.Timer(1, send).start()
    else:
        send()


def drop_expired_replies():
    oldest_kept = time.monotonic() - HELD_REPLY_SECONDS
    while HELD_REPLIES and HELD_REPLIES[0][0] < oldest_kept:
        _, info_type, _, _, taskid, _ = HELD_REPLIES.pop(0)
        log(f"   expired held reply infoType={info_type} taskid={taskid}")


def add_client(conn):
    """Register an app push channel and return the replies held for it."""
    with CLIENTS_LOCK:
        CLIENTS.append(conn)
        drop_expired_replies()
        held = list(HELD_REPLIES)
        HELD_REPLIES.clear()
    return held


def flush_held_replies(held):
    for _, info_type, data_str, event, taskid, create_time in held:
        log(f"   flushing held reply infoType={info_type} taskid={taskid}")
        forward(info_type, data_str, event, taskid, create_time)


def forward(info_type, data_str, event=4, taskid=None, create_time=None, hold=False,
                    header=None):
    """Forward a robot status/event to all connected app push channels,
    wrapped the way the real cloud wraps it (stonegray's captured format)."""
    if not settings.live_config().get("forward_apps", True):
        return
    with CLIENTS_LOCK:
        clients = list(CLIENTS)
        if not clients and hold:
            drop_expired_replies()
            HELD_REPLIES.append((time.monotonic(), info_type, data_str, event, taskid, create_time))
            log(f"   held reply infoType={info_type} taskid={taskid}: no app client")
    if not clients:
        return
    envelope = {
        **(header or {}),
        "createTime": str(create_time or int(time.time())),
        "data": data_str if isinstance(data_str, str) else json.dumps(data_str, ensure_ascii=False),
        "event": event,
        "sn": settings.ROBOT_SN,
        "taskid": str(taskid or int(time.time() * 1000)),
    }
    try:
        pkt, _ = push_protocol.build_packet(envelope, STATE.get("app_pushkey") or "0" * 16,
                                   product_id=60009, encrypt=True)
    except Exception as e:
        log(f"   app-forward build failed: {e}")
        return
    settings.capture("apppush", json.dumps(envelope, ensure_ascii=False).encode())
    dead = []
    for c_ in clients:
        try:
            c_.sendall(pkt)
        except Exception:
            dead.append(c_)
    if dead:
        with CLIENTS_LOCK:
            for c_ in dead:
                if c_ in CLIENTS:
                    CLIENTS.remove(c_)
    log(f"   forwarded infoType={info_type} event={event} taskid={taskid} to {len(clients)} app client(s)")
