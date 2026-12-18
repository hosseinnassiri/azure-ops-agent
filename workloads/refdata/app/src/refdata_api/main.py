"""refdata workload API: read-only reference data.

The data is a JSON file bundled in the image (refdata_api/data/reference.json). It is
refreshed monthly through the normal delivery process: edit the file, bump app/VERSION, merge.

- /healthz: liveness, no dependencies. Container Apps probes call it directly (they bypass
  Entra sign-in).
- /version: build, data version and environment, so a check can confirm what is live.
- /v1/datasets: dataset names, descriptions and record counts.
- /v1/datasets/{name}: all records of a dataset.
- /v1/datasets/{name}/{key}: one record by its key (case-insensitive).

Callers outside Azure need an Entra token for the API's app registration; Container Apps
built-in authentication checks it before a request reaches this code.
"""

import json
import os
from importlib import resources
from typing import Any

from fastapi import FastAPI, HTTPException

APP_VERSION = os.environ.get("APP_VERSION", "0.0.0-dev")


def load_reference() -> dict[str, Any]:
    text = resources.files("refdata_api").joinpath("data/reference.json").read_text("utf-8")
    data = json.loads(text)
    for name, ds in data["datasets"].items():
        key = ds["key"]
        keys = [str(r[key]).upper() for r in ds["records"]]
        if len(keys) != len(set(keys)):
            raise ValueError(f"dataset {name!r} has duplicate {key!r} values")
    return data


def create_app(reference: dict[str, Any] | None = None) -> FastAPI:
    ref = reference if reference is not None else load_reference()
    datasets: dict[str, Any] = ref["datasets"]
    app = FastAPI(title="refdata API", version=APP_VERSION)

    @app.get("/")
    def root() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"service": "refdata-api", "health": "/healthz", "datasets": "/v1/datasets"}

    @app.get("/healthz")
    def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/version")
    def version() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {
            "version": APP_VERSION,
            "data_version": ref["version"],
            "environment": os.environ.get("APP_ENVIRONMENT", "local"),
            "revision": os.environ.get("CONTAINER_APP_REVISION", ""),
        }

    @app.get("/v1/datasets")
    def list_datasets() -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        return {
            "data_version": ref["version"],
            "datasets": [
                {
                    "name": n,
                    "description": d["description"],
                    "key": d["key"],
                    "count": len(d["records"]),
                }
                for n, d in sorted(datasets.items())
            ],
        }

    def dataset(name: str) -> dict[str, Any]:
        ds = datasets.get(name)
        if ds is None:
            raise HTTPException(404, f"no dataset {name!r}")
        return ds

    @app.get("/v1/datasets/{name}")
    def get_dataset(name: str) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        ds = dataset(name)
        return {"name": name, "data_version": ref["version"], "records": ds["records"]}

    @app.get("/v1/datasets/{name}/{key}")
    def get_record(name: str, key: str) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        ds = dataset(name)
        for r in ds["records"]:
            if str(r[ds["key"]]).upper() == key.upper():
                return r
        raise HTTPException(404, f"no {name} record {key!r}")

    return app


app = create_app()
