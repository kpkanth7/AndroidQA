import json
import sys

import pytest

from qa_agents import demo, run_test
from qa_agents.agents.verifier import Verifier
from qa_agents.envs.mock_android import MockAndroidEnv
from qa_agents.utils.schemas import Observation


@pytest.mark.parametrize("desired", ["off", "on"])
@pytest.mark.parametrize("info", [{}, {"bluetooth_on": None}, {"bluetooth_on": "TURNING_OFF"},
                                  {"bluetooth_on": True}, {"bluetooth_on": False}])
def test_bluetooth_evidence(info, desired):
    verifier = Verifier("Turn Bluetooth " + desired)
    obs = Observation(screen="bluetooth", ui_tree={}, info=info)
    value = info.get("bluetooth_on")
    expected = "inconclusive" if type(value) is not bool else (
        "passed" if value == (desired == "on") else "failed")
    for check in (verifier.verify_step("toggle", "Bluetooth", {"state": desired}, obs),
                  verifier.verify_goal(obs, [])):
        assert check.passed is (expected == "passed")
        assert check.status == expected


def test_unknown_evidence_stops_run_and_survives_export(monkeypatch, tmp_path):
    original = MockAndroidEnv.step

    def no_reading(self, action):
        ok, obs, message = original(self, action)
        if action.name == "toggle":
            obs.info["bluetooth_on"] = None
        return ok, obs, message

    monkeypatch.setattr(MockAndroidEnv, "step", no_reading)
    monkeypatch.setattr(sys, "argv", ["android-qa", "--goal", "Turn Bluetooth on",
                                      "--logs_dir", str(tmp_path)])
    assert run_test.main() != 0
    events = json.loads((tmp_path / "qa_run.json").read_text())
    assert not any(e["event"] == "replan" for e in events)
    assert "Final status: inconclusive" in (tmp_path / "report.md").read_text()
    assert [e["payload"]["status"] for e in events if e["event"] == "finish"] == ["inconclusive"]


@pytest.mark.parametrize("target,screen,status", [
    ("Network & Internet", "network", "passed"),
    ("Network & internet", "network_settings", "passed"),
    ("Internet", "internet", "passed"),
    ("Connection preferences", "connected_devices", "failed"),
    ("Camera", "other", "inconclusive"),
])
def test_navigation_requires_expected_screen(target, screen, status):
    verifier = Verifier("Turn Bluetooth on")
    obs = Observation(screen=screen, ui_tree={})
    check = verifier.verify_step("tap", target, {}, obs)
    assert check.status == status
    assert check.need_replan is (status == "failed")


def test_wait_is_not_a_successful_assertion():
    check = Verifier("Turn Bluetooth on").verify_step("wait", None, {}, Observation(screen="home", ui_tree={}))
    assert check.status == "unchecked"
    assert check.model_dump()["passed"] is False


def test_recordings_are_self_contained():
    for scenario in ("wifi", "bluetooth"):
        name = f"{scenario}-session.json"
        assert name in demo.ASSET_TYPES
        recording = json.loads((demo.ASSETS / name).read_text())
        for step in recording["steps"]:
            image = step["image"].removeprefix("/")
            assert demo.ASSET_TYPES[image] == "image/png"
            assert (demo.ASSETS / image).read_bytes().startswith(b"\x89PNG")
        if scenario == "wifi":
            assert [s["wifi_on"] for s in recording["steps"]] == [True, True, True, False, True, True]
            assert [c["error_type"] for c in recording["calls"]] == [
                None, None, "MalformedPlanError", "BadRequestError"]
