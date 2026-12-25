#!/usr/bin/env python3
"""Self-check for replies forwarded to the app: python3 check_app_replies.py"""

import json
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ROBOT_SN="TESTROBOT",
                  CONFIG_FILE="/nonexistent", FAKE_IP="127.0.0.1")
import fakecloud

PUSHKEY = "0123456789abcdef"
FORM = {"content-type": "application/x-www-form-urlencoded"}


class RobotConnection:
    def sendall(self, packet):
        pass


def post(path, **fields):
    status, _, _ = fakecloud.fake_response(
        "POST", path, FORM, urlencode(fields).encode(), fakecloud.cfg())
    assert status == 200


def app_command(taskid, info_type, data=None):
    post("/clean/cmd/send", infoType=info_type, taskid=taskid, data=json.dumps(data or {}))


def robot_reply(taskid, info_type, usid="app", data=None):
    post("/clean/cmd/response", infoType=info_type, taskid=taskid, usid=usid,
         data=json.dumps({"message": "ok", "infoType": info_type, "data": data or {}}))


def connect():
    with socket.create_server(("127.0.0.1", 0)) as server:
        client = socket.create_connection(server.getsockname())
        return client, server.accept()[0]


class AppConnection:
    def __init__(self):
        self.sock, served = connect()
        self.sock.settimeout(3)
        login = b"u:someone@60009"
        self.worker = threading.Thread(
            target=fakecloud.push_local, args=(served, "app", b""), daemon=True)
        self.worker.start()
        self.sock.sendall(b"\x00\x05\x00\x02" + len(login).to_bytes(2, "big") + login)
        assert self.read(4) == b"\x00\x05\x00\x06"
        self.read(int.from_bytes(self.read(2), "big"))

    def read(self, size):
        received = b""
        while len(received) < size:
            chunk = self.sock.recv(size - len(received))
            assert chunk, "connection closed"
            received += chunk
        return received

    def next_message(self):
        assert self.read(4) == b"\x00\x05\x00\x03"
        self.read(int.from_bytes(self.read(2), "big"))
        payload = self.read(int.from_bytes(self.read(4), "big"))[16:]
        return json.loads(fakecloud.aes_decrypt_b64(PUSHKEY, json.loads(payload)["data"]))

    def is_silent(self):
        self.sock.settimeout(0.3)
        try:
            return not self.sock.recv(1)
        except socket.timeout:
            return True
        finally:
            self.sock.settimeout(3)

    def close(self):
        self.sock.close()
        self.worker.join(5)
        assert not fakecloud.APP_PUSH_CLIENTS


fakecloud.STATE.update(pushkey=PUSHKEY, app_pushkey=PUSHKEY)
fakecloud.ROBOT_PUSH["conn"] = RobotConnection()
stored_map = {"mapId": 1, "width": 2, "height": 2, "map": "x" * 9000,
              "chargeHandlePos": [-28, -277], "chargeHandlePhi": 1564}
fakecloud.atomic_json(fakecloud.MAP_FILE, stored_map)

app_command("open", 30000, {"mainCmds": ["21014"], "cmds": [
    {"infoType": "21014"}, {"infoType": "20001"}, {"infoType": "21008"}]})
robot_reply("open", 30000, data={"cmds": [{"infoType": 20001, "data": {}}], "fastCmds": [20001]})
app_command("second", 21015)
robot_reply("second", 21015)
robot_reply("web", 21024, usid="pwa")
post("/clean/dev/event", event="4", taskid="event", data=json.dumps({"infoType": 21009, "data": {}}))

app = AppConnection()
first = app.next_message()
assert (first["taskid"], first["event"]) == ("open", 10)
composite = json.loads(first["data"])["data"]
assert composite["fastCmds"] == [20001, 20002, 21008]
assert [command["infoType"] for command in composite["cmds"]] == [20001, 20002, 21008]
assert composite["cmds"][1]["data"] == stored_map
assert composite["cmds"][2]["data"] == {"pos": [-28, -277], "head": 1564}
assert app.next_message()["taskid"] == "second"
assert app.is_silent()
app_command("live", 21006)
robot_reply("live", 21006)
assert app.next_message()["taskid"] == "live"
app_command("update", 21034)
robot_reply("update", 99999)
update = app.next_message()
assert (update["taskid"], update["event"]) == ("update", 10)
assert json.loads(update["data"]) == {"message": "ok", "infoType": 21034, "data": {"code": 0}}
robot_reply("other", 99999)
assert json.loads(app.next_message()["data"])["infoType"] == 99999
app.close()

