"""The state shown in the web app and its live subscribers."""

import contextlib
import queue
import threading
import time

from . import quiet_hours, robot, runs, settings
from .state import STATE

SUBSCRIBERS = []
SUBSCRIBERS_LOCK = threading.Lock()


@contextlib.contextmanager
def subscription():
    subscriber = queue.Queue(maxsize=16)
    with SUBSCRIBERS_LOCK:
        SUBSCRIBERS.append(subscriber)
    try:
        yield subscriber
    finally:
        with SUBSCRIBERS_LOCK:
            SUBSCRIBERS.remove(subscriber)


def snapshot():
    return {
        "online": robot.is_online(),
        "robot": {
            "sn": settings.ROBOT_SN,
            "model": "360 S7",
            "version": STATE.get("version"),
        },
        "status": STATE.get("last_status") or {},
        "track": runs.run_points(STATE.get("track") or {}),
        "consumables": STATE.get("material_status") or {},
        "updatedAt": STATE.get("last_status_at"),
        "mapUpdatedAt": STATE.get("map_updated_at"),
        "savedMapsUpdatedAt": STATE.get("saved_maps_updated_at"),
        "historyUpdatedAt": STATE.get("history_updated_at"),
        "schedulesUpdatedAt": STATE.get("schedules_updated_at"),
        "quietHours": quiet_hours.view(),
        "serverTime": int(time.time() * 1000),
    }


def publish():
    event = snapshot()
    with SUBSCRIBERS_LOCK:
        subscribers = list(SUBSCRIBERS)
    for subscriber in subscribers:
        try:
            subscriber.put_nowait(event)
        except queue.Full:
            try:
                subscriber.get_nowait()
                subscriber.put_nowait(event)
            except (queue.Empty, queue.Full):
                pass
