import pytest
from conftest import cloud, report, web

from fakecloud import live_updates, runs
from fakecloud.state import STATE

START = 1_800_000_000
PATH = [[step, 7] for step in range(3000)]


def status(mode, clean_time, area, position, started=START, clean_id="run"):
    report(20001, {"cleanId": clean_id, "mode": mode, "lastSubMode": "smart", "cleanTime": clean_time,
                   "cleanArea": area, "pos": position, "timeStamp": started + clean_time})


def durations():
    return [run["cleanTime"] for run in STATE.get("history", [])]


def test_a_run_is_saved_once_when_the_robot_docks():
    status("smart", 10, 1, [0, 0])
    status("smart", 600, 10, [500, 0])
    assert durations() == []
    status("charge", 620, 11, [0, 0])
    status("charge", 620, 11, [1, 0])
    run, = STATE["history"]
    assert (run["cleanTime"], run["cleanArea"], run["endedAt"]) == (620, 11, (START + 620) * 1000)


def test_a_run_continued_after_charging_replaces_its_entry():
    status("smart", 600, 10, [500, 0])
    status("charge", 620, 11, [0, 0])
    status("smart", 900, 15, [900, 0])
    status("charge", 950, 16, [0, 0])
    assert durations() == [950]


def test_a_few_seconds_without_area_are_not_a_run():
    status("smart", 3, 0, [10, 0])
    status("charge", 3, 0, [0, 0])
    status("smart", 1, 0, [10, 0], START + 4000)
    assert durations() == []


def test_a_run_that_never_docked_is_saved_when_the_next_starts():
    status("smart", 300, 5, [20, 0])
    status("smart", 1, 0, [30, 0], START + 20000, clean_id="next")
    assert durations() == [300]


def test_a_new_clean_id_after_the_report_is_not_another_run():
    status("smart", 1190, 24, [500, 0])
    status("charge", 1203, 24, [0, 0])
    started = STATE["track"]["startedAt"]
    for mode in ("charge", "fullcharge"):
        for later in (0, 80):
            report(20001, {"cleanId": "renamed", "mode": mode, "cleanTime": 1203, "cleanArea": 24,
                           "pos": [0, 0], "timeStamp": START + 1203 + later})
    assert durations() == [1203] and STATE["track"]["startedAt"] == started
    status("smart", 5, 0, [60, 0], START + 30000, clean_id="renamed")
    status("charge", 300, 6, [0, 0], START + 30000, clean_id="renamed")
    assert durations() == [1203, 300]
    assert STATE["history"][-1]["startedAt"] == (START + 30000) * 1000


def test_history_for_the_clients():
    status("smart", 300, 5, [20, 0])
    status("charge", 320, 6, [0, 0])
    run, = web("GET", "history")[1]["history"]
    assert "track" not in run and "map" not in run
    assert web("GET", "history/detail?id=" + run["id"])[0] == 409
    assert web("GET", "history/detail?id=unknown")[0] == 404
    assert cloud("/clean/record/getList")["data"]["list"] == [
        {"cleanId": "run", "startTime": START, "cleanTime": 320, "cleanArea": 6, "subMode": "smart"}]


class TestPath:
    @pytest.fixture(autouse=True)
    def running(self, robot_channel):
        self.robot = robot_channel
        status("smart", 20, 1, [40, 0])
        status("smart", 40, 1, [50, 0])

    def requested_start(self):
        self.robot.messages.clear()
        runs.request_path()
        commands = self.robot.commands()
        return commands[0][1]["startPos"] if commands else None

    @staticmethod
    def answer(path_id, start, points, total, usid="pwa"):
        report(21011, {"pathID": path_id, "startPos": start, "totalPoints": total, "posArray": points},
               "/clean/cmd/response", usid=usid, taskid="t")

    @staticmethod
    def shown():
        return live_updates.snapshot()["track"]

    def test_the_missing_points_are_requested(self):
        assert self.requested_start() == 0
        self.answer(1, 0, PATH[:2048], 2500)
        assert self.shown() == PATH[:2048] and self.requested_start() == 2048
        self.answer(1, 2048, [["bad", 0]], 2500)
        self.answer(1, 2048, PATH[2048:2500], 2500)
        assert self.shown() == PATH[:2500]

    def test_only_the_apps_own_path_requests_reach_the_app(self, app):
        self.answer(1, 0, PATH[:9], 9)
        assert app.messages == []
        self.answer(1, 0, PATH[:9], 9, usid="app")
        assert len(app.messages) == 1

    def test_the_finished_path_goes_to_the_history(self):
        self.answer(1, 0, PATH[:2500], 2500)
        status("charge", 900, 20, [0, 0])
        self.answer(1, 2500, PATH[2500:], 3000)
        assert STATE["history"][-1]["track"] == PATH
        assert self.requested_start() is None
        self.answer(9, 0, [[1, 1]], 1)
        assert self.shown() == PATH and STATE["history"][-1]["track"] == PATH

    def test_the_path_is_completed_under_the_new_clean_id(self):
        self.answer(1, 0, PATH[:2500], 2500)
        status("charge", 900, 20, [0, 0])
        status("charge", 900, 20, [0, 0], clean_id="renamed")
        assert self.requested_start() == 2500
        self.answer(1, 2500, PATH[2500:], 3000)
        assert self.shown() == PATH
        assert [run["track"] for run in STATE["history"]] == [PATH]

    def test_the_path_of_the_previous_run_is_ignored(self):
        self.answer(1, 0, PATH[:9], 9)
        status("smart", 5, 1, [60, 0], START + 30000, clean_id="next")
        self.answer(1, 0, PATH[:9], 9)
        assert self.shown() == [[60, 0]]
        self.answer(2, 5, PATH[5:9], 9)
        assert self.shown() == [[60, 0]]
        self.answer(2, 0, PATH[:9], 9)
        assert self.shown() == PATH[:9]

    def test_requests_stop_when_the_robot_does_not_answer(self):
        assert [self.requested_start() for _ in range(8)] == [0] * 6 + [None] * 2
