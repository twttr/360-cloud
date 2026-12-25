"""The command channel to the robot."""

import json
import secrets
import threading

from . import push_protocol, settings
from .logs import log
from .state import STATE

CHANNEL = {"conn": None, "lock": threading.Lock(), "seq": {"seq": push_protocol.FIRST_SEQUENCE}}


def is_online():
    return CHANNEL["conn"] is not None


def send_command(info_type, data, usid="app", taskid=None, raw=False):
    """Push a command to the robot NOW (its push channel must be connected).
    Returns True if sent."""
    conn = CHANNEL.get("conn")
    if not conn or not STATE.get("pushkey"):
        return False
    inner = {
        "data": data if raw or isinstance(data, str) else json.dumps(data, ensure_ascii=False),
        "extend": {"taskid": taskid or secrets.token_hex(8), "usid": usid},
        "infoType": str(info_type),
        "sn": settings.ROBOT_SN,
    }
    try:
        pkt, ack_nr = push_protocol.build_packet(inner, STATE["pushkey"],
                                                 seq_state=CHANNEL["seq"])
        with CHANNEL["lock"]:
            conn.sendall(pkt)
        log(f"   !!! robot command sent via push: infoType={info_type} ack={ack_nr}")
        return True
    except Exception as e:
        log(f"   robot command failed: {e!r}")
        return False
