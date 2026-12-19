"""Nightly scan (M5): target discovery, the scan loop and the sandbox backends, with fakes.
One test runs the real opsagent.feedback policy when opa is installed."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opsagent_agent.feedback import (
    LoopConfig,
    ScanTarget,
    arg_policy_states,
    arg_resource_groups,
    cause_in_bicep,
    discover_targets,
    fired_alerts,
    pick_fixes,
    run_scan,
    sandbox_findings,
    sandbox_whatif,
    triage_request,
)
from opsagent_tools.feedback import Finding, Issue, flatten_whatif, issue_body

REPO = Path(__file__).resolve().parents[3]
CA = "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.App/containerApps/ca-pilot-dev"
KV = "/subscriptions/s/resourceGroups/rg-pilot-test/providers/Microsoft.KeyVault/vaults/kv"


def test_discover_targets(tmp_path: Path) -> None:
    for name, files in {
        "pilot": ["main.bicep", "dev.bicepparam", "prd.bicepparam", "landing-zone.bicepparam"],
        "shop": ["landing-zone.bicepparam"],  # vended, no Bicep yet
        "Bad_Name": ["main.bicep", "dev.bicepparam"],
    }.items():
        (tmp_path / name).mkdir()
        for f in files:
            (tmp_path / name / f).write_text("")
    assert discover_targets(tmp_path, ["dev", "test", "prd"]) == [
        ScanTarget("pilot", "dev"),
        ScanTarget("pilot", "prd"),
    ]
    assert discover_targets(tmp_path / "none", ["dev"]) == []
    t = ScanTarget("pilot", "dev")
    assert (t.resource_group, t.template, t.parameters) == (
        "rg-pilot-dev",
        "workloads/pilot/main.bicep",
        "workloads/pilot/dev.bicepparam",
    )


def test_loop_config_reads_the_repo_policy_data() -> None:
    cfg = LoopConfig.load(REPO)
    assert cfg.scan_environments == ("dev", "test", "prd")
    assert cfg.max_fix_runs == 2


def _whatif(changes: list[dict[str, Any]]) -> dict[str, Any]:
    return {"changes": changes}


def _raw(kind: str, klass: str, env: str, rid: str, auto: bool) -> dict[str, Any]:
    return {
        "kind": kind,
        "class": klass,
        "workload": "pilot",
        "environment": env,
        "resource_id": rid,
        "resource_type": "t",
        "properties": [],
        "auto_fix": auto,
    }


def test_scan_reports_each_environment_and_isolates_failures() -> None:
    targets = [ScanTarget("pilot", e) for e in ("dev", "test", "prd")]

    def whatif(t: ScanTarget) -> dict[str, Any]:
        if t.environment == "test":
            raise RuntimeError("AuthorizationFailed")
        return _whatif([{"changeType": "Create", "resourceId": CA}])

    seen: list[dict[str, Any]] = []

    def evaluate(scan_input: Any) -> list[dict[str, Any]]:
        seen.append(dict(scan_input))
        env = scan_input["environment"]
        out = [_raw("drift", "missing", env, CA, env == "dev")] if scan_input["changes"] else []
        out += [
            _raw("compliance", "noncompliant", env, s["resourceId"], True)
            for s in scan_input["policy_states"]
        ]
        return out

    report = run_scan(
        "s1",
        targets,
        whatif=whatif,
        policy_states=lambda groups: [{"resourceId": KV, "complianceState": "NonCompliant"}],
        resource_groups=lambda: {"RG-PILOT-DEV", "rg-pilot-test"},
        evaluate=evaluate,
    )
    assert report.notes == ["pilot-prd: rg-pilot-prd not found"]
    assert report.errors == ["pilot-test what-if: AuthorizationFailed"]
    # test's drift failed: only its compliance counts as scanned, so drift issues stay open
    assert report.scanned == {
        ("drift", "pilot", "dev"),
        ("compliance", "pilot", "dev"),
        ("compliance", "pilot", "test"),
    }
    assert [(f.kind, f.environment) for f in report.findings] == [
        ("drift", "dev"),
        ("compliance", "test"),
    ]
    assert seen[1]["policy_states"][0]["resourceId"] == KV


def test_stopped_server_skips_drift_without_an_error() -> None:
    def whatif(t: ScanTarget) -> dict[str, Any]:
        raise RuntimeError(
            "DeploymentWhatIfResourceError: ServerStoppedError - Server 'psql-pilot-dev' is "
            "in 'Stopped' state."
        )

    report = run_scan(
        "s3",
        [ScanTarget("pilot", "dev")],
        whatif=whatif,
        policy_states=lambda groups: [],
        resource_groups=lambda: {"rg-pilot-dev"},
        evaluate=lambda i: [],
    )
    assert report.errors == []
    assert report.notes == ["pilot-dev: a server is stopped, drift not checked"]
    assert report.scanned == {("compliance", "pilot", "dev")}


def test_failed_policy_states_keep_compliance_issues_open() -> None:
    def broken(groups: Any) -> list[dict[str, Any]]:
        raise RuntimeError("throttled")

    report = run_scan(
        "s2",
        [ScanTarget("pilot", "dev")],
        whatif=lambda t: _whatif([]),
        policy_states=broken,
        resource_groups=lambda: {"rg-pilot-dev"},
        evaluate=lambda i: [],
    )
    assert report.errors == ["policy states: throttled"]
    assert report.scanned == {("drift", "pilot", "dev")}


def test_resource_graph_queries() -> None:
    queries: list[str] = []

    def query(kql: str) -> list[dict[str, Any]]:
        queries.append(kql)
        return [{"name": "rg-pilot-dev"}]

    assert arg_resource_groups(query)() == {"rg-pilot-dev"}
    arg_policy_states(query)(["rg-pilot-dev", "rg'; drop"])
    assert "contains '/resourcegroups/rg-pilot-dev/'" in queries[-1]
    assert "endswith '/resourcegroups/rg-pilot-dev'" in queries[-1]
    assert "drop" not in queries[-1]
    count = len(queries)
    assert arg_policy_states(query)([]) == []
    assert len(queries) == count


class FakeExec:
    def __init__(self, output: str = "", code: int = 0) -> None:
        self.output, self.code = output, code
        self.commands: list[str] = []

    def __call__(self, cmd: str, timeout: int) -> Any:
        del timeout
        self.commands.append(cmd)
        return SimpleNamespace(output=self.output, exit_code=self.code)


def test_sandbox_whatif_runs_read_only_against_the_targets_group(tmp_path: Path) -> None:
    (tmp_path / ".scan").mkdir()
    (tmp_path / ".scan" / "pilot-dev.json").write_text(json.dumps(_whatif([])))
    fx = FakeExec()
    assert sandbox_whatif(fx, tmp_path, "s1")(ScanTarget("pilot", "dev")) == {"changes": []}
    cmd = fx.commands[0]
    assert "--resource-group rg-pilot-dev" in cmd
    assert "--validation-level ProviderNoRbac" in cmd
    assert "bicep build-params workloads/pilot/dev.bicepparam" in cmd
    failing = FakeExec("ERROR: AuthorizationFailed", code=1)
    with pytest.raises(RuntimeError, match="AuthorizationFailed"):
        sandbox_whatif(failing, tmp_path, "s1")(ScanTarget("pilot", "dev"))


def test_sandbox_findings_uses_the_policies_from_main(tmp_path: Path) -> None:
    result = {"result": [{"expressions": [{"value": [{"kind": "drift"}]}]}]}
    fx = FakeExec("noise\n" + json.dumps(result))
    evaluate = sandbox_findings(fx, tmp_path)
    assert evaluate({"workload": "pilot", "environment": "dev"}) == [{"kind": "drift"}]
    assert "-d /opt/opsagent/policies/rego" in fx.commands[0]
    assert json.loads((tmp_path / ".scan" / "pilot-dev.input.json").read_text())["workload"]
    with pytest.raises(RuntimeError, match="not in the policies"):
        sandbox_findings(FakeExec("{}"), tmp_path)({"workload": "a", "environment": "b"})
    with pytest.raises(RuntimeError, match="boom"):
        sandbox_findings(FakeExec("boom", 1), tmp_path)({"workload": "a", "environment": "b"})


def _issue(n: int, labels: list[str], auto: bool = True) -> Issue:
    f = Finding("drift", "modified", "pilot", "dev", f"{CA}{n}", "t", ("p",), auto)
    return Issue(n, "t", issue_body(f, "s"), labels)


def test_pick_fixes_takes_the_oldest_unstarted_auto_fix_findings() -> None:
    issues = [
        _issue(5, ["agent-finding", "auto-fix"]),
        _issue(3, ["agent-finding", "auto-fix", "agent-fix-started"]),
        _issue(4, ["agent-finding"], auto=False),
        _issue(2, ["agent-finding", "auto-fix"]),
        _issue(9, ["agent-finding", "auto-fix"]),
        Issue(1, "hand-written", "no marker", ["agent-finding", "auto-fix"]),
    ]
    assert [i.number for i in pick_fixes(issues, 2)] == [2, 5]
    assert pick_fixes(issues, 0) == []


@pytest.mark.skipif(shutil.which("opa") is None, reason="opa not installed")
def test_real_policy_on_a_real_shaped_whatif() -> None:
    whatif = {
        "changes": [
            {
                "changeType": "Modify",
                "resourceId": CA,
                "after": {"type": "Microsoft.App/containerApps"},
                "delta": [
                    {"path": "properties.provisioningState", "propertyChangeType": "Modify"},
                    {
                        "path": "tags.owner",
                        "propertyChangeType": "Modify",
                        "before": "x",
                        "after": "TBD",
                    },
                ],
            },
            {"changeType": "Ignore", "resourceId": KV},
        ]
    }
    scan_input: dict[str, Any] = {
        "workload": "pilot",
        "environment": "dev",
        "changes": flatten_whatif(whatif),
        "policy_states": [],
    }
    proc = subprocess.run(  # noqa: S603 - opa from PATH, list arguments
        [
            str(shutil.which("opa")),
            "eval",
            "--format",
            "json",
            "-d",
            str(REPO / "policies/rego"),
            "-d",
            str(REPO / "policies/data"),
            "--stdin-input",
            "data.opsagent.feedback.findings",
        ],
        input=json.dumps(scan_input),
        capture_output=True,
        text=True,
        check=True,
    )
    [finding] = json.loads(proc.stdout)["result"][0]["expressions"][0]["value"]
    assert finding["properties"] == ["tags.owner"]
    assert finding["auto_fix"] is True


def test_fired_alerts_and_triage_request() -> None:
    queries: list[str] = []
    rows = [
        {
            "id": "a1",
            "rule": "/x/metricAlerts/alert-pilot-dev-api-5xx",
            "target": CA,
            "resourceGroup": "rg-pilot-dev",
            "severity": "Sev2",
        },
        {"id": "a2", "rule": "r", "target": "t", "resourceGroup": "rg-other"},
    ]

    def query(kql: str) -> list[dict[str, Any]]:
        queries.append(kql)
        return rows

    [f] = fired_alerts(query)
    assert "alertsmanagementresources" in queries[0]
    text = triage_request(Issue(5, "t", issue_body(f, "r"), []))
    assert "incident_triage" in text
    assert "log-pilot-dev" in text
    assert 'health_state(workload="pilot", environment="dev")' in text
    assert "Cause in Bicep: yes" in text
    with pytest.raises(ValueError, match="no Ops Agent finding"):
        triage_request(Issue(6, "t", "", []))


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("1. cold starts\n\nCause in Bicep: yes", True),
        ("x\nCause in Bicep: `yes`\n\ntrace: https://lf/t", True),
        ("Cause in Bicep: yes was considered\n...\nCause in Bicep: no", False),
        ("no verdict", False),
    ],
)
def test_cause_in_bicep(answer: str, expected: bool) -> None:
    assert cause_in_bicep(answer) is expected
