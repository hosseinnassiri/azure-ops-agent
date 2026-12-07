"""Feedback loop jobs (M5, FR-17 and FR-18): the nightly drift and compliance scan, and the
fix runs it leads to.

The scan is code, not a model run, so it costs no tokens and gives the same answer twice:

1. Find every workload environment: ``workloads/<name>/main.bicep`` with
   ``<env>.bicepparam``, for the environments in ``feedback_loop.scan_environments`` whose
   resource group exists.
2. What-if main against each one (read-only, ``--validation-level ProviderNoRbac``, as the
   agent's Reader identity) in a code sandbox on a fresh worktree of origin/main.
3. Read Azure Policy states for those resource groups from Resource Graph.
4. ``opsagent.feedback`` (OPA, with the policies of origin/main, in the same sandbox) turns
   both into findings, drops noise and marks the ones the agent may fix on its own.
5. One GitHub issue per finding (``opsagent_tools.feedback.sync_issues``).

Fix runs are change runs with the finding as input (``opsagent fix <issue>``); the nightly
job starts at most ``feedback_loop.max_fix_runs`` of them, for issues labelled auto-fix.
"""

import json
import logging
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml

from opsagent_tools.feedback import (
    AUTO_FIX_LABEL,
    FIX_STARTED_LABEL,
    Finding,
    Issue,
    findings_from_opa,
    flatten_whatif,
)

log = logging.getLogger(__name__)

WHATIF_TIMEOUT = 600
NAME = re.compile(r"^[a-z][a-z0-9-]{1,20}$")


@dataclass(frozen=True)
class ScanTarget:
    workload: str
    environment: str

    @property
    def resource_group(self) -> str:
        return f"rg-{self.workload}-{self.environment}"

    @property
    def template(self) -> str:
        return f"workloads/{self.workload}/main.bicep"

    @property
    def parameters(self) -> str:
        return f"workloads/{self.workload}/{self.environment}.bicepparam"


