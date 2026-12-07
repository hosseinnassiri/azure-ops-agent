"""Dependency checks behind /readyz: Key Vault and PostgreSQL, both reached as the app's
managed identity (AZURE_CLIENT_ID). A dependency that isn't configured is reported as
skipped, so test and prd (no database) are ready without one."""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

PG_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"
TIMEOUT_SECONDS = 5


@dataclass
class CheckResult:
    status: str  # ok, failed or skipped
    detail: str = ""
    ms: int = 0

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status, "ms": self.ms}
        if self.detail:
            out["detail"] = self.detail
        return out


def _credential() -> Any:
    from azure.identity import DefaultAzureCredential  # noqa: PLC0415 - lazy, slow import

    return DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID"))


def _timed(fn: Callable[[], str]) -> CheckResult:
    start = time.monotonic()
    try:
        detail = fn()
        return CheckResult("ok", detail, int((time.monotonic() - start) * 1000))
    except Exception as exc:  # any failure makes the check fail, with its reason
        msg = f"{type(exc).__name__}: {exc}".splitlines()[0][:300]
        return CheckResult("failed", msg, int((time.monotonic() - start) * 1000))


def key_vault() -> CheckResult:
    uri = os.environ.get("KEY_VAULT_URI", "")
    if not uri:
        return CheckResult("skipped", "KEY_VAULT_URI not set")

    def run() -> str:
        from azure.keyvault.secrets import SecretClient  # noqa: PLC0415

        client = SecretClient(vault_url=uri, credential=_credential())
        # Listing secret metadata proves the identity can reach the vault and has a role on it,
        # without reading any secret value.
        next(iter(client.list_properties_of_secrets(max_page_size=1)), None)
        return "listed secret metadata"

    return _timed(run)


def postgres() -> CheckResult:
    host = os.environ.get("PGHOST", "")
    if not host:
        return CheckResult("skipped", "PGHOST not set (no database in this environment)")

    def run() -> str:
        import psycopg  # noqa: PLC0415

        token = _credential().get_token(PG_SCOPE).token
        with psycopg.connect(
            host=host,
            dbname=os.environ.get("PGDATABASE", "app"),
            user=os.environ.get("PGUSER", ""),
            password=token,
            sslmode="require",
            connect_timeout=TIMEOUT_SECONDS,
        ) as conn:
            row = conn.execute("select version()").fetchone()
        return str(row[0]).split(",")[0] if row else "connected"

    return _timed(run)


CHECKS: dict[str, Callable[[], CheckResult]] = {"keyVault": key_vault, "postgres": postgres}
