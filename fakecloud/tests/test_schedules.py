import datetime

import pytest
from conftest import web
from robot_maps import robot_map

from fakecloud import map_store, scheduler
from fakecloud.state import STATE

MONDAY = datetime.datetime(2026, 12, 21, 8, 30)
SCHEDULE = {"name": " Morning ", "time": "08:30", "days": [2, 0], "target": {"type": "all"}}


def add(**changes):
    return web("POST", "schedules", {**SCHEDULE, **changes})


def test_add_change_and_delete():
    status, schedule = add()
    assert status == 201
    assert (schedule["name"], schedule["days"], schedule["enabled"]) == ("Morning", [0, 2], True)
    path = "schedule?id=" + schedule["id"]
    assert web("PUT", path, {"enabled": False})[0] == 200
    assert web("GET", "schedules")[1]["schedules"][0]["enabled"] is False
    assert web("DELETE", path)[0] == 200
    assert web("DELETE", path)[0] == 404
    assert web("PUT", path, {"enabled": True})[0] == 404


@pytest.mark.parametrize("change", [
    {"time": "24:00"}, {"time": 5}, {"days": []}, {"days": [7]}, {"days": [1, 1]}, {"days": [True]},
    {"name": 5}, {"enabled": 1}, {"target": None}, {"target": {"type": "attic"}},
    {"target": {"type": "all", "repeats": 3}}, {"target": {"type": "zone", "zones": []}}])
def test_invalid_schedules_are_rejected(change):
    assert add(**change)[0] == 400
    assert not STATE.get("schedules")


def test_a_schedule_is_due_once_in_its_minute():
    add()
    assert scheduler.take_due(MONDAY + datetime.timedelta(days=1)) == []
    assert scheduler.take_due(MONDAY + datetime.timedelta(minutes=1)) == []
    assert len(scheduler.take_due(MONDAY)) == 1
    assert scheduler.take_due(MONDAY + datetime.timedelta(seconds=15)) == []
    assert len(scheduler.take_due(MONDAY + datetime.timedelta(days=7))) == 1


def test_a_disabled_schedule_does_not_run():
    add(enabled=False)
    assert scheduler.take_due(MONDAY) == []


def run_now():
    for schedule in scheduler.take_due(MONDAY):
        scheduler.run(schedule)
    return STATE["schedules"][0]["lastRunStatus"]


def test_whole_home_cleaning(robot_channel):
    add(target={"type": "all", "repeats": 2})
    assert run_now() == "Command sent"
    assert robot_channel.commands() == [("21005", {"mode": "smartClean", "globalCleanTimes": 2})]


def test_room_cleaning_reports_a_room_that_no_longer_exists(robot_channel):
    map_store.store_map(robot_map())
    add(target={"type": "rooms", "roomIds": [2]})
    document = robot_map(2, clean_id="new")
    del document["smartArea"]["value"][1]
    map_store.store_map(document)
    assert run_now().startswith("Failed: ")
    assert robot_channel.commands() == []


def test_the_result_says_when_the_robot_was_unreachable(robot_channel):
    add()
    robot_channel.broken = True
    assert run_now() == "Command could not be sent"


def test_the_result_says_when_the_robot_was_offline():
    add()
    assert run_now() == "Robot was offline"
