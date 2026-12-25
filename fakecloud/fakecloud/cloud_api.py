"""The 360 cloud's HTTP endpoints, as the robot and the official apps call them."""

import contextlib
import copy
import dataclasses
import json
import os
import re
import secrets
import time
from urllib.parse import parse_qs

from . import app_channel, cleaning, live_updates, map_store, remote_control, robot, runs, saved_maps, settings, state
from .logs import log
from .state import STATE, atomic_json, save_state, save_state_soon

FAKED_PREFIXES = (
    "/clean/", "/common/", "/app/", "/list/get",
    "/upgrade/getNewVersion", "/ca/",
)

# template from the real GetList (captured live 2026-12-13); fields updated from STATE
SUPPORT_BLOB = json.dumps({
    "carpetMode": 1, "cleanTimesInTimer": 1, "deleteMap": 1, "led": 1, "logReport": 1,
    "maxBanArea30": 1, "maxMode": 1, "mop": 1, "mopBanArea": 1, "multiQuietHours": 1, "reboot": 1,
    "remoteControl": 1, "remoteControlWithMap": 1, "restoreMap": 1, "roomSweep": 1, "rotateMap": 1,
    "rssi": 1, "saveMap": 1, "setRoomAttrib": 1, "smartArea": 1, "softAlongWall": 1,
    "sweepAreaInTimer": 1, "timedSweepMode": 1, "virtualWall": 1, "voicePacket": 1, "volume": 1,
}, separators=(",", ":"))
DEVICE_ICON = "https://p.ssl.qhimg.com/t01047fcf6ee991aeb9.png"
OFFLINE = "Kehrroboter ist offline"
OFFLINE_ERRNO = 212            # the real cloud's answer shape for "robot is offline"
INVALID_ERRNO = 100
NOT_FOUND_ERRNO = 404


