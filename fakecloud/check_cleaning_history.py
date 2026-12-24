#!/usr/bin/env python3
"""Self-check for cleaning history: python3 check_cleaning_history.py"""

import json
import os
import tempfile
from urllib.parse import urlencode

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ROBOT_SN="TESTROBOT",
                  CONFIG_FILE="/nonexistent", FAKE_IP="127.0.0.1")
import fakecloud

FORM = {"content-type": "application/x-www-form-urlencoded"}
START = 1_800_000_000


def report(path, info_type, data, **fields):
    body = urlencode({"infoType": info_type, "data": json.dumps(
        {"infoType": info_type, "data": data}), **fields}).encode()
    assert fakecloud.fake_response("POST", path, FORM, body, fakecloud.cfg())[0] == 200


def status(mode, clean_time, area, position, started=START, clean_id="run"):
    report("/clean/dev/event", 20001, {
        "cleanId": clean_id, "mode": mode, "lastSubMode": "smart", "cleanTime": clean_time,
        "cleanArea": area, "pos": position, "timeStamp": started + clean_time})


def history():
    return fakecloud.STATE.get("history", [])


status("smart", 10, 1, [0, 0])
status("smart", 600, 10, [500, 0])
assert not history()
status("charge", 620, 11, [0, 0])
assert [(run["cleanTime"], run["cleanArea"]) for run in history()] == [(620, 11)]
assert history()[0]["endedAt"] == (START + 620) * 1000
status("charge", 620, 11, [1, 0])
assert len(history()) == 1

status("smart", 900, 15, [900, 0])
status("charge", 950, 16, [0, 0])
assert [run["cleanTime"] for run in history()] == [950]

status("smart", 3, 0, [10, 0], START + 5000)
assert [run["cleanTime"] for run in history()] == [950]
assert history()[0]["endedAt"] == (START + 950) * 1000
status("charge", 3, 0, [0, 0], START + 5000)
status("smart", 1, 0, [10, 0], START + 9000)
assert len(history()) == 1

status("smart", 300, 5, [20, 0], START + 9000)
status("smart", 1, 0, [30, 0], START + 20000, clean_id="next")
assert [run["cleanTime"] for run in history()] == [950, 300]

SENT = []
FORWARDED = []
PATH = [[step, 7] for step in range(3000)]
fakecloud.ROBOT_PUSH["conn"] = object()
fakecloud.send_robot_command = lambda info_type, data, usid: SENT.append((info_type, data["startPos"], usid))
fakecloud.forward_to_apps = lambda info_type, *args, **kwargs: FORWARDED.append(info_type)


def request():
    SENT.clear()
    fakecloud.request_path()
    return SENT[0][1] if SENT else None


def answer(path_id, start, points, total, usid="pwa"):
    report("/clean/cmd/response", 21011, {
        "pathID": path_id, "startPos": start, "pointCounts": len(points),
        "totalPoints": total, "posArray": points}, usid=usid, taskid="t")


def shown():
    return fakecloud.pwa_snapshot()["track"]


status("smart", 20, 1, [40, 0], START + 20000, clean_id="next")
status("smart", 40, 1, [50, 0], START + 20000, clean_id="next")
assert request() == 0 and SENT == [("21011", 0, "pwa")]
answer(1, 0, PATH[:2048], 2500)
assert shown() == PATH[:2048] and request() == 2048
answer(1, 0, PATH[:100], 2500, usid="app")
assert FORWARDED[-1] == 21011 and shown() == PATH[:2048]
answer(1, 2048, [["bad", 0]], 2500)
answer(1, 2048, PATH[2048:2500], 2500)
assert shown() == PATH[:2500]
FORWARDED.clear()
status("charge", 900, 20, [0, 0], START + 20000, clean_id="next")
answer(1, 2500, PATH[2500:], 3000)
assert 21011 not in FORWARDED
assert history()[-1]["cleanTime"] == 900 and history()[-1]["track"] == PATH
assert request() is None
answer(9, 0, [[1, 1]], 1)
assert shown() == PATH and history()[-1]["track"] == PATH

status("smart", 70, 1, [60, 0], START + 30000, clean_id="third")
answer(1, 0, PATH[:2048], 3000)
assert shown() == [[60, 0]]
assert [request() for _ in range(8)] == [0] * 6 + [None] * 2
answer(2, 5, PATH[5:9], 9)
answer(2, 0, PATH[:9], 9)
assert shown() == PATH[:9]
answer(2, 0, PATH[:4], 4)
assert shown() == PATH[:4]
status("charge", 80, 2, [0, 0], START + 30000, clean_id="third")
answer(2, 4, PATH[4:9], 9)
assert history()[-1]["track"] == PATH[:9] and request() is None
print("OK")
