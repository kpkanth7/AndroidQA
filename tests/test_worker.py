import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone

import pytest

from cloudflare.limits import CREATE, RESERVE, reservation
from scripts.stage_worker import ASSET_TYPES, stage


def test_only_reviewed_files_staged(tmp_path):
    directory = tmp_path / "preview"
    stage(directory)
    assert {p.name for p in (directory / "public").iterdir()} == {*ASSET_TYPES, "_headers"}
    files = list((directory / "src").rglob("*"))
    assert all(p.is_dir() or p.suffix == ".py" for p in files)
    assert not {"demo.py", "selector_pilot.py", "playground.py", "run_test.py"} & {p.name for p in files}
    with pytest.raises(FileExistsError):
        stage(directory)


def test_worker_atomic_limits(tmp_path):
    path = tmp_path / "quota.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute(CREATE)
    now = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp()

    def reserve(bucket, when=now):
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            return connection.execute(RESERVE, reservation(bucket, when)).fetchone()

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(reserve, ["decision"] * 32))
    assert sorted(r[0] for r in outcomes if r) == list(range(1, 25))
    assert reserve("decision") is None
    assert [reserve("run") for _ in range(11)] == [(i,) for i in range(1, 11)] + [None]
    assert reserve("decision", now + 1) == (1,)
    assert reserve("decision", now) is None
    assert reserve("run", now + 1) == (1,)
    with pytest.raises(ValueError):
        reservation("private", now)


def test_replay_staging_publishes_only_verified_simulations(tmp_path, monkeypatch):
    import json
    from scripts import stage_worker

    target = tmp_path / "replay"
    stage(target, replay=True)
    settings = json.loads((target / "wrangler.jsonc").read_text())
    assert settings["main"] == "src/replay.mjs"
    assert {p.name for p in (target / "src").iterdir()} == {"generated.mjs", "replay.mjs"}
    first = (target / "src/generated.mjs").read_text().splitlines()[0]
    recordings = json.loads(first.removeprefix("export const recordings = ").removesuffix(";"))
    assert set(recordings) == {"wifi", "bluetooth", "dark_mode", "camera_permission"}
    for variants in recordings.values():
        assert len(variants) == 2
        for fault, result in enumerate(variants):
            assert result["replay"] is True and result["exit_code"] == 0
            assert result["events"][0]["payload"]["llm_enabled"] is False
            assert result["events"][-1]["payload"]["replan_count"] == fault
    monkeypatch.setattr(stage_worker, "recheck", lambda _: {"current": {"status": "inconclusive"}})
    with pytest.raises(ValueError, match="unverified"):
        stage(tmp_path / "broken", replay=True)


def test_live_worker_requires_explicit_date_and_excludes_secrets(tmp_path, monkeypatch):
    start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    monkeypatch.setenv("GROQ_API_KEY", "never-ship-this")
    target = tmp_path / "live"
    with pytest.raises(ValueError, match="Only the replay"):
        stage(target, live_from=start.date())
    stage(target, replay=True, live_from=start.date())
    assert f"start: {int(start.timestamp()) * 1000}" in (target / "src/generated.mjs").read_text()
    assert (target / "src/cases.json").is_file()
    assert not (target / "public/cases.json").exists()
    assert all(b"never-ship-this" not in p.read_bytes() for p in target.rglob("*") if p.is_file())
