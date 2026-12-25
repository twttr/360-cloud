import json
import socket
import threading
import time

import pytest
from conftest import PUSHKEY

from fakecloud import app_channel, http_server, push_protocol, push_server, robot, server


class Client:
    def __init__(self, connection):
        self.connection = connection

    def send(self, data):
        self.connection.sendall(data)

    def read(self, size):
        received = b""
        while len(received) < size:
            chunk = self.connection.recv(size - len(received))
            assert chunk, "the server closed the connection"
            received += chunk
        return received

    def is_closed(self):
        return self.connection.recv(1) == b""

    def frame(self):
        head = self.read(4)
        assert head[:2] == b"\x00\x05"
        return head[3], self.read(int.from_bytes(self.read(2), "big"))

    def log_in(self, user):
        login = f"u:{user}\nv:1".encode()
        self.send(b"\x00\x05\x00\x02" + len(login).to_bytes(2, "big") + login)
        return self.frame()

    def answer(self):
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            head += self.read(1)
        headers = dict(line.split(": ", 1) for line in head.decode().strip().split("\r\n")[1:])
        return int(head.split()[1]), headers, self.read(int(headers.get("Content-Length", 0)))


@pytest.fixture
def connect(connected_sockets):
    def start(serve):
        client, served = connected_sockets()

        def run():
            serve(served, "test", b"")
            served.close()

        threading.Thread(target=run, daemon=True).start()
        return Client(client)
    return start


@pytest.fixture
def push(connect):
    return lambda: connect(push_server.serve)


@pytest.fixture
def http(connect):
    return connect(http_server.serve)


def wait_until(condition):
    deadline = time.monotonic() + 3
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_ping_is_answered(push):
    client = push()
    client.send(b"\x00\x05\x00\x00")
    assert client.read(4) == b"\x00\x05\x00\x01"


def test_robot_login_opens_the_command_channel(push):
    client = push()
    assert client.log_in("TESTROBOT@60008") == (6, b"id:60008\nr:0")
    wait_until(robot.is_online)
    assert robot.send_command("21005", {"mode": "smartClean"})
    frame_type, ack = client.frame()
    assert frame_type == 3 and ack.startswith(b"ack:")
    rest = client.read(int.from_bytes(client.read(4), "big"))
    message = json.loads(push_protocol.decrypt_b64(PUSHKEY, json.loads(rest[16:])["data"]))
    assert message["infoType"] == "21005"
    client.send(b"\x00\x05\x00\x04" + len(ack).to_bytes(2, "big") + ack + b"\x00\x05\x00\x00")
    assert client.read(4) == b"\x00\x05\x00\x01"
    client.connection.close()
    wait_until(lambda: not robot.is_online())


def test_a_reconnected_robot_keeps_its_channel_when_the_old_connection_ends(push):
    old, new = push(), push()
    old.log_in("TESTROBOT@60008")
    wait_until(robot.is_online)
    first = robot.CHANNEL["conn"]
    new.log_in("TESTROBOT@60008")
    wait_until(lambda: robot.CHANNEL["conn"] is not first)
    old.connection.close()
    time.sleep(0.2)
    assert robot.is_online()


def test_app_login_and_disconnect(push):
    client = push()
    assert client.log_in("someone@60009") == (6, b"id:60009\nr:0")
    wait_until(lambda: len(app_channel.CLIENTS) == 1)
    assert not robot.is_online()
    client.connection.close()
    wait_until(lambda: not app_channel.CLIENTS)


def test_data_that_arrives_in_pieces_is_acknowledged(push):
    client = push()
    packet, number = push_protocol.build_packet({"infoType": 1}, PUSHKEY)
    for part in (packet[:3], packet[3:40], packet[40:]):
        client.send(part)
        time.sleep(0.05)
    assert client.frame() == (4, f"ack:{number}".encode())


@pytest.mark.parametrize("junk", [b"junk", b"\x00\x05\x00\x63\x00\x00"])
def test_foreign_data_closes_the_connection(push, junk):
    client = push()
    client.send(junk)
    assert client.is_closed()


def test_requests_share_a_connection(http):
    http.send(b"GET /list/get HTTP/1.1\r\nHost: x\r\n\r\nPOST /clean/dev/sync HTTP/1.1\r\n"
              b"Content-Length: 9\r\n\r\nversi")
    assert http.answer()[2].startswith(b"127.0.0.1:443")
    http.send(b"on=2")
    status, headers, content = http.answer()
    assert status == 200 and headers["Connection"] == "keep-alive"
    assert json.loads(content)["errno"] == 0


def test_uploads_get_a_go_ahead_and_a_closed_connection(http):
    http.send(b"POST /clean/dev/event HTTP/1.1\r\nContent-Type: multipart/form-data; boundary=B\r\n"
              b"Content-Length: 5\r\nExpect: 100-continue\r\n\r\n")
    assert http.read(25) == b"HTTP/1.1 100 Continue\r\n\r\n"
    http.send(b"--B--")
    status, headers, _ = http.answer()
    assert status == 200 and headers["Connection"] == "close"
    assert http.is_closed()


def test_a_malformed_request_closes_the_connection(http):
    http.send(b"nonsense\r\n\r\n")
    assert http.is_closed()


@pytest.fixture
def port():
    listener = server.Mux(0)
    threading.Thread(target=listener.serve, daemon=True).start()
    yield listener.sock.getsockname()[1]
    listener.sock.close()


def test_one_port_serves_both_protocols(port):
    for data, expected in ((b"\x00\x05\x00\x00", b"\x00\x05\x00\x01"),
                           (b"GET /list/get HTTP/1.1\r\n\r\n", b"HTTP/1.1 200 OK")):
        with socket.create_connection(("127.0.0.1", port), timeout=3) as connection:
            connection.sendall(data)
            assert Client(connection).read(len(expected)) == expected
