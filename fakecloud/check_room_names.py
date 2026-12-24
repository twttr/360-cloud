#!/usr/bin/env python3
"""Self-check for custom room names: python3 check_room_names.py"""

import base64
import os
import tempfile

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ROBOT_SN="TESTROBOT",
                  CONFIG_FILE="/nonexistent", FAKE_IP="127.0.0.1")
import fakecloud


def encoded(name):
    return base64.b64encode(name.encode()).decode()


def robot_map(map_id, corners=(4, 6), clean_id="run"):
    return {"mapId": map_id, "cleanId": clean_id, "width": 2, "height": 2, "map": "AAAA",
            "smartArea": {"mapId": map_id, "value": [
                {"id": room_id, "name": encoded(name), "vertexs": [[map_id, corner] for corner in range(count)]}
                for room_id, name, count in zip((0, 1), ("Flur", "Bad"), corners)]}}


def shown():
    return [base64.b64decode(room["name"]).decode()
            for room in fakecloud.load_map_document()["smartArea"]["value"]]


def rename(room_id, name):
    _, map_id, area_setting = fakecloud.prepare_room_names([{"id": room_id, "name": name}])
    fakecloud.save_area_setting("run", area_setting, "pwa", "t", map_id=map_id)
    fakecloud.remember_room_names(map_id, area_setting)


fakecloud.store_map(robot_map(1))
fakecloud.save_area_setting("run", robot_map(1)["smartArea"], "pwa", "t")
assert shown() == ["Flur", "Bad"]
assert not fakecloud.STATE["room_names"].get("1")
rename(0, "Entry")
assert fakecloud.STATE["room_names"]["1"] == {"0": encoded("Entry")}
assert shown() == ["Entry", "Bad"]

fakecloud.store_map(robot_map(2))
assert shown() == ["Entry", "Bad"]
fakecloud.store_map(robot_map(3, corners=(4, 8)))
fakecloud.STATE["room_cleaning"] = None
assert shown() == ["Flur", "Bad"]
fakecloud.store_map(robot_map(2))
rename(0, "Flur")
assert shown() == ["Flur", "Bad"]

fakecloud.STATE.update(room_names={"1": {"0": encoded("Entry"), "1": encoded("Bathroom")},
                                   "2": {"0": encoded("Flur"), "1": encoded("Bad")}})
fakecloud.restore_lost_room_names()
assert shown() == ["Entry", "Bathroom"]
rename(0, "Flur")
rename(1, "Bad")
fakecloud.restore_lost_room_names()
assert shown() == ["Flur", "Bad"]
print("OK")
