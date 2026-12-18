import json

import pytest
from fastapi.testclient import TestClient

from refdata_api import main
from refdata_api.main import create_app, load_reference

client = TestClient(create_app())


def test_healthz():
    assert client.get("/healthz").json() == {"status": "ok"}


def test_version_has_data_version():
    body = client.get("/version").json()
    assert body["data_version"] == load_reference()["version"]


def test_list_datasets():
    body = client.get("/v1/datasets").json()
    names = {d["name"]: d["count"] for d in body["datasets"]}
    assert names["provinces"] == 13
    assert "currencies" in names


def test_get_dataset_and_record():
    assert len(client.get("/v1/datasets/currencies").json()["records"]) >= 1
    assert client.get("/v1/datasets/provinces/qc").json()["name"] == "Quebec"


def test_not_found():
    assert client.get("/v1/datasets/nope").status_code == 404
    assert client.get("/v1/datasets/provinces/XX").status_code == 404


def test_duplicate_keys_rejected(monkeypatch: pytest.MonkeyPatch):
    bad = {
        "version": "x",
        "datasets": {
            "d": {"description": "", "key": "code", "records": [{"code": "a"}, {"code": "A"}]}
        },
    }

    class Fake:
        def joinpath(self, _: str) -> "Fake":
            return self

        def read_text(self, _: str) -> str:
            return json.dumps(bad)

    monkeypatch.setattr(main.resources, "files", lambda _: Fake())
    with pytest.raises(ValueError, match="duplicate"):
        main.load_reference()
