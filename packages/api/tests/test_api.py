from fastapi.testclient import TestClient

from opsagent_api.main import create_app
from opsagent_core import Settings


def test_probes() -> None:
    c = TestClient(create_app(Settings()))
    assert c.get("/healthz").json() == {"status": "ok"}
    assert c.get("/readyz").json()["status"] == "ready"


def test_version_reports_open_decisions() -> None:
    c = TestClient(create_app(Settings(region="swedencentral")))
    body = c.get("/version").json()
    assert body["region"] == "swedencentral"
    assert body["pilot_workload"] is None
