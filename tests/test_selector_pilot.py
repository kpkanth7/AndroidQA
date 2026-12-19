import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import openai
import pytest

from qa_agents import selector_pilot as pilot
from qa_agents.envs.shopping_device import EvidenceError

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("date,used", [
    ("2026-12-17", 250), ("2026-12-14", 500), ("2026-12-01", 1000),
])
def test_reservations_block_at_each_limit(tmp_path, date, used):
    path = tmp_path / "budget.db"
    pilot.reserve(path, NOW)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE reservations SET day=?, units=?", (date, used))
    with pytest.raises(EvidenceError):
        pilot.reserve(path, NOW)


def test_atomic_last_slot_and_utc_reset(tmp_path):
    path = tmp_path / "budget.db"
    pilot.reserve(path, NOW)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE reservations SET units=248")

    def attempt(_):
        try:
            pilot.reserve(path, NOW)
            return True
        except EvidenceError:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    pilot.reserve(path, NOW.replace(day=18, hour=0))


@pytest.mark.parametrize("provider", ["openai", "groq-free"])
def test_isolated_pilot_no_network(monkeypatch, tmp_path, provider):
    journey = pilot.CartJourney.model_validate_json((pilot.ROOT / "journeys/jetsnack.json").read_bytes())
    monkeypatch.setattr(pilot, "target", lambda: (journey, {"label": "Add one", "actionable": True}))
    monkeypatch.setattr(pilot, "PRIVATE", tmp_path)
    monkeypatch.setattr(pilot, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["pilot", "--live", provider])
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(pilot.getpass, "getpass", lambda _: "private-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    sdk = Mock()
    factory = Mock()
    factory.return_value.__enter__ = Mock(return_value=sdk)
    factory.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(openai, "OpenAI", factory)
    model, url = pilot.PROVIDERS[provider]
    create = sdk.with_options.return_value.chat.completions.create
    create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"control":"Add one"}'))],
        usage=SimpleNamespace(prompt_tokens=200, completion_tokens=20, total_tokens=220), model=model)
    assert pilot.main() == 0
    assert factory.call_args.kwargs["base_url"] == url
    assert factory.call_args.kwargs["api_key"] == "private-test-key"
    assert create.call_count == 1
    report = next(tmp_path.glob("*.json")).read_text()
    assert "private-test-key" not in report and "Checkout" not in report
    data = json.loads(report)
    assert data["decisions"][0]["served_model"] == model
    if provider == "openai":
        assert data["reserved_usd"] == 0.002
        assert data["decisions"][0]["cost_usd"] == 0.00003
        assert create.call_args.kwargs["reasoning_effort"] == "none"
        assert create.call_args.kwargs["store"] is False
    else:
        assert data["reserved_usd"] == 0
        assert not (tmp_path / "openai.sqlite3").exists()


def test_corrupt_budget_blocks_before_client(monkeypatch, tmp_path):
    (tmp_path / "openai.sqlite3").write_bytes(b"not a database")
    monkeypatch.setattr(pilot, "PRIVATE", tmp_path)
    monkeypatch.setattr(pilot, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["pilot", "--live", "openai"])
    monkeypatch.setattr(pilot, "target", lambda: (None, None))
    monkeypatch.setattr(pilot.getpass, "getpass", lambda _: "test")
    factory = Mock()
    monkeypatch.setattr(openai, "OpenAI", factory)
    with pytest.raises(SystemExit):
        pilot.main()
    factory.assert_not_called()


def test_dotenv_key_is_local_to_openai(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "ROOT", tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=local-key\nGROQ_API_KEY=demo\n")
    monkeypatch.setattr(pilot.getpass, "getpass", lambda _: "interactive")
    assert pilot.private_key("openai") == "local-key"
    assert pilot.private_key("groq-free") == "interactive"
    assert __import__("os").environ["OPENAI_API_KEY"] == "unrelated"


def test_emulator_uses_private_client_and_reserves_before_run(monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    monkeypatch.setattr(pilot, "PRIVATE", tmp_path)
    monkeypatch.setattr(pilot, "private_key", lambda _: "local-test")
    monkeypatch.setattr("sys.argv", ["pilot", "--live", "openai", "--serial", "emulator-5562"])
    factory = MagicMock()
    monkeypatch.setattr(openai, "OpenAI", factory)

    def run(journey, device, *, selector):
        assert journey.product == "Gingerbread"
        assert selector.provider == "openai"
        with sqlite3.connect(tmp_path / "openai.sqlite3") as db:
            assert db.execute("SELECT SUM(units) FROM reservations").fetchone() == (2,)
        return {"status": "failed", "decisions": [], "model_calls": 0}

    monkeypatch.setattr(pilot, "run_cart", run)
    assert pilot.main() == 1
    result = json.loads(next(tmp_path.glob("android-*/result.json")).read_text())
    assert result["reserved_usd"] == 0.002
    assert result["status"] == "failed"
    factory.return_value.__enter__.return_value.with_options.assert_not_called()
