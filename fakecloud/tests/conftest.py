import copy
import json
import socket
from urllib.parse import urlencode

import pytest

from fakecloud import (
    app_channel,
    cloud_api,
    live_updates,
    push_protocol,
    pwa_api,
    remote_control,
    robot,
    runs,
    settings,
    state,
)

PUSHKEY = "0123456789abcdef"
PWA_TOKEN = "t" * 16
INITIAL_STATE = copy.deepcopy(state.STATE)
INITIAL_CONTROL = copy.deepcopy(remote_control.CONTROL)


@pytest.fixture(autouse=True)
def fresh_server(tmp_path, monkeypatch):
    for name, value in {
        "DATA_DIR": tmp_path, "PUSHKEY_FILE": tmp_path / "pushkey.txt", "STATE_FILE": tmp_path / "state.json",
        "MAP_FILE": tmp_path / "map.json", "MAPS_DIR": tmp_path / "maps",
        "SAVED_MAPS_FILE": tmp_path / "maps.json", "LOGDIR": tmp_path / "logs",
        "CONFIG_FILE": tmp_path / "config.json",
    }.items():
        monkeypatch.setattr(settings, name, str(value))
    for name, value in {"ROBOT_SN": "TESTROBOT", "PWA_TOKEN": PWA_TOKEN, "FAKE_IP": "127.0.0.1",
                        "TAILNET_IP": "", "APP_QID": "77", "HTTP_PORT": 80, "TLS_PORT": 443}.items():
        monkeypatch.setattr(settings, name, value)
    settings.create_directories()
    settings.LIVE_CONFIG.update(mtime=0, cfg={})
    state.STATE.clear()
    state.STATE.update(copy.deepcopy(INITIAL_STATE), pushkey=PUSHKEY, app_pushkey=PUSHKEY)
    remote_control.CONTROL.update(copy.deepcopy(INITIAL_CONTROL))
    runs.PATH_POLL.update(run_state=None, attempts=0)
    robot.CHANNEL["conn"] = None
    for collection in (app_channel.CLIENTS, app_channel.HELD_REPLIES, app_channel.COMPOSITE_REQUESTS,
                       app_channel.AUTO_UPDATE_REQUESTS, app_channel.PATH_REPLY_TESTS,
                       live_updates.SUBSCRIBERS):
        collection.clear()
    yield
    remote_control.close()


@pytest.fixture
def configure(tmp_path):
    def write(**options):
        settings.LIVE_CONFIG["mtime"] = 0
        (tmp_path / "config.json").write_text(json.dumps(options))
    return write


class Channel:
    """A push connection that decrypts the messages the server sends."""

    def __init__(self):
        self.messages = []
        self.broken = False

    def sendall(self, packet):
        if self.broken:
            raise OSError("broken connection")
        ack_length = int.from_bytes(packet[4:6], "big")
        payload = json.loads(packet[6 + ack_length + 20:])
        self.messages.append(json.loads(push_protocol.decrypt_b64(PUSHKEY, payload["data"])))

    def commands(self):
        """(infoType, data) of every message since the last call."""
        commands = []
        for message in self.messages:
            data = message["data"]
            if isinstance(data, str) and data:
                data = json.loads(data)
            commands.append((message["infoType"], data))
        self.messages.clear()
        return commands


@pytest.fixture
def robot_channel():
    channel = robot.CHANNEL["conn"] = Channel()
    return channel


@pytest.fixture
def app():
    channel = Channel()
    app_channel.CLIENTS.append(channel)
    return channel


def cloud(path, method="POST", headers=None, body=None, local_ip="127.0.0.1", **form):
    """Calls a cloud endpoint like the robot or the official app; returns its decoded JSON."""
    headers = {"content-type": "application/x-www-form-urlencoded", **(headers or {})}
    status, _, content = cloud_api.answer(
        method, path, headers, urlencode(form).encode() if body is None else body,
        settings.live_config(), local_ip)
    assert status == 200
    return json.loads(content)


def report(info_type, data, path="/clean/dev/event", **fields):
    return cloud(path, data=json.dumps({"message": "ok", "infoType": info_type, "data": data}), **fields)


class RecordingConnection:
    def __init__(self):
        self.data = b""

    def sendall(self, data):
        self.data += data


def web_raw(method, path, body=b"", headers=None):
    connection = RecordingConnection()
    if headers is None:
        headers = {"authorization": f"Bearer {PWA_TOKEN}"}
    assert pwa_api.handle(connection, method, path, headers, body, "test")
    head, _, content = connection.data.partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode(), content


def web(method, path, body=None, headers=None):
    """Calls the web app API; returns (status, decoded JSON)."""
    status, _, content = web_raw(method, f"/pwa/api/{path}",
                                 b"" if body is None else json.dumps(body).encode(), headers)
    return status, json.loads(content)


@pytest.fixture
def connected_sockets():
    opened = []

    def connect():
        with socket.create_server(("127.0.0.1", 0)) as server:
            client = socket.create_connection(server.getsockname())
            served = server.accept()[0]
        client.settimeout(3)
        opened.extend((client, served))
        return client, served

    yield connect
    for connection in opened:
        connection.close()
