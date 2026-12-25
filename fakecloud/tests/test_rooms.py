import pytest
from conftest import web
from robot_maps import decoded, encoded, robot_map

from fakecloud import map_store, room_naming
from fakecloud.state import STATE


def shown():
    return [decoded(room["name"]) for room in map_store.load_map()["smartArea"]["value"]]


def rename(room_id, name):
    assert web("POST", "rooms", {"rooms": [{"id": room_id, "name": name}]})[0] == 200


@pytest.fixture(autouse=True)
def stored_map(robot_channel):
    map_store.store_map(robot_map(1))


def test_only_changed_names_are_remembered(robot_channel):
    rename(1, "Entry")
    assert shown() == ["Entry", "Bad", "Kammer"]
    assert STATE["room_names"]["1"] == {"1": encoded("Entry")}
    (info_type, command), = robot_channel.commands()
    assert info_type == "26100" and command["mapId"] == 1


def test_names_follow_the_rooms_to_a_new_map_id():
    rename(1, "Entry")
    map_store.store_map(robot_map(2))
    assert shown() == ["Entry", "Bad", "Kammer"]
    rename(1, "Flur")
    assert shown() == ["Flur", "Bad", "Kammer"]


def test_names_are_not_carried_to_different_rooms():
    rename(1, "Entry")
    STATE["room_cleaning"] = None
    map_store.store_map(robot_map(2, extra_corner=True))
    assert shown() == ["Flur", "Bad", "Kammer"]


def test_lost_names_are_restored_once():
    map_store.store_map(robot_map(2))
    STATE["room_names"] = {"1": {"1": encoded("Entry")}, "2": {"1": encoded("Flur")}}
    room_naming.restore_lost_room_names()
    assert shown() == ["Entry", "Bad", "Kammer"]
    rename(1, "Flur")
    room_naming.restore_lost_room_names()
    assert shown() == ["Flur", "Bad", "Kammer"]


@pytest.mark.parametrize("rooms", [
    None, [], [3], [{"id": 9, "name": "x"}], [{"id": 1, "name": "  "}], [{"id": 1, "name": "x" * 61}],
    [{"id": 1, "name": "a\nb"}], [{"id": 1, "name": "a"}, {"id": 1, "name": "b"}]])
def test_invalid_names_are_rejected(rooms, robot_channel):
    assert web("POST", "rooms", {"rooms": rooms})[0] == 400
    assert robot_channel.commands() == []


def test_split_and_merge(robot_channel):
    assert web("POST", "rooms/geometry", {"action": "split", "roomIds": [1], "line": [500, -9, 500, 1009]})[0] == 200
    (info_type, _), = robot_channel.commands()
    assert info_type == "26100"
    rooms = map_store.load_map()["smartArea"]["value"]
    assert [room["id"] for room in rooms] == [1, 4, 2, 3]
    assert web("POST", "rooms/geometry", {"action": "merge", "roomIds": [1, 4]})[0] == 200
    rooms = map_store.load_map()["smartArea"]["value"]
    assert [room["id"] for room in rooms] == [1, 2, 3]
    assert sorted(rooms[0]["vertexs"]) == [[0, 0], [0, 1000], [1000, 0], [1000, 1000]]


@pytest.mark.parametrize("edit", [
    {"action": "merge", "roomIds": [1, 3]}, {"action": "merge", "roomIds": [1]}, {"action": "bend"},
    {"action": "split", "roomIds": [1], "line": [5000, 0, 5000, 9]}, {"action": "split", "roomIds": [9]}])
def test_impossible_edits_are_rejected(edit):
    assert web("POST", "rooms/geometry", edit)[0] == 400