@dataclass(frozen=True)
class LoopConfig:
    scan_environments: tuple[str, ...] = ("dev", "test", "prd")
    max_fix_runs: int = 2

    @classmethod
    def load(cls, repo_root: Path) -> "LoopConfig":
        path = repo_root / "policies" / "data" / "config.yaml"
        raw = cast(Mapping[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        cfg = cast(
            Mapping[str, Any],
            cast(Mapping[str, Any], raw.get("opsagent_config") or {}).get("feedback_loop") or {},
        )
        return cls(
            scan_environments=tuple(
                str(e) for e in cast(list[Any], cfg.get("scan_environments") or [])
            )
            or cls.scan_environments,
            max_fix_runs=int(cfg.get("max_fix_runs", cls.max_fix_runs)),
        )


def discover_targets(workloads_dir: Path, environments: Sequence[str]) -> list[ScanTarget]:
    """Workload environments that have Bicep on main: main.bicep plus <env>.bicepparam."""
    out: list[ScanTarget] = []
    if not workloads_dir.is_dir():
        return out
    for wl in sorted(p for p in workloads_dir.iterdir() if p.is_dir()):
        if not NAME.match(wl.name) or not (wl / "main.bicep").is_file():
            continue
        out += [
            ScanTarget(wl.name, env) for env in environments if (wl / f"{env}.bicepparam").is_file()
        ]
    return out


WhatIf = Callable[[ScanTarget], Mapping[str, Any]]
PolicyStates = Callable[[Sequence[str]], list[dict[str, Any]]]
ResourceGroups = Callable[[], set[str]]
Evaluate = Callable[[Mapping[str, Any]], list[dict[str, Any]]]
Execute = Callable[[str, int], Any]


@dataclass
class ScanReport:
    scan_id: str
    findings: list[Finding] = field(default_factory=list[Finding])
    scanned: set[tuple[str, str, str]] = field(default_factory=set[tuple[str, str, str]])
    """(kind, workload, environment) the scan covered; only these get issues closed."""
    errors: list[str] = field(default_factory=list[str])
    notes: list[str] = field(default_factory=list[str])


def run_scan(
    scan_id: str,
    targets: Sequence[ScanTarget],
    *,
    whatif: WhatIf,
    policy_states: PolicyStates,
    resource_groups: ResourceGroups,
    evaluate: Evaluate,
) -> ScanReport:
    """Scan each target; a failure in one environment is reported and does not stop the
    others (and keeps that environment's open issues open)."""
    report = ScanReport(scan_id)
    existing = {g.lower() for g in resource_groups()}
    live = [t for t in targets if t.resource_group.lower() in existing]
    for t in targets:
        if t not in live:
            report.notes.append(f"{t.workload}-{t.environment}: {t.resource_group} not found")
    states_by_rg: dict[str, list[dict[str, Any]]] = {}
    policy_ok = True
    try:
        for s in policy_states([t.resource_group for t in live]):
            states_by_rg.setdefault(_resource_group(str(s.get("resourceId", ""))), []).append(s)
    except Exception as exc:
        policy_ok = False
        report.errors.append(f"policy states: {exc}")
    for t in live:
        changes: list[dict[str, Any]] = []
        drift_ok = True
        try:
            changes = flatten_whatif(whatif(t))
        except Exception as exc:
            drift_ok = False
            report.errors.append(f"{t.workload}-{t.environment} what-if: {exc}")
        scan_input = {
            "workload": t.workload,
            "environment": t.environment,
            "changes": changes,
            "policy_states": states_by_rg.get(t.resource_group.lower(), []),
        }
        try:
            raw = evaluate(scan_input)
        except Exception as exc:
            report.errors.append(f"{t.workload}-{t.environment} policy evaluation: {exc}")
            continue
        report.findings += findings_from_opa(raw, changes)
        if drift_ok:
            report.scanned.add(("drift", t.workload, t.environment))
        if policy_ok:
            report.scanned.add(("compliance", t.workload, t.environment))
    return report


def _resource_group(resource_id: str) -> str:
    parts = resource_id.lower().split("/")
    try:
        return parts[parts.index("resourcegroups") + 1]
    except (ValueError, IndexError):
        return ""


# ---------- real backends ----------


def sandbox_findings(execute: Execute, workspace: Path) -> Evaluate:
    """opsagent.feedback evaluated in the scan's sandbox with the policies of origin/main
    (mounted read-only), like every other check: a local edit cannot change the rules."""

    def evaluate(scan_input: Mapping[str, Any]) -> list[dict[str, Any]]:
        name = f".scan/{scan_input['workload']}-{scan_input['environment']}.input.json"
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(scan_input), encoding="utf-8")
        resp = execute(
            "opa eval --format json -d /opt/opsagent/policies/rego "
            f"-d /opt/opsagent/policies/data -i {shlex.quote(name)} "
            "'data.opsagent.feedback.findings'",
            120,
        )
        text = str(getattr(resp, "output", ""))
        if getattr(resp, "exit_code", 1) != 0:
            raise RuntimeError(text.strip()[-800:])
        out = cast(Mapping[str, Any], json.loads(text[text.find("{") :]))
        results = cast(list[Mapping[str, Any]], out.get("result") or [])
        if not results:
            raise RuntimeError("opsagent.feedback is not in the policies on main")
        expressions = cast(list[Mapping[str, Any]], results[0].get("expressions") or [])
        return cast(list[dict[str, Any]], expressions[0].get("value") or [])

    return evaluate


POLICY_STATES_KQL = """\
policyresources
| where type =~ 'microsoft.policyinsights/policystates'
| extend s = properties
| where tostring(s.complianceState) =~ 'NonCompliant'
| extend rid = tostring(s.resourceId)
| where {filter}
| project resourceId = rid, resourceType = tostring(s.resourceType),
    complianceState = tostring(s.complianceState),
    policyAssignmentName = tostring(s.policyAssignmentName),
    policyDefinitionName = tostring(s.policyDefinitionName),
    policyDefinitionAction = tostring(s.policyDefinitionAction)
"""

RESOURCE_GROUPS_KQL = """\
resourcecontainers
| where type =~ 'microsoft.resources/subscriptions/resourcegroups'
| project name
"""


def arg_policy_states(query: Callable[[str], list[dict[str, Any]]]) -> PolicyStates:
    def states(groups: Sequence[str]) -> list[dict[str, Any]]:
        safe = [g.lower() for g in groups if re.fullmatch(r"[a-z0-9-]+", g.lower())]
        if not safe:
            return []
        filt = " or ".join(f"tolower(rid) contains '/resourcegroups/{g}/'" for g in safe)
        return query(POLICY_STATES_KQL.format(filter=filt))

    return states


def arg_resource_groups(query: Callable[[str], list[dict[str, Any]]]) -> ResourceGroups:
    return lambda: {str(r["name"]) for r in query(RESOURCE_GROUPS_KQL)}


def sandbox_whatif(execute: Execute, workspace: Path, scan_id: str) -> WhatIf:
    """What-if of main against the target's own resource group, in the scan's sandbox (signed
    in as the agent's Reader identity). ProviderNoRbac checks read permissions only, so no
    deploy rights are needed. The JSON lands in the worktree (bind-mounted at /workspace)."""

    def run(t: ScanTarget) -> Mapping[str, Any]:
        out = f".scan/{t.workload}-{t.environment}"
        name = f"drift-{t.workload}-{t.environment}-{scan_id}"[:64]
        cmd = (
            f"set -o pipefail; mkdir -p .scan && "
            f"bicep build-params {shlex.quote(t.parameters)} --stdout "
            f"| jq -r .parametersJson > {out}.params.json && "
            f"az deployment group what-if --resource-group {t.resource_group} --name {name} "
            f"--template-file {shlex.quote(t.template)} --parameters @{out}.params.json "
            f"--validation-level ProviderNoRbac --no-pretty-print > {out}.json"
        )
        resp = execute(cmd, WHATIF_TIMEOUT)
        if getattr(resp, "exit_code", 1) != 0:
            raise RuntimeError(str(getattr(resp, "output", "")).strip()[-1500:])
        return cast(
            Mapping[str, Any],
            json.loads((workspace / f"{out}.json").read_text(encoding="utf-8")),
        )

    return run


# ---------- fix runs ----------


def pick_fixes(issues: Sequence[Issue], limit: int) -> list[Issue]:
    """Open auto-fix findings no fix run has started on yet, oldest first."""
    ready = [
        i
        for i in issues
        if AUTO_FIX_LABEL in i.labels
        and FIX_STARTED_LABEL not in i.labels
        and i.finding is not None
        and i.finding.auto_fix
    ]
    return sorted(ready, key=lambda i: i.number)[: max(0, limit)]


def scan_estate(settings: Any, repo_root: Path, scan_id: str) -> ScanReport:
    """The real scan: a sandbox on origin/main signed in as the agent, Resource Graph for
    resource groups and policy states. Needs Docker, the sandbox image and Azure settings."""
    from opsagent_agent.runtime import open_sandbox  # noqa: PLC0415 - heavy imports
    from opsagent_graph.sync.azure import ResourceGraph, credential  # noqa: PLC0415

    if not settings.subscription_id:
        raise RuntimeError("AZURE_SUBSCRIPTION_ID is not set (run scripts/local-env.sh)")
    graph = ResourceGraph(credential(), settings.subscription_id)
    with open_sandbox(settings, repo_root, f"scan-{scan_id}", scratch_branch=True) as (ws, sbx):

        def execute(cmd: str, timeout: int) -> Any:
            return sbx.execute(cmd, timeout=timeout)

        cfg = LoopConfig.load(ws.path)
        targets = discover_targets(ws.path / "workloads", cfg.scan_environments)
        return run_scan(
            scan_id,
            targets,
            whatif=sandbox_whatif(execute, ws.path, scan_id),
            policy_states=arg_policy_states(graph.query),
            resource_groups=arg_resource_groups(graph.query),
            evaluate=sandbox_findings(execute, ws.path),
        )
