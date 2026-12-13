import json
import logging
from pathlib import Path

import pytest

from opsagent_core import Environment, ModelRole, Settings
from opsagent_core.interfaces import NullTracer, Tracer
from opsagent_core.logging import JsonFormatter


@pytest.fixture(autouse=True)
def _no_env_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Keep a developer's local/.env out of the tests.
    monkeypatch.chdir(tmp_path)


def test_defaults_leave_open_decisions_unset() -> None:
    s = Settings()
    assert s.region is None
    assert s.pilot_workload is None
    assert s.subscription_id is None
    assert s.hitl_on_dev is True
    assert s.sandbox_resource_group == "rg-sandbox"
    assert s.sandbox_ttl_minutes == 60
    assert s.budgets.change_run_tokens == 1_000_000
    assert s.budgets.qa_run_tokens == 200_000
    assert s.budgets.monthly_model_cost == 15.0
    assert set(s.budgets.model_prices) >= {"gpt-5.4", "gpt-5.4-mini"}
    assert s.models.for_role(ModelRole.ORCHESTRATOR) == "azure_openai:gpt-5.4"


def test_reads_local_env_file(tmp_path: Path) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / ".env").write_text(
        "OPSAGENT_NEO4J_PASSWORD=s3cret\nAZURE_SUBSCRIPTION_ID=sub-1\n"
        "OPSAGENT_MODEL_CHEAP=azure_openai:tiny\nPOSTGRES_PASSWORD=ignored\n"
    )
    s = Settings()
    assert s.neo4j_password is not None
    assert s.neo4j_password.get_secret_value() == "s3cret"
    assert "s3cret" not in repr(s)
    assert s.subscription_id == "sub-1"
    assert s.models.for_role(ModelRole.CHEAP) == "azure_openai:tiny"


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSAGENT_REGION", "canadacentral")
    monkeypatch.setenv("OPSAGENT_MODEL_ORCHESTRATOR", "azure_ai:big")
    s = Settings()
    assert s.region == "canadacentral"
    assert s.models.for_role(ModelRole.ORCHESTRATOR) == "azure_ai:big"


def test_tracing_backend_is_validated() -> None:
    with pytest.raises(ValueError, match="tracing_backend"):
        Settings(tracing_backend="datadog")


def test_environment_values() -> None:
    assert [e.value for e in Environment] == ["sandbox", "dev", "test", "prd"]


def test_null_tracer_satisfies_protocol() -> None:
    t = NullTracer()
    assert isinstance(t, Tracer)
    assert t.callbacks("r1", {}) == []
    assert t.trace_url("r1") is None


def test_json_formatter_includes_run_id() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", None, None)
    record.run_id = "r-1"
    out = json.loads(JsonFormatter().format(record))
    assert out["msg"] == "hello"
    assert out["run_id"] == "r-1"
