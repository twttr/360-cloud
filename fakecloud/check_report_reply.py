#!/usr/bin/env python3
"""Self-check for the reply to the robot's cleaning report: python3 check_report_reply.py"""

import contextlib
import io
import json
import os
import socket
import tempfile
import threading

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ROBOT_SN="TESTROBOT",
                  CONFIG_FILE="/nonexistent", FAKE_IP="127.0.0.1")
import fakecloud


def upload(filename='; filename="report.txt"', name="datafile"):
    body = ('--B\r\nContent-Disposition: form-data; name="taskid"\r\n\r\n42\r\n'
            f'--B\r\nContent-Disposition: form-data; name="{name}"{filename}\r\n\r\n'
            '{"infoType":20004}\r\n--B--\r\n').encode()
    with socket.create_server(("127.0.0.1", 0)) as server:
        robot = socket.create_connection(server.getsockname(), timeout=3)
        served = server.accept()[0]
    worker = threading.Thread(target=fakecloud.http_loop, args=(served, "robot", b""), daemon=True)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        worker.start()
        robot.sendall(b"POST /clean/dev/event HTTP/1.1\r\nExpect: 100-continue\r\n"
                      b"Content-Type: multipart/form-data; boundary=B\r\n"
                      b"Content-Length: %d\r\n\r\n" % len(body) + body)
        received = b""
        while received.count(b"\r\n\r\n") < 2 or not received.endswith(b"}"):
            received += robot.recv(65536)
        robot.shutdown(socket.SHUT_WR)
        worker.join(3)
    assert not worker.is_alive()
    robot.close()
    _, head, reply = received.split(b"\r\n\r\n")
    assert b"Content-Length: %d\r\n" % len(reply) in head
    return b"Connection: keep-alive" in head, reply, output.getvalue()


CURRENT = b'{"errno": 0, "errmsg": "Succeeded", "data": {"taskid": "42"}}'
COMPACT = b'{"errno":0,"errmsg":"Succeeded","data":{"taskid":"42"}}'

keep_alive, reply, output = upload()
assert (keep_alive, reply) == (False, CURRENT) and "report reply test" not in output

fakecloud.CONFIG_FILE = os.path.join(os.environ["DATA_DIR"], "config.json")
fakecloud.atomic_json(fakecloud.CONFIG_FILE, {"report_reply_test": True})
os.utime(fakecloud.CONFIG_FILE, (1, 1))
previous = None
for variant, expected in (
        ("unchanged", (False, CURRENT)),
        ("empty-data", (False, json.dumps({**json.loads(CURRENT), "data": {}}).encode())),
        ("compact-json", (False, COMPACT)),
        ("keep-alive", (True, CURRENT)),
        ("all", (True, b'{"errno":0,"errmsg":"Succeeded","data":{}}')),
        ("unchanged", (False, CURRENT))):
    keep_alive, reply, output = upload()
    assert (keep_alive, reply) == expected, variant
    assert f"report.txt variant={variant} sent" in output
    assert (f"repeated after variant={previous}" in output) == (previous is not None)
    previous = variant

assert "repeated" not in upload('; filename="next.txt"')[2]
keep_alive, reply, output = upload("", name="other")
assert (keep_alive, reply) == (False, CURRENT) and "report reply test" not in output
print("OK")
