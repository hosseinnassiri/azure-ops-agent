"""pilot workload API.

- /healthz: liveness. The process is up and serving; no dependency calls, so a slow Key Vault
  or a paused database never restarts the container. Container Apps probes and the
  post-deploy smoke test use it.
- /readyz: readiness of dependencies (Key Vault, PostgreSQL) as the app identity. 200 when
  every configured dependency answers, 503 with the failing check otherwise.
- /version: build and environment info, so a check can confirm which build is live.
"""

import os
from typing import Any

from fastapi import FastAPI, Response

from pilot_api import checks

APP_VERSION = os.environ.get("APP_VERSION", "0.0.0-dev")


def create_app() -> FastAPI:
    app = FastAPI(title="pilot API", version=APP_VERSION)

    @app.get("/")
    def root() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"service": "pilot-api", "health": "/healthz", "ready": "/readyz"}

    @app.get("/healthz")
    def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz(response: Response) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        results = {name: check() for name, check in checks.CHECKS.items()}
        ready = all(r.status != "failed" for r in results.values())
        response.status_code = 200 if ready else 503
        return {
            "status": "ready" if ready else "not ready",
            "checks": {name: r.as_dict() for name, r in results.items()},
        }

    @app.get("/version")
    def version() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {
            "version": APP_VERSION,
            "environment": os.environ.get("APP_ENVIRONMENT", "local"),
            "revision": os.environ.get("CONTAINER_APP_REVISION", ""),
        }

    return app


app = create_app()
