"""Manual driving: streams the wanted speed to the robot over UDP."""

import ipaddress
import json
import secrets
import socket
import threading
import time

from . import live_updates, robot
from .logs import log
from .state import STATE
from .validation import is_integer, is_number

MAX_FORWARD, MAX_BACKWARD, MAX_TURN = 0.3, 0.15, 1.49    # as in the official app
CONTROL = {"session": None, "udp": None, "ready": None, "packet_id": 0, "order": 0,
           "moving": False, "last_move": 0.0, "last_request": 0.0}
START_TIMEOUT = 5.0    # robot must report its UDP endpoint
MOVE_TIMEOUT = 1.0     # the PWA repeats a held direction every 0.45 s
SILENT_REARM = 2.0
SILENT_CLOSE = 10.0
IDLE_CLOSE = 300.0
LOCK = threading.Lock()


def update_position(data):
    if not isinstance(data, dict):
        return
    x, y = data.get("x"), data.get("y")
    if any(not is_number(value) for value in (x, y)):
        return
    status = dict(STATE.get("last_status") or {})
    status["pos"] = [x, y]
    angle = data.get("angle")
    if is_number(angle):
        status["phi"] = angle
    STATE["last_status"] = status
    STATE["remote_position"] = {"pos": [x, y], "phi": status.get("phi")}
    STATE["last_status_at"] = int(time.time() * 1000)


def joystick_speed(x, y):
    """Joystick position (right and up are positive, -1..1) to (speedV, speedW)."""
    if any(not is_number(value) for value in (x, y)):
        raise ValueError("Joystick position must be two numbers")
    x, y = max(-1.0, min(1.0, x)), max(-1.0, min(1.0, y))
    return y * (MAX_FORWARD if y > 0 else MAX_BACKWARD), -x * MAX_TURN


def next_packet_id():
    with LOCK:
        CONTROL["packet_id"] += 1
        return CONTROL["packet_id"]


def send_speed(control, speed_v, speed_w):
    control["socket"].sendto(
        (f'{{"infoType":21020,"data":{{"ctrlCode":3013,"ctrlParams":'
         f'{{"speedV":{speed_v:f},"speedW":{speed_w:f}}}}},"packId":{next_packet_id()}}}').encode(),
        control["endpoint"])


def receive_position(control):
    """Take the newest reply, so that late ones do not pile up as position lag."""
    try:
        packet = control["socket"].recv(4096)
        while True:
            try:
                packet = control["socket"].recv(4096, socket.MSG_DONTWAIT)
            except (BlockingIOError, TimeoutError):
                break
        response = json.loads(packet.decode())
    except (TimeoutError, ValueError):
        return
    if not isinstance(response, dict):
        return
    control["last_reply"] = time.monotonic()
    if not control["reply_logged"]:
        log(f"   PWA remote UDP reply: {json.dumps(response, ensure_ascii=False)}")
        control["reply_logged"] = True
    update_position(response)
    live_updates.publish()


def leave_remote_mode(control):
    """Without the 4000 packets the robot stays in remote mode and ignores other commands."""
    try:
        send_speed(control, 0.0, 0.0)
        for _ in range(3):
            control["socket"].sendto(
                b'{"infoType":21020,"data":{"ctrlCode":4000},"packId":%d}' % next_packet_id(),
                control["endpoint"])
        return True
    except OSError as error:
        log(f"   PWA remote UDP close failed: {error}")
        return False
    finally:
        control["socket"].close()


def worker(control, session):
    """Own the socket: stream the wanted speed like the official app, then leave remote mode."""
    logged_speed, logged_at = (0.0, 0.0), 0.0
    while not control["stop_event"].is_set():
        started = time.monotonic()
        try:
            send_speed(control, *control["speed"])
            receive_position(control)
        except OSError as error:
            log(f"   PWA remote UDP error: {error}")
        now = time.monotonic()
        silent = now - control["last_reply"]
        if control["speed"] != logged_speed and now - logged_at >= 0.5:
            position = STATE.get("remote_position") or {}
            logged_speed, logged_at = control["speed"], now
            log(f"   PWA remote speed={logged_speed} pos={position.get('pos')} phi={position.get('phi')}"
                f" reply_age={silent:.1f}s")
        if silent > SILENT_CLOSE:
            log("   PWA remote UDP silent; closing the session")
            close(session, wait=False)
            break
        if silent > SILENT_REARM and now - control["last_arm"] > 3.0:
            control["last_arm"] = now
            log("   PWA remote UDP silent; arming remote mode again")
            robot.send_command("21026", "", usid="pwa", taskid=secrets.token_hex(8), raw=True)
        control["stop_event"].wait(max(0.0, 0.2 - (time.monotonic() - started)))
    control["closed"] = leave_remote_mode(control)


