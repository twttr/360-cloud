import json

import pytest
from conftest import cloud, report
from robot_maps import robot_map

from fakecloud import cloud_api, map_store, settings, state
from fakecloud.state import STATE


def upload(document, filename='; filename="SN_7_100_200_35_0.txt"'):
    body = ('--B\r\nContent-Disposition: form-data; name="taskid"\r\n\r\n42\r\n'
            f'--B\r\nContent-Disposition: form-data; name="datafile"{filename}\r\n\r\n'
            f"{json.dumps(document, separators=(',', ':'))}\r\n--B--\r\n").encode()
    return cloud("/clean/dev/event", headers={"content-type": "multipart/form-data; boundary=B"}, body=body)["data"]


@pytest.mark.parametrize(("filename", "expected"), [
    ('; filename="SN_7_100_200_35_0.txt"', {"taskid": "42", "cleanId": "SN-100"}),
    ('; filename="other.txt"', {"taskid": "42"}),
    ("", {"taskid": "42"})])
def test_a_cleaning_report_is_confirmed_with_its_clean_id(filename, expected):
    assert upload({"infoType": 20004}, filename) == expected


def test_registration_issues_and_keeps_new_credentials():
    data = cloud("/clean/dev/register")["data"]
    assert (data["sid"], data["pushKey"]) == (STATE["sid"], STATE["pushkey"])
    STATE.clear()
    state.load_state()
    assert (STATE["sid"], STATE["pushkey"]) == (data["sid"], data["pushKey"])


def test_app_login_is_separate_from_the_robot():
    pushkey = STATE["pushkey"]
    data = cloud("/common/user/login")["data"]
    assert (data["sid"], data["pushKey"], data["sn"]) == (STATE["app_sid"], STATE["app_pushkey"], "TESTROBOT")
    assert STATE["pushkey"] == pushkey


def test_sync_uses_the_configured_intervals(configure):
    assert json.loads(cloud("/clean/dev/sync", version="1.9", versionCode="30")["data"]["setting"])["mapIntv"] == 1
    assert (STATE["version"], STATE["versionCode"]) == ("1.9", 30)
    configure(sync_setting={"mapIntv": 60})
    assert json.loads(cloud("/clean/dev/sync")["data"]["setting"]) == {"mapIntv": 60}


def push_address(local_ip="127.0.0.1"):
    return cloud_api.answer("GET", "/list/get?x=1", {}, b"", settings.live_config(), local_ip)[2]


def test_push_address(configure, monkeypatch):
    assert push_address() == b"127.0.0.1:443\n127.0.0.1:443"
    monkeypatch.setattr(settings, "TAILNET_IP", "100.64.0.1")
    assert push_address() == b"127.0.0.1:443\n127.0.0.1:443"
    assert push_address("172.30.0.2") == b"100.64.0.1:443\n100.64.0.1:443"
    configure(list_get_answer="192.0.2.9:80")
    assert push_address() == b"192.0.2.9:80\n192.0.2.9:80"


def test_firmware_updates_are_blocked():
    assert cloud("/upgrade/getNewVersion")["result"] == {"hasNew": 0}


def test_shipped_files_are_served_only_from_the_app_folder():
    assert cloud("/files/modelalias.json", "GET")
    assert cloud("/../../etc/x_y.json", "GET") == {"errno": 0, "errmsg": "Succeeded", "data": {}}


def test_unknown_requests_get_an_empty_success():
    assert cloud("/clean/new/feature") == {"errno": 0, "errmsg": "Succeeded", "data": {}}


def test_a_broken_report_is_still_confirmed():
    assert cloud("/clean/dev/event", data="not json")["errno"] == 0
    assert report(20001, None)["errno"] == 0
    assert report(21011, [1])["errno"] == 0


def test_robot_reports_are_stored():
    report("21002", {"value": []})
    report(21015, {"battery": 1})
    assert STATE["cleaning_strategy"] == {"value": []}
    assert STATE["material_status"] == {"battery": 1}


@pytest.mark.parametrize("path", ["setAreaSetting", "setAreaAndCleaning"])
def test_area_settings(path, robot_channel):
    fields = {"cleanId": "run", "mapId": "1", "taskid": "t"}
    assert cloud(f"/clean/record/{path}", areaSetting="broken", **fields)["errno"] == 100
    assert cloud(f"/clean/record/{path}", areaSetting='{"value":[]}', **fields) == {
        "errno": 0, "errmsg": "Succeeded", "data": {"taskid": "t"}}
    assert robot_channel.commands()
    robot_channel.broken = True
    assert cloud(f"/clean/record/{path}", areaSetting='{"value":[]}', **fields)["errno"] == 212


def test_area_setting_comes_from_the_map():
    assert cloud("/clean/record/getAreaSetting")["errno"] == 100
    map_store.store_map(robot_map())
    assert json.loads(cloud("/clean/record/getAreaSetting")["data"]["areaSetting"]) == robot_map()["smartArea"]


def saved_maps():
    return cloud("/clean/record/getBackupMapList")["data"]["list"]


def test_saved_maps_in_the_app():
    assert cloud("/clean/record/collect", cleanId="run")["errno"] == 404
    map_store.store_map(robot_map())
    assert cloud("/clean/record/collect", cleanId="run")["errno"] == 0
    assert cloud("/clean/record/collect", cleanId="other")["errno"] == 404
    assert cloud("/clean/record/updateMapName", cleanId="run", mapName="Home")["errno"] == 0
    assert cloud("/clean/record/updateMapName", cleanId="run", mapName=" ")["errno"] == 100
    saved, = saved_maps()
    assert (saved["mapName"], saved["isCollection"]) == ("Home", 1)
    download = saved["backupMap"]["downUrl"]
    assert cloud(download[download.index("/clean/"):], "GET")["cleanId"] == "run"
    assert cloud("/clean/record/unCollect", cleanId="run")["errno"] == 0
    assert saved_maps()[0]["isCollection"] == 0
    cloud("/clean/record/delMapByIds", ids="run")
    assert saved_maps() == []


def test_only_a_different_map_archives_the_previous_one():
    map_store.store_map(robot_map())
    map_store.store_map(robot_map(clean_id="renamed"))
    assert saved_maps() == []
    map_store.store_map(robot_map(2, clean_id="next"))
    assert [entry["cleanId"] for entry in saved_maps()] == ["renamed"]


def test_an_unknown_map_download_is_not_found():
    for map_id in ("missing", "../state", ""):
        assert cloud_api.answer("GET", f"/clean/record/downloadMap?id={map_id}", {}, b"", {})[0] == 404