@dataclasses.dataclass
class Request:
    method: str
    path: str
    headers: dict
    body: bytes
    config: dict
    local_ip: str = ""

    def __post_init__(self):
        self.form = parse_qs(self.body.decode("utf-8", "replace")) if self.body else {}
        self.query = parse_qs(self.path.partition("?")[2])

    def field(self, name, default=""):
        return self.form.get(name, [default])[0]

    def query_field(self, name):
        return self.query.get(name, [""])[0]

    def is_multipart(self):
        return self.headers.get("content-type", "").startswith("multipart/form-data")

    def app_session(self):
        session = ""
        for part in self.headers.get("cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "sid":
                session = value
        return session


def jbody(errno=0, data=None, errmsg="Succeeded"):
    return json.dumps({"errno": errno, "errmsg": errmsg, "data": data or {}},
                      ensure_ascii=False).encode()


def reply(data=None, errno=0, errmsg="Succeeded"):
    return 200, "application/json", jbody(errno, data, errmsg)


def command_reply(sent, data):
    return reply(data) if sent else reply(data, OFFLINE_ERRNO, OFFLINE)


def push_address(request):
    # tailnet clients arrive via host DNAT to the bridge leg (not the LAN IP)
    tailnet_client = bool(settings.TAILNET_IP) and request.local_ip != settings.FAKE_IP
    address = settings.TAILNET_IP if tailnet_client else settings.FAKE_IP
    answer = request.config["list_get_answer"] or f"{address}:{settings.TLS_PORT}"
    content = f"{answer}\n{answer}".encode()
    log(f"   -> list/get answered {content!r} ({'tailnet' if tailnet_client else 'lan'} client)")
    return 200, "text/plain", content


def block_update(request):
    log("   -> getNewVersion answered hasNew=0 (update blocked)")
    return 200, "application/json", json.dumps(
        {"errorCode": 0, "errorMsg": "成功", "result": {"hasNew": 0}}, ensure_ascii=False).encode()


def static_resource(path):
    """Real files fetched from the cloud once and shipped in the image:
    errorInfo_*.json, modelalias.json, ios_config_*.json, consume_s7_*.json."""
    name = os.path.basename(path.split("?")[0])
    if not (name == "modelalias.json" or name.endswith(".json") and "_" in name):
        return None
    try:
        with open(os.path.join(settings.BASE_DIR, name), "rb") as f:
            return 200, "application/json", f.read()
    except FileNotFoundError:
        return None


def register(request):
    STATE["sid"] = secrets.token_hex(16)
    pushkey = secrets.token_hex(8)
    state.save_pushkey(pushkey)
    save_state()
    log(f"   !!! REGISTER -> issuing sid={STATE['sid']} pushKey={pushkey}")
    return reply({"sid": STATE["sid"], "pushKey": pushkey})


def sync(request):
    if request.form.get("version"):
        STATE["version"] = request.field("version")
        STATE["versionCode"] = int(request.field("versionCode", "0"))
        save_state()
    setting = request.config.get("sync_setting") or {"mapIntv": 1, "pathIntv": 1, "statusIntv": 1}
    return reply({"setting": json.dumps(setting)})


def report_material(request):
    STATE["material"] = {name: values[0] for name, values in request.form.items()}
    STATE.setdefault("material_status", {}).update(state.material_consumption(STATE["material"]))
    STATE["material_status_at"] = int(time.time() * 1000)
    save_state()
    live_updates.publish()
    return reply()


def store_upload(request):
    """A map or cleaning report file. Without cleanId in the answer to a report
    the robot keeps it and uploads it again, forever."""
    map_store.store_map_upload(request.headers["content-type"], request.body)
    data = {}
    taskid = re.search(rb'name="taskid"\r\n\r\n([^\r\n]+)', request.body)
    if taskid:
        data["taskid"] = taskid.group(1).decode()
    report = re.search(rb'filename="([^"_]+)_\d+_(\d+)_', request.body)
    if report:
        data["cleanId"] = b"-".join(report.groups()).decode("latin1")
    map_message = re.search(rb'\{"infoType":20002.*?\}\r?\n', request.body, re.S)
    if map_message:
        with contextlib.suppress(ValueError, KeyError, TypeError):
            STATE["last_map_meta"] = json.loads(map_message.group(0).decode())["data"]
            save_state()
    return reply(data)


def store_status(request, status):
    history_before = STATE.get("history_updated_at")
    if isinstance(status, dict):
        driven_to = remote_control.driven_position()
        if driven_to:
            status = {**status, **driven_to}
        runs.save_replaced_run(status)
        runs.update_track(status)
        runs.save_docked_run(status)
    finished = STATE.get("history_updated_at") != history_before
    STATE["last_status"] = status
    STATE["last_status_at"] = int(time.time() * 1000)
    if finished:
        save_state()
    else:
        save_state_soon()


def store_robot_map(request, document):
    map_store.store_map(document)


def store_robot_path(request, path):
    runs.store_path(path)


def store_remote_endpoint(request, endpoint):
    log(f"   remote response infoType=21026 data={json.dumps(endpoint, ensure_ascii=False)}")
    if request.field("usid") == "pwa":
        remote_control.configure_endpoint(endpoint)


def store_remote_position(request, position):
    log(f"   remote response infoType=21037 data={json.dumps(position, ensure_ascii=False)}")
    remote_control.update_position(position)


def store_cleaning_strategy(request, strategy):
    if isinstance(strategy, dict):
        STATE["cleaning_strategy"] = strategy
        STATE["cleaning_strategy_at"] = int(time.time() * 1000)
        save_state()


def store_material_status(request, status):
    STATE["material_status"] = status
    STATE["material_status_at"] = int(time.time() * 1000)
    save_state()


REPORT_HANDLERS = {
    "20001": store_status,
    "20002": store_robot_map,
    "21002": store_cleaning_strategy,
    "21011": store_robot_path,
    "21015": store_material_status,
    "21026": store_remote_endpoint,
    "21037": store_remote_position,
}


def store_report(request):
    """A status, event or command reply: remember what it says and pass it to the apps."""
    if request.is_multipart():
        return store_upload(request)
    try:
        report = json.loads(request.field("data", "{}"))
        info_type = report.get("infoType")
        handler = REPORT_HANDLERS.get(str(info_type))
        if handler:
            handler(request, report.get("data"))
        if info_type:
            live_updates.publish()
            path_for_web_app = str(info_type) == "21011" and request.field("usid") == "pwa"
            if not path_for_web_app:
                pass_to_apps(request, info_type, report)
    except Exception as error:
        log(f"   robot report failed: {error!r}")
    return reply()


def pass_to_apps(request, info_type, report):
    taskid = request.field("taskid", None)
    is_command_reply = request.path.startswith("/clean/cmd/response")
    if taskid in app_channel.PATH_REPLY_TESTS:
        app_channel.send_path_reply_variant(taskid, request.form, report)
        return
    data = request.form["data"][0]
    if str(info_type) == "30000":
        data = json.dumps(app_channel.complete_composite_reply(taskid, report), ensure_ascii=False)
    elif str(info_type) == "99999" and taskid in app_channel.AUTO_UPDATE_REQUESTS:
        info_type = 21034
        data = json.dumps(app_channel.answer_auto_update_request(taskid, report))
    app_channel.forward(info_type, data, event=10 if is_command_reply else 4, taskid=taskid,
                        create_time=request.field("createtime", None),
                        hold=is_command_reply and request.field("usid", "pwa") != "pwa")


def login(request):
    STATE["app_pushkey"] = secrets.token_hex(8)
    STATE["app_sid"] = secrets.token_hex(16)
    save_state()
    log(f"   app login -> sid={STATE['app_sid'][:8]}... pushKey={STATE['app_pushkey']}")
    return reply({
        "sid": STATE["app_sid"], "pushKey": STATE["app_pushkey"],
        "qid": settings.APP_QID, "u": settings.APP_QID,
        "q": "", "t": "", "nickname": "local", "username": "local",
        "avatarUrl": "", "mAvatarUrl": "", "sn": settings.ROBOT_SN, "hardware": "S7",
        "support": SUPPORT_BLOB})


def bind(request):
    return reply({"sn": settings.ROBOT_SN, "imageUrl": DEVICE_ICON,
                  "nickName": "360 S7", "hardware": "S7", "support": SUPPORT_BLOB})


def device_list(request):
    return reply({"list": [{
        "sn": settings.ROBOT_SN, "devType": 3, "icon": DEVICE_ICON,
        "title": "360-robot", "hardware": "S7", "pkcode": "", "hwSn": "",
        "version": STATE.get("version", "1.8.9"),
        "versionCode": STATE.get("versionCode", 2976),
        "role": 1, "online": 1, "support": SUPPORT_BLOB, "alexaDefault": 0,
        "ownerQid": int(settings.APP_QID or 0), "ownerImage": "", "ownerNickName": "local",
        "bindTime": 1588354637,
    }]})


def model_info(request):
    # verbatim shape from the real cloud (captured 2026-12-13)
    return reply({"modelInfo": {
        "model": "S7", "name": "360 S7", "type": "3",
        "iconList": [
            {"func": "devShare", "icon": "https://p2.ssl.qhimg.com/t01e6295278883247e2.png"},
            {"func": "recordShare", "icon": "https://p5.ssl.qhimg.com/t01f665adc72b23ebfe.png"},
            {"func": "ota", "icon": "https://p2.ssl.qhimg.com/t01a1ec83b7f66e22a6.png"},
            {"func": "devList", "icon": DEVICE_ICON}]}})


def statistics(request):
    status = STATE.get("last_status") or {}
    return reply({"cleanArea": status.get("allArea", 0), "cleanCount": 0,
                  "cleanTime": status.get("allTime", 0), "mopArea": 0, "clues": ""})


def all_statistics(request):
    if not request.path.endswith("allStatis"):
        return statistics(request)
    status = STATE.get("last_status") or {}
    return reply({"allCleanArea": status.get("allArea", 0), "allCleanCount": 0,
                  "allCleanTime": status.get("allTime", 0), "allMopArea": 0})


def taskid_of(request):
    return request.field("taskid") or secrets.token_hex(8)


def send_app_command(request):
    info_type, data = request.field("infoType"), request.field("data", "{}")
    taskid = taskid_of(request)
    answer = {"taskid": taskid}
    if not robot.is_online():
        return command_reply(False, answer)
    if info_type == "30000":
        app_channel.remember_composite_request(taskid, data)
    elif info_type == "21034":
        app_channel.AUTO_UPDATE_REQUESTS.append(taskid)
    elif (info_type == "21011" and request.config.get("path_reply_test")
          and app_channel.start_path_reply_test(taskid) in ("empty-http-data", "all")):
        answer = {}
    sent = robot.send_command(info_type, data or "{}", usid=request.app_session() or "app", taskid=taskid)
    log(f"   app cmd/send infoType={info_type} -> {'sent' if sent else 'FAILED'}")
    return command_reply(sent, answer)


def set_area_setting(request):
    answer = {"taskid": taskid_of(request)}
    clean_id = request.field("cleanId")
    try:
        area_setting = json.loads(request.field("areaSetting"))
        map_id = int(request.field("mapId", "0"))
    except ValueError:
        return reply(answer, INVALID_ERRNO, "Invalid areaSetting")
    if not robot.is_online():
        return command_reply(False, answer)
    sent = cleaning.save_area_setting(clean_id, area_setting, "app", answer["taskid"],
                                      cmd=request.field("cmd"), map_id=map_id)
    log(f"   app area settings: cleanId={clean_id} mapId={map_id} -> {'sent' if sent else 'FAILED'}")
    return command_reply(sent, answer)


def set_area_and_clean(request):
    answer = {"taskid": taskid_of(request)}
    clean_id = request.field("cleanId")
    try:
        area_setting = json.loads(request.field("areaSetting"))
    except ValueError:
        return reply(answer, INVALID_ERRNO, "Invalid areaSetting")
    if not robot.is_online():
        return command_reply(False, answer)
    sent = cleaning.start_room_cleaning(clean_id, area_setting, "app", answer["taskid"])
    log(f"   app room cleaning: cleanId={clean_id} -> {'sent' if sent else 'FAILED'}")
    return command_reply(sent, answer)


def get_area_setting(request):
    pending = STATE.get("room_cleaning") or {}
    area_setting = pending.get("areaSetting") if pending.get("cleanId") == request.field("cleanId") else None
    if area_setting is None:
        with contextlib.suppress(FileNotFoundError, ValueError):
            area_setting = map_store.load_map().get("smartArea")
    if not isinstance(area_setting, dict):
        return reply(errno=INVALID_ERRNO, errmsg="Area settings are not available")
    return reply({"areaSetting": json.dumps(area_setting, separators=(",", ":"), ensure_ascii=False)})


def clean_id_of(run):
    return run.get("id", "").rsplit(":", 1)[0]


def run_list(request):
    return reply({"list": [{"cleanId": clean_id_of(run),
                            "startTime": run.get("startedAt", 0) // 1000,
                            "cleanTime": run.get("cleanTime", 0),
                            "cleanArea": run.get("cleanArea", 0),
                            "subMode": run.get("mode") or "smart"}
                           for run in reversed(STATE.get("history", [])) if run.get("id")]})


def run_detail(request):
    clean_id = request.query_field("cleanId")
    run = next((run for run in reversed(STATE.get("history", []))
                if clean_id_of(run) == clean_id and run.get("map")), None)
    if run is not None:
        record = copy.deepcopy(run["map"])
        record["posArray"] = run.get("track", [])
    else:
        try:
            record = map_store.load_map()
        except (FileNotFoundError, ValueError):
            return reply(errno=INVALID_ERRNO, errmsg="Map is not available")
    record["SN"] = settings.ROBOT_SN
    return reply({"record": record})


def saved_map_list(request):
    return reply({"list": [{
        "cleanId": entry["cleanId"],
        "startTime": entry.get("createdAt", 0) // 1000,
        "isCollection": entry.get("isCollection", 0),
        "mapName": entry.get("name", "Saved map"),
        "record": {},
        "backupMap": {"downUrl": saved_maps.download_url(entry),
                      "name": entry.get("name", "Saved map"),
                      "md5": entry["md5"]},
    } for entry in reversed(saved_maps.all_entries())]})


def download_map(request):
    try:
        _, content = saved_maps.read(request.query_field("id"))
    except (ValueError, FileNotFoundError):
        return 404, "application/json", jbody(NOT_FOUND_ERRNO, errmsg="Saved map not found")
    return 200, "application/json", content


def rename_map(request):
    name = request.field("mapName").strip()
    if not name or len(name) > 60:
        return reply(errno=INVALID_ERRNO, errmsg="Invalid map name")
    with saved_maps.LOCK:
        entries = saved_maps.all_entries()
        matches = [entry for entry in entries if entry.get("cleanId") == request.field("cleanId")]
        if not matches:
            return reply(errno=NOT_FOUND_ERRNO, errmsg="Saved map not found")
        matches[-1]["name"] = name
        atomic_json(settings.SAVED_MAPS_FILE, entries)
    return reply()


def delete_maps(request):
    ids = set(request.field("ids").split(","))
    with saved_maps.LOCK:
        entries = saved_maps.all_entries()
        removed = [entry for entry in entries if entry.get("id") in ids or entry.get("cleanId") in ids]
        atomic_json(settings.SAVED_MAPS_FILE, [entry for entry in entries if entry not in removed])
        for entry in removed:
            with contextlib.suppress(FileNotFoundError):
                os.remove(saved_maps.path_of(entry["id"]))
    return reply()


def set_collected(clean_id, collected):
    with saved_maps.LOCK:
        entries = saved_maps.all_entries()
        entry = next((entry for entry in reversed(entries) if entry.get("cleanId") == clean_id), None)
        if entry is None:
            return False
        entry["isCollection"] = 1 if collected else 0
        atomic_json(settings.SAVED_MAPS_FILE, entries)
    return True


def collect_map(request):
    clean_id = request.field("cleanId")
    if set_collected(clean_id, True):
        return reply()
    try:
        document = map_store.load_map()
        if str(document.get("cleanId") or document.get("cleanId2")) != clean_id:
            return reply(errno=NOT_FOUND_ERRNO, errmsg="Map is not available locally")
        saved_maps.save_snapshot(document, collection=1)
    except (FileNotFoundError, ValueError) as error:
        return reply(errno=NOT_FOUND_ERRNO, errmsg=str(error))
    return reply()


def uncollect_map(request):
    if set_collected(request.field("cleanId"), False):
        return reply()
    return reply(errno=NOT_FOUND_ERRNO, errmsg="Saved map not found")


def empty_list(request):
    return reply({"list": []})


def no_ads(request):
    return reply({"data": []})


def no_material(request):
    return reply({settings.ROBOT_SN: []})


def empty_document(request):
    return 200, "application/json", b"{}"


def generic(request):
    return reply()


def starts(prefix):
    return lambda path: path.startswith(prefix)


def contains(text):
    return lambda path: text in path


ROUTES = (
    (starts("/clean/dev/register"), register),
    (starts("/clean/dev/sync"), sync),
    (starts("/clean/dev/reportMaterialStatus"), report_material),
    (starts("/clean/cmd/response"), store_report),
    (starts("/clean/dev/event"), store_report),
    (starts("/common/user/"), login),
    (starts("/clean/bind/bind"), bind),
    (contains("GetList"), device_list),
    (contains("getDevList"), device_list),
    (contains("getModelInfo"), model_info),
    (starts("/clean/cmd/send"), send_app_command),
    (starts("/clean/record/setAreaSetting"), set_area_setting),
    (starts("/clean/record/setAreaAndCleaning"), set_area_and_clean),
    (starts("/clean/record/getAreaSetting"), get_area_setting),
    (starts("/clean/record/getList"), run_list),
    (starts("/clean/record/getBackupMapList"), saved_map_list),
    (starts("/clean/record/downloadMap"), download_map),
    (starts("/clean/record/updateMapName"), rename_map),
    (starts("/clean/record/delMapByIds"), delete_maps),
    (starts("/clean/record/collect"), collect_map),
    (starts("/clean/record/unCollect"), uncollect_map),
    (starts("/clean/record/getOne"), run_detail),
    (starts("/common/share/"), empty_list),
    (starts("/clean/ad/applist"), no_ads),
    (starts("/clean/record/statis"), all_statistics),
    (starts("/clean/record/allStatis"), all_statistics),
    (starts("/clean/record/"), empty_list),
    (starts("/clean/dev/getMaterialStatus"), no_material),
    (starts("/clean/dev/getC60Material"), no_material),
    (starts("/clean/modelalias.json"), empty_document),
    (lambda path: "errorinfo" in path.lower(), empty_document),
)


def answer(method, path, headers, body, config, local_ip=""):
    """Returns (status, content type, content); the first matching route answers."""
    request = Request(method, path, headers, body, config, local_ip)
    if path.startswith("/list/get"):
        return push_address(request)
    if path.startswith("/upgrade/getNewVersion"):
        return block_update(request)
    resource = static_resource(path)
    if resource:
        return resource
    handler = next((handler for matches, handler in ROUTES if matches(path)), generic)
    return handler(request)
