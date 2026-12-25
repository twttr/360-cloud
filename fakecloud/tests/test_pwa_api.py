import json

import pytest
from conftest import PWA_TOKEN, report, web, web_raw
from robot_maps import robot_map

from fakecloud import live_updates, map_store, pwa_api, settings
from fakecloud.state import STATE


@pytest.mark.parametrize("headers", [
    {"authorization": f"Bearer {PWA_TOKEN}"}, {"authorization": f"bearer {PWA_TOKEN}"},
    {"cookie": f"a=b; pwa_session={PWA_TOKEN}"}])
def test_login_by_header_or_cookie(headers):
    assert web("GET", "status", headers=headers)[0] == 200


@pytest.mark.parametrize("headers", [{}, {"authorization": "Bearer wrong"}, {"cookie": "pwa_session=wrong"},
                                     {"authorization": f"Basic {PWA_TOKEN}"}])
def test_every_endpoint_needs_a_login(headers):
    for method, path in pwa_api.ROUTES:
        assert web(method, path, {}, headers=headers)[0] == 401, (method, path)
    assert web("GET", "events", headers=headers)[0] == 401


def test_nothing_is_open_without_a_configured_token(monkeypatch):
    monkeypatch.setattr(settings, "PWA_TOKEN", "")
    for headers in ({}, {"authorization": "Bearer "}, {"cookie": "pwa_session="}):
        assert web("GET", "status", headers=headers)[0] in (401, 503)


def test_signing_in_sets_a_protected_cookie():
    assert web("POST", "session", {"token": "wrong"}, headers={})[0] == 401
    status, head, _ = web_raw("POST", "/pwa/api/session", json.dumps({"token": PWA_TOKEN}).encode(), {})
    assert status in (200, 204)
    cookie = next(line for line in head.split("\r\n") if line.lower().startswith("set-cookie"))
    assert "HttpOnly" in cookie and "SameSite" in cookie


def test_unknown_paths_and_methods():
    assert web("GET", "missing")[0] == 404
    assert web("DELETE", "status")[0] in (404, 405)
    assert web_raw("GET", "/pwa/../settings.py")[0] == 404
    assert not pwa_api.handle(None, "GET", "/pwax", {}, b"", "test")


def test_static_files():
    status, head, content = web_raw("GET", "/pwa/", headers={})
    assert status == 200 and b"<html" in content.lower()
    status, head, content = web_raw("HEAD", "/pwa/app.js", headers={})
    assert status == 200 and content == b"" and "Content-Length: 0" not in head


@pytest.mark.parametrize("body", [b"", b"nope", b"[]", b"3"])
def test_malformed_bodies_are_rejected(body, robot_channel):
    for method, path in pwa_api.ROUTES:
        if method == "POST":
            assert 400 <= web_raw(method, f"/pwa/api/{path}", body, {
                "authorization": f"Bearer {PWA_TOKEN}"})[0] < 500, path
    assert robot_channel.commands() == []


@pytest.mark.parametrize(("path", "body"), [
    ("command", {"action": "start"}), ("power", {"mode": "quiet"}), ("consumables/reset", {"part": "mainBrush"}),
    ("clean-zones", {"zones": [[0, 0, 500, 500]]}), ("restrictions", {"restrictions": []})])
def test_commands(path, body, robot_channel):
    map_store.store_map(robot_map())
    status, answer = web("POST", path, body)
    assert status in (200, 202), answer
    assert len(robot_channel.commands()) == 1
    robot_channel.broken = True
    assert web("POST", path, body)[0] == (409 if path == "restrictions" else 503)


def test_commands_need_the_robot():
    assert web("POST", "command", {"action": "start"})[0] == 409


@pytest.mark.parametrize(("path", "body"), [
    ("command", {"action": "fly"}), ("power", {"mode": "x"}), ("consumables/reset", {"part": "x"}),
    ("clean-rooms", {"roomIds": [9]}), ("clean-rooms", {"roomIds": [1, 1]}), ("clean-rooms", {"roomIds": [True]}),
    ("clean-rooms", {"roomIds": [1], "repeats": 3}), ("clean-zones", {"zones": [[0, 0, 5]]}),
    ("clean-zones", {"zones": []}), ("restrictions", {"restrictions": [{"type": "x"}]}),
    ("restrictions", {"restrictions": [{"type": "forbid", "zone": [0, 0, 5, 500]}]}),
    ("settings", {"setting": "volume", "value": True}), ("settings", {"setting": "x", "value": 1}),
    ("quiet-hours", {"enabled": True, "start": "25:00", "end": "07:00"}), ("raw", {"infoType": "x"})])
def test_invalid_commands_never_reach_the_robot(path, body, robot_channel):
    map_store.store_map(robot_map())
    assert web("POST", path, body)[0] == 400
    assert robot_channel.commands() == []


def test_room_cleaning_selects_the_rooms(robot_channel):
    map_store.store_map(robot_map())
    assert web("POST", "clean-rooms", {"roomIds": [2], "repeats": 2})[0] in (200, 202)
    (info_type, _), = robot_channel.commands()
    assert info_type == "26100"
    rooms = STATE["room_cleaning"]["areaSetting"]
    assert rooms["activeIds"] == [2]


def test_quiet_hours(robot_channel):
    report(21002, {"value": []})
    status, answer = web("POST", "quiet-hours", {"enabled": True, "start": "22:00", "end": "07:30"})
    assert status in (200, 202), answer
    assert len(robot_channel.commands()) == 1


def test_status_events_reach_subscribers():
    with live_updates.subscription() as events:
        report(20001, {"mode": "smart", "battery": 77})
        assert events.get(timeout=1)["status"]["battery"] == 77
    assert not live_updates.SUBSCRIBERS


def test_saved_maps(robot_channel):
    assert web("GET", "map")[0] == 404
    map_store.store_map(robot_map())
    assert web("GET", "map")[1]["mapId"] == 1
    assert web("POST", "maps", {"name": "Home"})[0] in (200, 201)
    saved, = web("GET", "maps")[1]["maps"]
    query = "?id=" + saved["id"]
    assert web("GET", "map/export" + query)[1]["cleanId"] == "run"
    assert web("PUT", "map" + query, {"name": "Flat"})[0] == 200
    assert web("PUT", "map" + query, {"name": " "})[0] == 400
    robot_channel.commands()
    assert web("POST", "map/restore", {"id": saved["id"]})[0] in (200, 202)
    assert len(robot_channel.commands()) == 1
    assert web("DELETE", "map" + query)[0] == 200
    assert web("GET", "map/export" + query)[0] == 404
    assert STATE.get("history", []) == []
