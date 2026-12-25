#!/usr/bin/env python3
"""Self-check for the reply to the robot's cleaning report: python3 check_report_reply.py"""

import json
import os
import tempfile

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ROBOT_SN="TESTROBOT",
                  CONFIG_FILE="/nonexistent", FAKE_IP="127.0.0.1")
import fakecloud


def reply_data(filename):
    body = ('--B\r\nContent-Disposition: form-data; name="taskid"\r\n\r\n42\r\n'
            f'--B\r\nContent-Disposition: form-data; name="datafile"{filename}\r\n\r\n'
            '{"infoType":20004}\r\n--B--\r\n').encode()
    status, _, reply = fakecloud.fake_response(
        "POST", "/clean/dev/event", {"content-type": "multipart/form-data; boundary=B"},
        body, fakecloud.cfg())
    assert status == 200
    return json.loads(reply)["data"]


assert reply_data('; filename="SN_7_100_200_35_0.txt"') == {"taskid": "42", "cleanId": "SN-100"}
assert reply_data('; filename="other.txt"') == {"taskid": "42"}
assert reply_data("") == {"taskid": "42"}
print("OK")
