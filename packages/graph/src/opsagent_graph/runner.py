"""Runs the sync jobs against Azure and Neo4j. Used by the CLI now and by the schedules
(every 15 minutes, nightly full reconcile) once the worker lands.

Order matters: resources first, so the Bicep and policy edges find their Resource nodes.
"""

import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opsagent_graph.model import GraphBatch
from opsagent_graph.store import GraphWriter
from opsagent_graph.sync import bicep, health, policy, resource_graph

log = logging.getLogger(__name__)

QueryFn = Callable[[str], list[dict[str, Any]]]
StacksFn = Callable[[list[str]], list[dict[str, Any]]]


@dataclass
class SyncReport:
    counts: dict[str, tuple[int, int]] = field(default_factory=dict[str, tuple[int, int]])

    def add(self, source: str, batch: GraphBatch) -> None:
        self.counts[source] = (len(batch.nodes), len(batch.edges))

    def lines(self) -> list[str]:
        return [f"{s}: {n} nodes, {e} edges" for s, (n, e) in self.counts.items()]


def git_commit(repo_root: Path) -> str | None:
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip() or None


def sync_resources(writer: GraphWriter, query: QueryFn, *, full: bool, report: SyncReport) -> None:
    batch = resource_graph.fetch(query)
    ts = writer.write(batch, source=resource_graph.SOURCE)
    report.add(resource_graph.SOURCE, batch)
    if full:
        writer.reconcile(
            source=resource_graph.SOURCE,
            seen_at=ts,
            labels=["Resource", "ResourceGroup", "Workload", "Environment"],
        )


def sync_bicep(
    writer: GraphWriter,
    repo_root: Path,
    resource_groups: list[str],
    list_stacks: StacksFn,
    *,
    full: bool,
    report: SyncReport,
) -> None:
    batch = bicep.scan_repo(repo_root, git_commit(repo_root))
    files = {key for (label, key) in batch.nodes if label == "BicepFile"}
    batch.merge(bicep.stacks_batch(list_stacks(resource_groups), files))
    ts = writer.write(batch, source=bicep.SOURCE)
    report.add(bicep.SOURCE, batch)
    if full:
        writer.reconcile(
            source=bicep.SOURCE, seen_at=ts, labels=["BicepFile", "BicepModule", "DeploymentStack"]
        )


def sync_policy(writer: GraphWriter, query: QueryFn, *, report: SyncReport) -> None:
    batch = policy.build_batch(query(policy.QUERY), query(policy.ASSIGNMENTS_QUERY))
    ts = writer.write(batch, source=policy.SOURCE)
    report.add(policy.SOURCE, batch)
    # Always reconcile: a missing edge means the resource is compliant again.
    writer.reconcile(source=policy.SOURCE, seen_at=ts, labels=["PolicyAssignment"])


def sync_health_models(
    writer: GraphWriter, query: QueryFn, arm_get: health.ArmGet, *, report: SyncReport
) -> None:
    batch = health.fetch(query, arm_get)
    ts = writer.write(batch, source=health.SOURCE)
    report.add(health.SOURCE, batch)
    # Always reconcile: a model or entity that is gone takes its node and edges with it.
    writer.reconcile(source=health.SOURCE, seen_at=ts, labels=["HealthModel"])


def resource_group_names(query: QueryFn) -> list[str]:
    rows = query(
        "resourcecontainers | where type =~ 'microsoft.resources/subscriptions/resourcegroups' "
        "| project name"
    )
    return sorted(str(r["name"]) for r in rows)
