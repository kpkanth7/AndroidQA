from __future__ import annotations
from .base import Agent
from ..mock_contracts import mock_goal, wifi_off_transition_seen
from ..utils.schemas import ActionResult, Observation, PlanStep, Verification


VERIFIER_VERSION = "settings-v2"


class Verifier(Agent):
    def __init__(self, goal: str) -> None:
        self.task = mock_goal(goal)

    def verify_goal(self, obs: Observation, history: list) -> Verification:
        """Independently check the supported goal, not the model's assertion."""
        if self.task is None:
            return Verification(status="failed", reason="Goal is not supported by the independent mock verifier")
        actual = obs.info.get(self.task.setting)
        if type(actual) is not bool:
            return Verification(status="inconclusive", reason=f"Unknown state for {self.task.setting}")
        if self.task.wifi_cycle:
            passed = wifi_off_transition_seen(history) and actual is True
            return Verification(status="passed" if passed else "failed", reason="Wi-Fi was turned off and is now on" if passed else "Wi-Fi goal requires an observed off transition and final on state")
        return Verification(status="passed" if actual is self.task.enabled else "failed", reason=f"Goal state {self.task.setting}={actual}")

    def verify_result(self, step: PlanStep, result: ActionResult, history: list) -> Verification:
        verification = self.verify_step(step.intent, step.target, step.params, result.observation)
        if not result.ok:
            if step.intent == "toggle" and verification.status == "inconclusive":
                return Verification(status="inconclusive", reason=f"{result.message}. {verification.reason}")
            return Verification(status="failed", reason=f"Action failed: {result.message}", need_replan=True)
        if verification.status == "inconclusive":
            return verification
        if step.intent == "verify":
            goal_verification = self.verify_goal(result.observation, history)
            if not goal_verification.passed:
                return goal_verification.model_copy(update={"need_replan": goal_verification.status == "failed"})
        return verification

    def verify_step(self, intent: str, target: str|None, params: dict, obs: Observation) -> Verification:
        normalized_target = (target or "").lower().replace("‑", "-")
        if intent in {"open_settings", "open_app", "tap"}:
            destinations = {
                "settings": {"settings"}, "network & internet": {"network", "network_settings"},
                "network": {"network"}, "internet": {"network", "internet"},
                "display": {"display"}, "apps": {"apps"}, "camera": {"camera"},
                "connected devices": {"connected_devices"},
                "connection preferences": {"connection_preferences"}, "bluetooth": {"bluetooth"},
            }
            expected = destinations.get(normalized_target if intent == "tap" else "settings")
            if not expected or obs.screen in {"other", "unknown", ""}:
                return Verification(status="inconclusive", reason="Cannot confirm navigation destination")
            matched = obs.screen in expected
            return Verification(status="passed" if matched else "failed", need_replan=not matched,
                                reason=f"Reached {obs.screen}" if matched else f"Unexpected screen: {obs.screen}")

        settings = {
            "wifi": ("wifi_on", "Wi‑Fi"),
            "wi-fi": ("wifi_on", "Wi‑Fi"),
            "bluetooth": ("bluetooth_on", "Bluetooth"),
            "dark mode": ("dark_mode", "Dark mode"),
            "camera permission": ("camera_permission", "Camera permission"),
        }
        setting = settings.get(normalized_target)
        if intent not in {"toggle", "verify"}:
            return Verification(status="unchecked", reason="No assertion for this action")
        if not setting:
            return Verification(status="inconclusive", reason="Unknown setting")

        state_key, label = setting
        expected_value = params.get("expected_state", params.get("state")) if isinstance(params, dict) else None
        value = str(expected_value).strip().lower()
        if value in {"on", "true", "1", "enabled", "allow"}:
            expected = True
        elif value in {"off", "false", "0", "disabled", "deny"}:
            expected = False
        else:
            return Verification(status="inconclusive", reason=f"Unknown expected state for {label}")
        actual = obs.info.get(state_key)
        if type(actual) is not bool:
            return Verification(status="inconclusive", reason=f"Unknown state for {label}")
        passed = actual == expected
        action = "Toggled" if intent == "toggle" else "Verified"
        return Verification(status="passed" if passed else "failed", reason=f"{action} {label}: desired={expected} actual={actual}", need_replan=not passed)
