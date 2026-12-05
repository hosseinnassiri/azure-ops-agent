from pathlib import Path
from typing import Any

from opsagent_graph import GraphWriter
from opsagent_graph.runner import (
    SyncReport,
    git_commit,
    resource_group_names,
    sync_bicep,
    sync_policy,
    sync_resources,
)

REPO = Path(__file__).resolve().parents[3]


def test_sync_order_and_reconcile(make_driver: Any, estate: list[dict[str, Any]]) -> None:
    driver = make_driver()
    writer = GraphWriter(driver)
    report = SyncReport()

    def query(kql: str) -> list[dict[str, Any]]:
        if kql.lstrip().startswith("resources"):
            return estate
        if "policystates" in kql:
            return [{"resourceId": estate[0]["id"], "assignmentId": "/a/1"}]
        if "resourcecontainers" in kql and "project name" in kql:
            return [{"name": "rg-b"}, {"name": "rg-a"}]
        return []

    sync_resources(writer, query, full=False, report=report)
    assert not any("DELETE" in q for q, _ in driver.calls)
    sync_resources(writer, query, full=True, report=report)
    assert any("DETACH DELETE" in q for q, _ in driver.calls)

    groups = resource_group_names(query)
    assert groups == ["rg-a", "rg-b"]
    seen: list[list[str]] = []

    def stacks(gs: list[str]) -> list[dict[str, Any]]:
        seen.append(gs)
        return []

    sync_bicep(writer, REPO, groups, stacks, full=True, report=report)
    assert seen == [["rg-a", "rg-b"]]
    sync_policy(writer, query, report=report)
    lines = report.lines()
    assert [line.split(":")[0] for line in lines] == ["resource_graph", "bicep", "policy"]
    # resources + their resource group + workload + environment
    assert lines[0].startswith(f"resource_graph: {len(estate) + 3} nodes")


def test_git_commit(tmp_path: Path) -> None:
    assert git_commit(tmp_path) is None
    commit = git_commit(REPO)
    assert commit is None or len(commit) == 40