def configure_endpoint(data):
    if not isinstance(data, dict) or str(data.get("protocol", "")).lower() != "udp":
        return False
    try:
        address = ipaddress.ip_address(data.get("ip", ""))
        port = data.get("port")
        if not is_integer(port) or not 1 <= port <= 65535:
            raise ValueError("invalid UDP port")
        sock = socket.socket(socket.AF_INET if address.version == 4 else socket.AF_INET6,
                             socket.SOCK_DGRAM)
        sock.settimeout(0.2)
    except (ValueError, OSError) as error:
        log(f"   PWA remote endpoint rejected: {error}")
        return False
    now = time.monotonic()
    control = {"socket": sock, "endpoint": (str(address), port), "speed": (0.0, 0.0),
               "last_reply": now, "last_arm": now, "reply_logged": False, "closed": False,
               "stop_event": threading.Event()}
    with LOCK:
        session = CONTROL["session"]
        current = CONTROL["udp"]
        if session and current:
            current["endpoint"] = control["endpoint"]
        elif session:
            control["thread"] = threading.Thread(target=worker,
                                                 args=(control, session), daemon=True)
            CONTROL["udp"] = control
            control["thread"].start()
            CONTROL["ready"].set()
    if not session:
        log("   PWA remote endpoint arrived after the session ended; leaving remote mode")
        leave_remote_mode(control)
        return False
    if current:
        sock.close()
        return True
    log(f"   PWA remote UDP endpoint {address}:{port}")
    return True


def open_session():
    """Starts a session; the event is set once the robot has reported its UDP endpoint."""
    close()
    STATE.pop("remote_position", None)
    session, ready = secrets.token_hex(16), threading.Event()
    with LOCK:
        CONTROL.update({"session": session, "udp": None, "ready": ready, "order": 0,
                        "moving": False, "last_request": time.monotonic()})
    return session, ready


def set_speed(session, order, speed, moving):
    with LOCK:
        current, control = CONTROL["session"], CONTROL["udp"]
        if not current or not control or not secrets.compare_digest(current, session):
            return False
        # requests travel on parallel connections: a late "move" must not undo a "release"
        if order > CONTROL["order"]:
            now = time.monotonic()
            CONTROL.update({"order": order, "moving": moving, "last_move": now, "last_request": now})
            control["speed"] = speed
    return True


def driven_position():
    """The position from the driving channel, newer than the one in the robot's status."""
    with LOCK:
        return STATE.get("remote_position") if CONTROL["session"] else None


def close(expected_session=None, wait=True):
    with LOCK:
        session = CONTROL["session"]
        if expected_session is not None and (
                not session or not secrets.compare_digest(session, expected_session)):
            return False
        if not session:
            return True
        control = CONTROL["udp"]
        CONTROL.update({"session": None, "moving": False, "udp": None})
        remote_position = STATE.pop("remote_position", None)
        if remote_position:
            status = dict(STATE.get("last_status") or {})
            status.update(remote_position)
            STATE["last_status"] = status
    if not control:
        return True
    control["speed"] = (0.0, 0.0)
    control["stop_event"].set()
    if not wait:
        return True
    control["thread"].join(2.0)
    return control["closed"]


def watchdog():
    while True:
        now = time.monotonic()
        with LOCK:
            session = CONTROL["session"]
            control = CONTROL["udp"]
            if (session and control and CONTROL["moving"]
                    and now - CONTROL["last_move"] > MOVE_TIMEOUT):
                log("   PWA remote control heartbeat expired; stopping movement")
                CONTROL["moving"] = False
                control["speed"] = (0.0, 0.0)
            idle = session and now - CONTROL["last_request"] > IDLE_CLOSE
        if idle:
            log("   PWA remote control idle; closing the session")
            close(session)
        time.sleep(0.2)
