import json
import shutil
import struct
import zlib
from xml.etree import ElementTree as ET

import pytest

from qa_agents.regression import compare
from qa_agents.regression_report import export
from qa_agents.run_builds import CASES, collect

JOURNEY = CASES["lost-cart"].journey()


def png(landscape, shade):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    w, h = (2, 1) if landscape else (1, 2)
    pixels = (b"\0" + bytes([shade]) * w) * h
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def make_trial(path, lost, shade):
    path.mkdir()
    j = JOURNEY
    price = "$ 15,990"

    def frame(key, *labels):
        root = ET.Element("hierarchy")
        for text in labels:
            ET.SubElement(root, "node", package=j.package, enabled="true", bounds="[0,0][2,2]", text=text)
        ET.ElementTree(root).write(path / f"{key}.xml")
        (path / f"{key}.png").write_bytes(png(key == "landscape", shade))

    frame("empty", "Cart", "Your cart is empty")
    frame("catalog", j.product, j.unrelated_product)
    frame("search", j.product)
    frame("details", j.product, price, "Add to cart")
    checks = [{"checkpoint": "search", "product": j.product, "excluded": j.unrelated_product}]
    for key in ("added", "landscape", "portrait", "relaunched"):
        expected = {"product": j.product, "quantity": 1, "total": price}
        if lost and key == "relaunched":
            observed = {"product": None, "quantity": 0, "total": None}
            frame(key, "Cart", "Your cart is empty")
        else:
            observed = expected.copy()
            frame(key, "Cart", j.product, price, "1", "Total", price)
        checks.append({"checkpoint": key, "expected": expected, "observed": observed})
    result = {"build_id": ("a" if shade == 1 else "b") * 64,
              "image": "API33", "api": 33, "locale": "en-US", "journey": j.model_dump(),
              "status": "failed" if lost else "passed", "checks": checks}
    (path / "result.json").write_text(json.dumps(result))
    return path


@pytest.fixture
def runs(tmp_path):
    return [make_trial(tmp_path / str(i), i != 1, i) for i in range(1, 4)]


def change(folder, edit):
    path = folder / "result.json"
    record = json.loads(path.read_text())
    edit(record)
    path.write_text(json.dumps(record))


def test_first_divergence_after_extra_action_and_privacy(runs, tmp_path):
    secret = "private@sample.invalid"
    change(runs[1], lambda r: r["checks"].insert(1, {"event": "action", "status": "passed", "input": secret}))
    change(runs[1], lambda r: r.update(reason=secret, recovered=True))
    report = compare("lost-cart", runs)
    assert report["verdict"] == "regression" and report["reproduced"] and report["matches_seed"]
    assert report["runs"]["candidate"]["recovered"]
    assert report["first_difference"]["checkpoint"] == "relaunched"
    assert report["first_difference"]["expected"]["total_cents"] == 1599000
    assert report["first_difference"]["observed"]["total_cents"] is None
    export(report, tmp_path / "out")
    files = list((tmp_path / "out").iterdir())
    assert {p.name for p in files} == {"issue.md", "report.md", "trace.json"}
    for p in files:
        assert secret not in p.read_text() and str(tmp_path) not in p.read_text()


def test_single_trial_cannot_establish_reproduction(runs, tmp_path):
    result = compare("lost-cart", runs[:2])
    assert result["verdict"] == "regression" and not result["reproduced"]
    export(result, tmp_path / "out")
    assert not (tmp_path / "out/issue.md").exists()


@pytest.mark.parametrize("kind", ["app_crash", "ui_drift", "device_error", "provider_error",
                                  "model_error", "missing_evidence", "invalid_test", "runner_error"])
def test_failure_kinds_cannot_establish_a_regression(runs, kind):
    change(runs[1], lambda r: r.update(status="inconclusive", failure_kind=kind))
    result = compare("lost-cart", runs)
    assert result["verdict"] == "inconclusive" and result["cause"] == kind


