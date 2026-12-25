import contextlib
import json
import socket
import threading
import time

import pytest
from conftest import report, web

from fakecloud import remote_control, robot
from fakecloud.state import STATE


def wait_until(condition, seconds=3):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "nothing happened in time"
        time.sleep(0.02)


class DrivenRobot:
    """Answers 21026 with a UDP endpoint and records what arrives there."""

    def __init__(self):
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.packets, self.commands = [], []
        self.opens = self.replies = True
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                content, sender = self.udp.recvfrom(4096)
            except OSError:
                return
            packet = json.loads(content)
            self.packets.append(packet)
            if self.replies and packet["data"]["ctrlCode"] == 3013:
                position = {"x": len(self.packets), "y": 2, "angle": 1570}
                with contextlib.suppress(OSError):
                    self.udp.sendto(json.dumps(position).encode(), sender)

    def send_command(self, info_type, data, usid="app", taskid=None, raw=False):
        self.commands.append(info_type)
        if info_type == "21026" and self.opens:
            threading.Thread(target=self.report_endpoint, args=(usid,)).start()
        return True

    def report_endpoint(self, usid="pwa"):
        endpoint = {"ip": "127.0.0.1", "port": self.udp.getsockname()[1], "protocol": "udp"}
        report(21026, endpoint, "/clean/cmd/response", taskid="t", usid=usid)

    def speed(self):
        parameters = [packet["data"]["ctrlParams"] for packet in self.packets
                      if packet["data"]["ctrlCode"] == 3013]
        return (parameters[-1]["speedV"], parameters[-1]["speedW"]) if parameters else None

    def closes(self):
        return sum(packet["data"]["ctrlCode"] == 4000 for packet in self.packets)


@pytest.fixture
def driven(monkeypatch):
    driven = DrivenRobot()
    monkeypatch.setattr(robot, "send_command", driven.send_command)
    monkeypatch.setitem(robot.CHANNEL, "conn", object())
    monkeypatch.setattr(remote_control, "START_TIMEOUT", 0.5)
    yield driven
    remote_control.close()
    driven.udp.close()


@pytest.fixture(scope="module", autouse=True)
def watchdog():
    threading.Thread(target=remote_control.watchdog, daemon=True).start()


def drive(action, **fields):
    return web("POST", "remote", {"action": action, **fields})


def start():
    status, answer = drive("start")
    assert status == 202, answer
    return answer["session"]


@pytest.mark.parametrize(("status", "command"), [({"state": 1}, "21017"), ({"mode": "charge"}, "21012")])
def test_start_first_interrupts_what_the_robot_does(driven, status, command):
    STATE["last_status"] = status
    start()
    assert driven.commands == ["21026", command]


def test_a_late_move_does_not_undo_a_release(driven):
    session = start()
    assert drive("move", session=session, x=0, y=1, order=1)[0] == 202
    wait_until(lambda: driven.speed() == (0.3, 0.0))
    wait_until(lambda: (STATE["last_status"] or {}).get("phi") == 1570)
    drive("release", session=session, order=3)
    drive("move", session=session, x=0, y=1, order=2)
    wait_until(lambda: driven.speed() == (0.0, 0.0))
    time.sleep(0.4)
    assert driven.speed() == (0.0, 0.0)


def test_the_robot_halts_when_move_requests_stop(driven, monkeypatch):
    monkeypatch.setattr(remote_control, "MOVE_TIMEOUT", 0.5)
    session = start()
    drive("move", session=session, x=-1, y=0, order=1)
    wait_until(lambda: driven.speed() == (0.0, 1.49))
    wait_until(lambda: driven.speed() == (0.0, 0.0))
    assert drive("move", session=session, x=5, y=-1, order=2)[0] == 202
    wait_until(lambda: driven.speed() == (-0.15, -1.49))


def test_invalid_requests(driven):
    session = start()
    assert drive("move", session=session, x="1", y=0, order=1)[0] == 400
    assert drive("move", session=session, x=1, y=0)[0] == 400
    assert drive("move", x=1, y=0, order=1)[0] == 400
    assert drive("fly", session=session)[0] == 400
    assert drive("move", session="other", x=1, y=0, order=1)[0] == 409


def test_a_silent_robot_is_armed_again_in_the_same_session(driven, monkeypatch):
    monkeypatch.setattr(remote_control, "SILENT_REARM", 0.3)
    session = start()
    driven.replies = False
    wait_until(lambda: driven.commands.count("21026") == 2, seconds=6)
    driven.replies = True
    assert drive("move", session=session, x=1, y=0, order=1)[0] == 202


def test_stop_ends_with_zero_speed_and_the_close_packets(driven):
    session = start()
    drive("move", session=session, x=0, y=1, order=1)
    wait_until(lambda: driven.speed() == (0.3, 0.0))
    assert drive("stop", session=session)[0] == 200
    wait_until(lambda: driven.closes() == 3)
    assert driven.speed() == (0.0, 0.0)
    assert [packet["data"]["ctrlCode"] for packet in driven.packets[-4:]] == [3013, 4000, 4000, 4000]
    packet_ids = [packet["packId"] for packet in driven.packets]
    assert packet_ids == sorted(set(packet_ids))
    assert drive("move", session=session, x=1, y=0, order=2)[0] == 409


def test_an_endpoint_that_comes_too_late_is_closed(driven):
    driven.opens = False
    assert drive("start")[0] == 503
    driven.report_endpoint()
    wait_until(lambda: driven.closes() == 3)


def test_the_official_apps_session_is_left_alone(driven):
    driven.report_endpoint(usid="app")
    time.sleep(0.3)
    assert driven.packets == []


def test_a_robot_that_stays_silent_ends_the_session(driven, monkeypatch):
    monkeypatch.setattr(remote_control, "SILENT_CLOSE", 0.5)
    driven.replies = False
    session = start()
    wait_until(lambda: driven.closes() == 3)
    assert drive("move", session=session, x=1, y=0, order=1)[0] == 409
