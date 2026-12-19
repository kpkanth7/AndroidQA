import http.client
import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from qa_agents import playground, selector_pilot
from qa_agents.demo import ASSETS, DemoHandler


@pytest.fixture
def request_choice(monkeypatch, tmp_path):
    monkeypatch.setattr(selector_pilot, "PRIVATE", tmp_path)
    monkeypatch.setattr(playground, "local_key", lambda: "fake-local-key")
    handler = type("TestDemo", (DemoHandler,), {"rule_only": True})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def send(provider, case="ambiguous", mode="private", origin=True, host=None, **extra):
        handler.private_playground = mode == "private"
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=8)
        headers = {"Content-Type": "application/json", "Host": host or f"127.0.0.1:{server.server_port}"}
        if origin:
            headers["Origin"] = "http://" + headers["Host"]
        conn.request("POST", "/api/choice", json.dumps({"provider": provider, "case": case, **extra}), headers)
        response = conn.getresponse()
        data = json.loads(response.read())
        conn.close()
        return response.status, data

    try:
        yield send
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_no_untrusted_inputs_or_public_paid_calls(request_choice, monkeypatch):
    mock = Mock(side_effect=AssertionError("No provider allowed"))
    monkeypatch.setattr(playground, "choose", mock)
    for mode in ("public", "disabled"):
        assert request_choice("openai", mode=mode)[0] == 403
    assert request_choice("groq")[0] == 403
    assert request_choice("openai", origin=False)[0] == 403
    assert request_choice("openai", host="example.invalid")[0] == 403
    assert request_choice("openai", prompt="something else")[0] == 400
    assert request_choice("openai", case="unknown")[0] == 400
    mock.assert_not_called()


def fake_sdk(model):
    sdk = MagicMock()
    sdk.with_options.return_value.chat.completions.create.return_value = SimpleNamespace(
        model=model, usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content='{"control":"A"}'))])
    return sdk


def test_openai_shares_private_ledger(request_choice, tmp_path, monkeypatch):
    sdk = fake_sdk("gpt-6-luna")
    factory = MagicMock()
    factory.return_value.__enter__.return_value = sdk
    monkeypatch.setattr(playground, "OpenAI", factory)
    status, data = request_choice("openai")
    assert status == 200 and data["outcome"] == "wrong_selection"
    assert "fake-local-key" not in json.dumps(data)
    with sqlite3.connect(tmp_path / "openai.sqlite3") as db:
        assert db.execute("SELECT sum(units) FROM reservations").fetchone() == (2,)
        db.execute("UPDATE reservations SET units=250")
    assert request_choice("openai")[0] == 429
    sdk.with_options.assert_called_once()


def test_local_server_cannot_issue_public_groq_calls(request_choice):
    assert request_choice("groq", mode="public")[0] == 403
    assert playground.choose("groq", "ambiguous")[0] == 403


def test_recorded_exceptions():
    import hashlib

    records = json.loads((ASSETS / "cart-runs.json").read_text())
    assert records["stopped"]["status"] == "inconclusive"
    for key, subtotal, status in (("pricing", "$54.44", "failed"), ("hidden", "Unavailable", "inconclusive")):
        run = records[key]
        assert (run["subtotal"], run["status"]) == (subtotal, status)
        assert hashlib.sha256((ASSETS / run["image"]).read_bytes()).hexdigest() == run["sha256"]