@pytest.mark.parametrize("edit", [
    lambda r: r.update(build_id="a" * 64),
    lambda r: r.update(image="different"),
    lambda r: r["journey"].update(quantity=0),
    lambda r: r["checks"].pop(1),
    lambda r: r["checks"].reverse(),
    lambda r: r["checks"][-1]["expected"].update(quantity=0),
    lambda r: r["checks"][-1]["observed"].update(quantity=9),
    lambda r: r.update(status="passed"),
    lambda r: r["checks"].insert(0, {"event": "action", "status": "failed"}),
])
def test_invalid_candidate_is_inconclusive(runs, edit):
    change(runs[1], edit)
    assert compare("lost-cart", runs)["verdict"] == "inconclusive"


def test_duplicate_or_copied_report_is_not_a_repeat(runs, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(runs[1], copy)
    assert compare("lost-cart", runs[:2] + [copy])["verdict"] == "inconclusive"


def test_broken_baseline(runs):
    assert compare("lost-cart", runs[::-1])["cause"] == "broken_baseline"


def test_flaky_result_and_healthy_candidate(runs, tmp_path):
    good = make_trial(tmp_path / "good", False, 4)
    assert compare("lost-cart", [runs[0], good])["verdict"] == "passed"
    assert compare("lost-cart", runs[:2] + [good])["cause"] == "inconsistent_reproduction"


@pytest.mark.parametrize("file", ["added.png", "portrait.xml", "result.json"])
def test_absent_evidence(runs, file):
    (runs[1] / file).unlink()
    assert compare("lost-cart", runs)["verdict"] == "inconclusive"


def test_no_implicit_vintage_reset(tmp_path):
    with pytest.raises(ValueError, match="reset-vintagex"):
        collect(CASES["lost-cart"], "adb", "emulator-5562", tmp_path, False)


def test_corrupt_screenshot_blocks_report(runs):
    p = runs[1] / "relaunched.png"
    data = bytearray(p.read_bytes())
    data[44] ^= 1
    p.write_bytes(data)
    assert compare("lost-cart", runs)["cause"] == "missing_evidence"


def test_repeated_run_id_cannot_establish_reproduction(runs):
    for folder in runs[1:]:
        change(folder, lambda r: r.update(run_id="f" * 32))
    assert compare("lost-cart", runs)["cause"] == "invalid_test"


def test_seed_label_does_not_decide_verdict(runs):
    result = compare("wrong-product", runs)
    assert result["verdict"] == "regression"
    assert not result["matches_seed"]
    assert result["first_difference"]["checkpoint"] == "relaunched"


def test_premature_message_detected_even_when_cart_is_correct(runs):
    for d in runs[1:]:
        path = d / "added.xml"
        tree = ET.parse(path)
        ET.SubElement(tree.getroot(), "node", package=JOURNEY.package, enabled="true",
                      bounds="[0,0][2,2]", text="Order confirmed")
        tree.write(path)

        def confirm(r):
            r["checks"] = r["checks"][:2]
            r["checks"][-1]["observed"]["order_confirmed"] = True
            r["checks"][-1]["expected"]["order_confirmed"] = False
        change(d, confirm)
    result = compare("premature-confirmation", runs)
    assert result["matches_seed"]
    assert result["first_difference"]["fields"] == ["order_confirmed"]


@pytest.mark.parametrize("message,kind", [
    ("Visible app missing control Search", "ui_drift"),
    ("Android reported an app crash", "app_crash"),
    ("TimeoutExpired", "device_error"),
    ("Could not observe Total", "missing_evidence"),
])
def test_classify_only_observed_symptoms(runs, message, kind):
    change(runs[1], lambda r: r.update(status="inconclusive", reason=message))
    result = compare("lost-cart", runs)
    assert result["cause"] == kind
    if kind == "ui_drift":
        assert result["cause_is_hypothesis"]


def test_shifted_cart_frames_align_by_business_action(tmp_path):
    journey = CASES["stale-quantity"].journey()
    paths = []
    for trial in range(3):
        folder = tmp_path / str(trial)
        folder.mkdir()
        paths.append(folder)
        checks = []
        for index, key in enumerate(["home", "before", f"after-{trial + 1}"]):
            labels = ["MY CART"]
            if index:
                expected = journey.expected(index - 1)
                actual = journey.expected(index - 1)
                if trial and index == 2:
                    actual["items"]["Gingerbread"]["quantity"] = 2
                    checks.extend([{"event": "action", "status": "passed"}] * trial)
                labels = ["Order (3 items)"]
                for product, item in actual["items"].items():
                    labels.extend([product, "Remove item", f"${item['unit_cents'] / 100:.2f}",
                                   str(item["quantity"]), "Increase"])
                labels.extend(["Subtotal", f"${actual['subtotal_cents'] / 100:.2f}"])
                checks.append({"checkpoint": key, "expected": expected, "observed": actual,
                               "observed_ms": trial * 10 + index})
            root = ET.Element("hierarchy")
            for text in labels:
                ET.SubElement(root, "node", package=journey.package, enabled="true",
                              bounds="[0,0][2,2]", text=text)
            ET.ElementTree(root).write(folder / f"{key}.xml")
            (folder / f"{key}.png").write_bytes(png(False, 0))
        result = {"build_id": ("b" if trial else "a") * 64, "image": "API33",
                  "api": 33, "locale": "en-US", "journey": journey.model_dump(mode="json"),
                  "status": "failed" if trial else "passed", "checks": checks}
        (folder / "result.json").write_text(json.dumps(result))
    report = compare("stale-quantity", paths)
    assert report["reproduced"] and report["matches_seed"]
    assert report["first_difference"]["fields"] == ["quantity"]


def test_runner_crash_signal_requires_matching_app(monkeypatch, tmp_path):
    from qa_agents.envs.shopping_device import EvidenceError
    from qa_agents.envs.vintagex import VintageDevice

    device = VintageDevice("adb", "emulator-5562", tmp_path)
    monkeypatch.setattr(device, "shell", lambda *args: "dumped to device")
    monkeypatch.setattr("qa_agents.envs.shopping_device.time.sleep", lambda seconds: None)
    for app, reason in [("Vintage Haven", "app crash"), ("Other", "Could not observe")]:
        xml = f'<node package="android" enabled="true" bounds="[1,1][4,4]" text="{app} keeps stopping"/>'
        monkeypatch.setattr(device, "_run", lambda *args: xml.encode())
        with pytest.raises(EvidenceError, match=reason):
            device.observe(None, "Cart")


@pytest.mark.parametrize("damage,cause", [
    ("out_of_order", "missing_evidence"),
    ("duplicate_time", "missing_evidence"),
    ("partial_times", "missing_evidence"),
    ("after_failure", "runner_error"),
    ("incorrect_status", "runner_error"),
    ("invalid_id", "invalid_test"),
])
def test_trial_rejection_preserves_cause_and_role(runs, damage, cause):
    def edit(raw):
        checks = raw["checks"]
        for i, row in enumerate(checks, 1):
            row["observed_ms"] = i
        if damage == "out_of_order":
            checks[1], checks[2] = checks[2], checks[1]
        elif damage == "duplicate_time":
            checks[1]["observed_ms"] = 1
        elif damage == "partial_times":
            del checks[-1]["observed_ms"]
        elif damage == "after_failure":
            checks.append({"event": "action", "status": "passed"})
        elif damage == "incorrect_status":
            raw["status"] = "passed"
        else:
            raw["run_id"] = "invalid"

    change(runs[1], edit)
    result = compare("lost-cart", runs)
    assert (result["verdict"], result["blocked_at"], result["cause"]) == ("inconclusive", "candidate", cause)
