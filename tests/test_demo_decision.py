import pytest

from qa_agents import demo_decision as demo


@pytest.fixture
def model(monkeypatch):
    calls = []

    class Client:
        provider = "groq"
        client = True

        def __init__(self, model):
            self.calls = []

        def plan_next(self, goal, obs, history):
            assert self.single_decision
            calls.append((goal, obs, list(history)))
            self.calls.append({"latency_ms": 1.5})
            return dict(id=1, intent="toggle", target="Wi‑Fi", params={"state":"off"}, description="Disable Wi-Fi")

    return Client(demo.MODEL), calls


def test_decision_from_failed_switch(model):
    client, calls = model
    goal = "Toggle Wi-Fi off and on"
    status, data = demo.evaluate(goal, *demo.reconstruct(goal, True, 3), client)
    assert status == 200 and data["accepted"]
    assert not calls[0][2][-1]["ok"]
    assert data["before"]["info"]["wifi_on"] and not data["after"]["info"]["wifi_on"]
    assert data["check"]["passed"] and not data["goal_check"]["passed"]


def test_invalid_playback_position():
    with pytest.raises(ValueError):
        demo.reconstruct("Turn Bluetooth on", False, 20)


def test_single_action_menu_exposes_both_states_without_goal():
    from qa_agents.llm.openai_client import LLMClient
    choices = LLMClient._visible_choices({"toggles": {"Bluetooth": False}})
    assert choices["Switch Bluetooth off"]["params"] == {"state": "off"}
    assert choices["Verify Bluetooth on"]["params"] == {"expected_state": "on"}
    assert "Switch Wi-Fi on" not in choices
