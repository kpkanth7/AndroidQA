from http.client import HTTPConnection, IncompleteRead
from pathlib import Path

import pytest

from qa_agents.envs.shopping_device import EvidenceError
from qa_agents.run_catalog import CatalogJourney, catalog_server, verify_catalog

JOURNEY = CatalogJourney.model_validate_json(
    (Path(__file__).resolve().parents[1] / "journeys/catalog.json").read_bytes()
)


def test_disconnect_then_full_catalog():
    calls = []
    with catalog_server(JOURNEY.product_ids, calls) as port:
        client = HTTPConnection("127.0.0.1", port, timeout=3)
        client.request("GET", "/catalog")
        with pytest.raises(IncompleteRead) as interrupted:
            client.getresponse().read()
        assert interrupted.value.partial == b"[2"
        client.request("GET", "/catalog")
        assert client.getresponse().read() == b"[2, 3]"
        client.close()
    assert calls == [{"declared": 6, "sent": 2}, {"declared": 6, "sent": 6}]


def test_retry_requires_visible_expected_products():
    assert verify_catalog(list(JOURNEY.expected), JOURNEY)[0] == "passed"
    assert verify_catalog(["No treasures found for “”."], JOURNEY)[0] == "failed"
    assert verify_catalog([*JOURNEY.expected, JOURNEY.excluded], JOURNEY)[0] == "failed"
    with pytest.raises(EvidenceError):
        verify_catalog(["Search"], JOURNEY)


@pytest.mark.parametrize("fault,expected", [
    (None, "passed"), ("empty", "failed"), ("no request", "inconclusive"),
    ("no retry request", "inconclusive"), ("extra request", "inconclusive"),
])
def test_one_verified_retry_and_cleanup(fault, expected):
    from qa_agents.run_catalog import run_catalog

    class Device:
        taps = 0
        removed = False

        def _run(self, *args):
            assert args[0] == "reverse"
            if args[1] == "--no-rebind":
                self.port = int(args[-1].split(":")[1])
            elif args[1] == "--remove":
                self.removed = True

        def build(self):
            return {"api": 33, "locale": "en-US"}

        def request(self):
            client = HTTPConnection("127.0.0.1", self.port, timeout=3)
            try:
                client.request("GET", "/catalog")
                client.getresponse().read()
            except IncompleteRead:
                pass
            finally:
                client.close()

        def reset(self):
            if fault != "no request":
                self.request()

        def tap(self, node):
            self.taps += 1
            if fault != "no retry request":
                self.request()
            if fault == "extra request":
                self.request()

        def observe(self, name, label):
            if name == "interrupted":
                return [{"label": "Retry catalog"}]
            products = ["No treasures found"] if fault == "empty" else JOURNEY.expected
            return [{"label": text} for text in ("Search", *products)]

    device = Device()
    result = run_catalog(JOURNEY, device, register=False)
    assert result["status"] == expected
    assert device.taps == (0 if fault == "no request" else 1)
    assert device.removed
