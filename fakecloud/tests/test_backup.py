import copy

import pytest
from conftest import web
from robot_maps import robot_map

from fakecloud import map_store
from fakecloud.state import STATE

RUN = {"id": "run:1000", "startedAt": 1000, "endedAt": 2000, "cleanArea": 5, "cleanTime": 60,
       "mode": "smart", "track": [[1, 2.5]], "map": robot_map()}


@pytest.fixture
def backup():
    map_store.store_map(robot_map())
    assert web("POST", "maps", {"name": "Home"})[0] in (200, 201)
    STATE["history"] = [copy.deepcopy(RUN)]
    status, content = web("GET", "backup")
    assert status == 200
    return content


def test_a_backup_can_be_restored_on_an_empty_server(backup):
    for saved in web("GET", "maps")[1]["maps"]:
        web("DELETE", "map?id=" + saved["id"])
    STATE["history"] = []
    status, result = web("POST", "backup", backup)
    assert status == 200 and (result["maps"], result["history"]) == (1, 1)
    assert [saved["name"] for saved in web("GET", "maps")[1]["maps"]] == ["Home"]
    assert STATE["history"] == [RUN]


def test_maps_can_be_restored_before_the_first_cleaning(backup):
    del STATE["history"]
    status, result = web("POST", "backup", {**backup, "history": []})
    assert status == 200 and result["history"] == 0


def test_restoring_twice_adds_nothing(backup):
    status, result = web("POST", "backup", backup)
    assert status == 200 and (result["maps"], result["history"]) == (0, 0)


@pytest.mark.parametrize("change", [
    {"version": 2}, {"format": "other"}, {"maps": None}, {"history": [RUN] * 101},
    {"maps": [{"name": "x", "document": {**robot_map(), "width": 0}}]},
    {"maps": [{"name": "x", "document": {**robot_map(), "map": "not base64!"}}]},
    {"history": [{**RUN, "id": "run:5"}]}, {"history": [{**RUN, "cleanTime": -1}]},
    {"history": [{**RUN, "track": [[1]]}]}, {"history": [{**RUN, "endedAt": 0}]}])
def test_damaged_backups_are_rejected(backup, change):
    before = copy.deepcopy(STATE["history"])
    assert web("POST", "backup", {**backup, **change})[0] == 400
    assert STATE["history"] == before
