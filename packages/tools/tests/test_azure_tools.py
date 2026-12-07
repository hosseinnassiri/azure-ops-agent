import json
from datetime import timedelta
from typing import Any

from opsagent_tools import make_azure_tools
from opsagent_tools.azure import MAX_ROWS


def test_resource_graph_query_truncates() -> None:
    rows = [{"id": i} for i in range(MAX_ROWS + 5)]
    (rg,) = make_azure_tools(lambda q: rows)
    out = json.loads(rg.invoke({"query": "resources"}))
    assert out["count"] == MAX_ROWS + 5
    assert len(out["rows"]) == MAX_ROWS
    assert "truncated" in out


def test_log_query_clamps_hours() -> None:
    spans: list[timedelta] = []
    targets: list[str | None] = []

    def logs(q: str, span: timedelta, workspace: str | None) -> list[dict[str, Any]]:
        spans.append(span)
        targets.append(workspace)
        return [{"n": 1}]

    tools = {t.name: t for t in make_azure_tools(lambda q: [], logs)}
    assert set(tools) == {"resource_graph_query", "log_query"}
    tools["log_query"].invoke({"query": "AzureActivity | take 1", "hours": 9999})
    assert spans == [timedelta(hours=168)]
    tools["log_query"].invoke({"query": "x", "workspace_id": " 0000-guid "})
    assert targets == [None, "0000-guid"]
