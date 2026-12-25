import json
import time
from pathlib import Path

import pytest
from conftest import cloud, report
from robot_maps import robot_map

from fakecloud import app_channel, map_store, settings


def send(taskid, info_type, data=None):
    return cloud("/clean/cmd/send", infoType=info_type, taskid=taskid, data=json.dumps(data or {}))


def reply(taskid, info_type, usid="app", data=None, **fields):
    report(info_type, data or {}, "/clean/cmd/response", infoType=info_type, taskid=taskid, usid=usid, **fields)


def test_command_needs_a_connected_robot():
    assert send("a", 21005)["errno"] == 212


def test_command_carries_the_app_session(robot_channel):
    cloud("/clean/cmd/send", infoType="21005", taskid="a", data='{"mode":"x"}',
          headers={"cookie": "q=1; sid=SESSION"})
    assert robot_channel.messages == [{"data": '{"mode":"x"}', "extend": {"taskid": "a", "usid": "SESSION"},
                                       "infoType": "21005", "sn": "TESTROBOT"}]


def test_replies_are_forwarded_with_their_event(robot_channel, app):
    reply("a", 21006, createtime="55")
    report(21009, {}, taskid="b")
    assert [(m["taskid"], m["event"]) for m in app.messages] == [("a", 10), ("b", 4)]
    assert app.messages[0]["createTime"] == "55"


def test_replies_wait_for_the_app_except_those_for_the_web_app(robot_channel):
    reply("mine", 21015)
    reply("web", 21024, usid="pwa")
    report(21009, {}, taskid="event")
    assert [held[4] for held in app_channel.add_client(object())] == ["mine"]


def test_old_held_replies_are_dropped(robot_channel, monkeypatch):
    monkeypatch.setattr(app_channel, "HELD_REPLY_SECONDS", 0)
    reply("late", 21006)
    assert app_channel.add_client(object()) == []


def test_broken_app_connection_is_forgotten(app):
    app.broken = True
    reply("a", 21006)
    assert app_channel.CLIENTS == []


def test_combined_reply_is_completed_from_the_stored_map(robot_channel, app):
    map_store.store_map(robot_map())
    send("open", 30000, {"cmds": [{"infoType": "21014"}, {"infoType": "20001"}, {"infoType": "21008"}]})
    reply("open", 30000, data={"cmds": [{"infoType": 20001, "data": {}}], "fastCmds": [20001]})
    result = json.loads(app.messages[0]["data"])["data"]
    assert result["fastCmds"] == [20001, 20002, 21008]
    assert [command["infoType"] for command in result["cmds"]] == [20001, 20002, 21008]
    assert result["cmds"][1]["data"] == robot_map()
    assert result["cmds"][2]["data"] == {"pos": [-28, -277], "head": 1564}


def test_auto_update_reply_gets_its_own_type(robot_channel, app):
    send("update", 21034)
    reply("update", 99999)
    reply("other", 99999)
    assert [json.loads(message["data"])["infoType"] for message in app.messages] == [21034, 99999]
    assert json.loads(app.messages[0]["data"])["data"] == {"code": 0}


def test_forwarding_can_be_switched_off(app, configure):
    configure(forward_apps=False)
    reply("a", 21006)
    assert app.messages == []


def test_capture_saves_messages_only_while_switched_on(app, configure, monkeypatch):
    def captured():
        return [json.loads(path.read_bytes()) for path in Path(settings.LOGDIR).glob("apppush_*.bin")]

    reply("a", 21006)
    assert captured() == []
    configure(debug_capture=True)
    reply("b", 21006)
    assert captured() == [app.messages[-1]]
    monkeypatch.setattr(settings, "LOGDIR", "/nonexistent")
    reply("disk is gone", 21006)
    assert app.messages[-1]["taskid"] == "disk is gone"


ENVELOPE = {"createTime", "data", "event", "sn", "taskid"}


@pytest.mark.parametrize("variant", ["unchanged", "string-type", "robot-header", "extend", "delayed",
                                     "empty-http-data", "all"])
def test_path_reply_variants(variant, robot_channel, app, configure, monkeypatch):
    monkeypatch.setattr(app_channel, "PATH_REPLY_VARIANTS", iter([variant]))
    configure(path_reply_test=True)
    changed = {variant} if variant != "all" else {"string-type", "robot-header", "extend", "delayed",
                                                  "empty-http-data"}
    assert send("t", 21011)["data"] == ({} if "empty-http-data" in changed else {"taskid": "t"})
    reply("t", 21011, data={"posArray": []}, devType="3")
    if "delayed" in changed:
        assert app.messages == []
        time.sleep(1.2)
    message, = app.messages
    header = {"infoType", "devType", "usid"} if "robot-header" in changed else set()
    assert set(message) == ENVELOPE | header
    data = json.loads(message["data"])
    assert data["infoType"] == ("21011" if "string-type" in changed else 21011)
    assert data.get("extend") == ({"taskid": "t", "usid": "app"} if "extend" in changed else None)
    assert not app_channel.PATH_REPLY_TESTS
