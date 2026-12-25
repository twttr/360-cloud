#!/usr/bin/env python3
"""Self-check for manual driving against a fake robot: python3 check_remote_control.py"""

import json
import os
import socket
import tempfile
import threading
import time
from urllib.parse import urlencode

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ROBOT_SN="TESTROBOT", PWA_TOKEN="t" * 16,
                  CONFIG_FILE="/nonexistent", FAKE_IP="127.0.0.1")
import fakecloud


class Robot:
    """Answers 21026 with a UDP endpoint and records what arrives there."""

    def __init__(self):
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.packets, self.commands = [], []
        self.opens = self.replies = True
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            packet, sender = self.udp.recvfrom(4096)
            packet = json.loads(packet)
            self.packets.append(packet)
            if self.replies and packet["data"]["ctrlCode"] == 3013:
                self.udp.sendto(json.dumps({"message": "OK", "infoType": 21020, "x": len(self.packets),
                                            "y": 2, "angle": 1570}).encode(), sender)

    def command(self, info_type, data, usid="app", taskid=None, raw=False):
        self.commands.append(str(info_type))
        if str(info_type) == "21026" and self.opens:
            threading.Thread(target=self.report_endpoint, args=(usid,)).start()
        return True

    def report_endpoint(self, usid="pwa"):
        endpoint = {"ip": "127.0.0.1", "port": self.udp.getsockname()[1], "protocol": "udp"}
        fakecloud.fake_response("POST", "/clean/cmd/response",
                                {"content-type": "application/x-www-form-urlencoded"},
                                urlencode({"infoType": "21026", "taskid": "t", "usid": usid, "data": json.dumps(
                                    {"infoType": 21026, "data": endpoint})}).encode(), fakecloud.cfg())

    def speeds(self):
        return [(p["data"]["ctrlParams"]["speedV"], p["data"]["ctrlParams"]["speedW"])
                for p in self.packets if p["data"]["ctrlCode"] == 3013]

    def closes(self):
        return sum(p["data"]["ctrlCode"] == 4000 for p in self.packets)


class Response:
    def sendall(self, data):
        self.data = data


def remote(**request):
    response = Response()
    fakecloud.pwa_handle_http(response, "POST", "/pwa/api/remote", {"authorization": "Bearer " + "t" * 16},
                              json.dumps(request).encode(), "test")
    head, body = response.data.split(b"\r\n\r\n", 1)
    return int(head.split()[1]), json.loads(body)


robot = Robot()
fakecloud.send_robot_command = robot.command
fakecloud.ROBOT_PUSH["conn"] = object()
fakecloud.REMOTE_START_TIMEOUT = 0.5
fakecloud.REMOTE_SILENT_REARM = 0.6
fakecloud.REMOTE_SILENT_CLOSE = 5.0
threading.Thread(target=fakecloud.remote_control_watchdog, daemon=True).start()

# driving, and a release that a slower "move" cannot undo
fakecloud.STATE["last_status"] = {"state": 1}
status, answer = remote(action="start")
assert status == 202 and robot.commands == ["21026", "21017"], (status, answer, robot.commands)
session = answer["session"]
assert remote(action="move", session=session, x=0, y=1, order=1)[0] == 202
time.sleep(0.5)
assert robot.speeds()[-1] == (0.3, 0.0)
assert fakecloud.STATE["last_status"]["phi"] == 1570
remote(action="release", session=session, order=3)
remote(action="move", session=session, x=0, y=1, order=2)
time.sleep(0.5)
assert robot.speeds()[-1] == (0.0, 0.0)

# a held direction whose requests stop arriving: the robot halts, the session survives
remote(action="move", session=session, x=-1, y=0, order=4)
time.sleep(1.8)
assert robot.speeds()[-1] == (0.0, 0.0)
assert remote(action="move", session=session, x=-1, y=0, order=5)[0] == 202
time.sleep(0.4)
assert robot.speeds()[-1] == (0.0, 1.49)

assert remote(action="move", session=session, x=5, y=-1, order=6)[0] == 202
time.sleep(0.4)
assert robot.speeds()[-1] == (-0.15, -1.49)
assert remote(action="move", session=session, x="1", y=0, order=7)[0] == 400

# lost UDP replies: armed again, no 21037, same session
robot.replies = False
time.sleep(2)
assert robot.commands.count("21026") == 2 and "21037" not in robot.commands, robot.commands
robot.replies = True
assert remote(action="move", session=session, x=1, y=0, order=8)[0] == 202

# stop while moving: zero speed, then the close packets, then nothing
assert remote(action="stop", session=session)[0] == 200
time.sleep(0.5)
assert robot.speeds()[-1] == (0.0, 0.0) and robot.closes() == 3
assert [p["data"]["ctrlCode"] for p in robot.packets[-4:]] == [3013, 4000, 4000, 4000]
assert [p["packId"] for p in robot.packets] == sorted({p["packId"] for p in robot.packets})
assert remote(action="move", session=session, x=-1, y=0, order=7)[0] == 409

# endpoint reported after the session ended: the robot is taken out of remote mode
robot.opens = False
assert remote(action="start")[0] == 503
robot.report_endpoint()
time.sleep(0.2)
assert robot.closes() == 6
# but a session of the official app is left alone
robot.report_endpoint(usid="app")
time.sleep(0.2)
assert robot.closes() == 6

# a robot that stays silent ends the session, still with the close packets
robot.opens, robot.replies = True, False
fakecloud.REMOTE_SILENT_CLOSE = 1.0
session = remote(action="start")[1]["session"]
time.sleep(2)
assert robot.closes() == 9
assert remote(action="move", session=session, x=-1, y=0, order=1)[0] == 409
print("OK")
