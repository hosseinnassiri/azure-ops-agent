import json
import logging

import pytest

from opsagent_core import Environment, ModelRole, Settings
from opsagent_core.interfaces import NullTracer, Tracer
from opsagent_core.logging import JsonFormatter


def test_defaults_leave_open_decisions_unset() -> None:
    s = Settings()
    assert s.region is None
    assert s.pilot_workload is None
    assert s.hitl_on_dev is True
    assert s.budgets.change_run_tokens == 2_000_000
    assert s.budgets.qa_run_tokens == 300_000


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSAGENT_REGION", "swedencentral")
    monkeypatch.setenv("OPSAGENT_MODEL_ORCHESTRATOR", "azure_ai:big")
    s = Settings()
    assert s.region == "swedencentral"
    assert s.models.for_role(ModelRole.ORCHESTRATOR) == "azure_ai:big"


def test_tracing_backend_is_validated() -> None:
    with pytest.raises(ValueError, match="tracing_backend"):
        Settings(tracing_backend="datadog")


def test_environment_values() -> None:
    assert [e.value for e in Environment] == ["sandbox", "dev", "test", "prod"]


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
