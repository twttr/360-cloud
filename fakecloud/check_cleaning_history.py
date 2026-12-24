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
print("OK")