fakecloud.HELD_REPLY_SECONDS = 0
app_command("late", 21006)
robot_reply("late", 21006)
app = AppConnection()
assert app.is_silent() and not fakecloud.HELD_REPLIES


def captured(kind):
    return [path.read_bytes() for path in Path(fakecloud.LOGDIR).glob(f"{kind}_*.bin")]


def http_get(path):
    client, served = connect()
    client.settimeout(3)
    client.shutdown(socket.SHUT_WR)
    fakecloud.http_loop(served, "app", f"GET {path} HTTP/1.1\r\nHost: test\r\n\r\n".encode())
    served.close()
    with client, client.makefile("rb") as answer:
        return answer.read().split(b"\r\n\r\n", 1)[1]


http_get("/clean/modelalias.json")
assert not captured("apppush") and not captured("response")
fakecloud.CONFIG_FILE = os.path.join(fakecloud.LOGDIR, "config.json")
fakecloud.atomic_json(fakecloud.CONFIG_FILE, {"debug_capture": True})
app_command("captured", 21006)
robot_reply("captured", 21006)
assert [json.loads(message) for message in captured("apppush")] == [app.next_message()]
model_aliases = http_get("/clean/modelalias.json")
assert len(model_aliases) > 200
assert captured("response") == [b"app GET /clean/modelalias.json 200\n" + model_aliases]


def path_request(taskid):
    _, _, answer = fakecloud.fake_response(
        "POST", "/clean/cmd/send", FORM,
        urlencode({"infoType": "21011", "taskid": taskid, "data": "{}"}).encode(), fakecloud.cfg())
    sent_at = time.monotonic()
    post("/clean/cmd/response", infoType="21011", taskid=taskid, usid="app", devType="3",
         data=json.dumps({"message": "ok", "infoType": 21011, "data": {"posArray": []}}))
    message = app.next_message()
    assert (message["taskid"], message["event"]) == (taskid, 10)
    return json.loads(answer)["data"], message, json.loads(message["data"]), time.monotonic() - sent_at


ENVELOPE = {"createTime", "data", "event", "sn", "taskid"}
HEADER = {"infoType", "devType", "usid"}
PLAIN = {"message": "ok", "infoType": 21011, "data": {"posArray": []}}


def assert_reply(taskid, http_empty=False, header=False, extend=False, info_type=21011, delayed=False):
    answer, message, data, waited = path_request(taskid)
    assert answer == ({} if http_empty else {"taskid": taskid}), taskid
    assert set(message) == ENVELOPE | (HEADER if header else set()), taskid
    extra = {"extend": {"taskid": taskid, "usid": "app"}} if extend else {}
    assert data == {**PLAIN, "infoType": info_type, **extra}, taskid
    assert (waited > 0.9) == delayed, taskid


assert_reply("switched off")
assert not fakecloud.PATH_REPLY_TESTS
fakecloud.atomic_json(fakecloud.CONFIG_FILE, {"path_reply_test": True, "debug_capture": True})
os.utime(fakecloud.CONFIG_FILE, (1, 1))
assert_reply("unchanged")
assert_reply("string type", info_type="21011")
assert_reply("robot header", header=True)
assert_reply("extend", extend=True)
assert_reply("delayed", delayed=True)
assert_reply("empty http data", http_empty=True)
assert_reply("all", http_empty=True, header=True, extend=True, info_type="21011", delayed=True)
app_command("other command", 21006)
robot_reply("other command", 21006)
assert set(app.next_message()) == ENVELOPE
assert not fakecloud.PATH_REPLY_TESTS
fakecloud.LOGDIR = "/nonexistent"
app_command("disk", 21006)
robot_reply("disk", 21006)
assert app.next_message()["taskid"] == "disk"
app.close()
print("OK")
