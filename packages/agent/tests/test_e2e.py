"""Live scenario runner (opsagent_agent.e2e) with fake Azure, GitHub and opsagent backends:
the scenario files load, the runner drives the steps, checks what the agent did, and always
restores. The scenarios themselves run against Azure with ``opsagent e2e run``."""

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from opsagent_agent.e2e import (
    AGENT_REDEPLOY_CHECK,
    LIVE_DIR,
    Backends,
    LiveRunner,
    LiveScenarioError,
    az_args,
    load_live_scenario,
    load_live_scenarios,
    report_lines,
    unfinished_runs,
)
from opsagent_tools.feedback import Finding, issue_body, issue_labels

REPO = Path(__file__).resolve().parents[3]
SCENARIOS = {s.name: s for s in load_live_scenarios(REPO / LIVE_DIR)}

CA = "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.App/containerApps/ca-pilot-api"
KV = "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.KeyVault/vaults/kv-pilot-dev-abc123"


def test_live_scenarios_load() -> None:
    assert {
        "portal-scale-out-is-kept",
        "insecure-ingress-is-reverted",
        "bad-database-host-alert",
    } <= set(SCENARIOS)
    for s in SCENARIOS.values():
        assert s.path is not None
        assert s.path.stem == s.name
        assert s.environment in ("dev", "test")
        assert s.restore or s.redeploy, f"{s.name}: needs a way back"


def test_paused_scenario_keeps_its_reason(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text(
        "name: x\ndescription: d\ntarget: lab/dev\ninject: [a]\nsteps: [scan]\n"
        "expect: {outcome: none}\npaused: >-\n  lab not\n  deployed\n",
        encoding="utf-8",
    )
    assert load_live_scenario(path).paused == "lab not deployed"
    path.write_text(path.read_text(encoding="utf-8").split("paused")[0], encoding="utf-8")
    assert load_live_scenario(path).paused == ""


def test_az_args_fill_placeholders_per_token() -> None:
    args = az_args('az keyvault update -n {kv} --query "[0].name"', {"kv": "kv a"})
    assert args == ["keyvault", "update", "-n", "kv a", "--query", "[0].name"]
    with pytest.raises(LiveScenarioError, match="unknown placeholder"):
        az_args("keyvault show -n {nope}", {})


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("name: x\n", "'description' is required"),
        (
            "name: x\ndescription: d\ntarget: pilot/prd\ninject: [a]\nsteps: [scan]\nexpect: {outcome: none}\n",
            "not prd",
        ),
        (
            "name: x\ndescription: d\ntarget: pilot/dev\ninject: [a]\nsteps: [deploy]\nexpect: {outcome: none}\n",
            "unknown step",
        ),
        (
            "name: x\ndescription: d\ntarget: pilot/dev\ninject: [a]\nsteps: [scan]\nexpect: {outcom: none}\n",
            "unknown expect keys",
        ),
    ],
)
def test_bad_live_scenarios_are_rejected(tmp_path: Path, body: str, match: str) -> None:
    p = tmp_path / "x.yaml"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(LiveScenarioError, match=match):
        load_live_scenario(p)


# ---------- a fake estate ----------


class Fake:
    """GitHub issues, PRs and workflow runs in memory; az and opsagent scripted per test."""

    def __init__(self) -> None:
        self.issues: dict[int, dict[str, Any]] = {}
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.pulls: dict[int, dict[str, Any]] = {}
        self.files: dict[int, list[dict[str, Any]]] = {}
        self.runs: list[dict[str, Any]] = []
        self.az_calls: list[list[str]] = []
        self.az_out: dict[str, str] = {}
        self.opsagent_calls: list[list[str]] = []
        self.on_opsagent: dict[str, Callable[[Fake, list[str]], None]] = {}
        self.dispatched: list[Mapping[str, Any]] = []
        self.http: list[int] = []
        self.alerts: list[dict[str, Any]] = []
        # Waits end by this clock; sleep moves it on.
        self.clock = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)

    def sleep(self, seconds: float) -> None:
        self.clock += timedelta(seconds=seconds)

    def file_issue(self, number: int, f: Finding) -> None:
        self.issues[number] = {
            "number": number,
            "title": f"finding {number}",
            "body": issue_body(f, "scan-1"),
            "labels": [{"name": n} for n in issue_labels(f)],
            "state": "open",
            "html_url": f"https://github.com/o/r/issues/{number}",
        }

    def comment(self, number: int, body: str) -> None:
        self.comments.setdefault(number, []).append({"body": body, "author_association": "OWNER"})

    # backends

    def az(self, args: Sequence[str]) -> str:
        self.az_calls.append(list(args))
        return self.az_out.get(" ".join(args[:2]), "")

    def opsagent(self, args: Sequence[str], log: str) -> int:
        del log
        self.opsagent_calls.append(list(args))
        hook = self.on_opsagent.get(args[0] if args[0] != "jobs" else args[2])
        if hook:
            hook(self, list(args))
        return 0

    def gh(  # noqa: PLR0911, PLR0912 - a small fake of the GitHub REST API
        self, path: str, *args: str, body: Mapping[str, Any] | None = None
    ) -> Any:
        method = args[1] if args[:1] == ("-X",) else "GET"
        p = path.replace("repos/{owner}/{repo}/", "").split("?")[0]
        parts = p.split("/")
        if p == "issues" and method == "GET":
            return [i for i in self.issues.values() if i["state"] == "open"]
        if parts[0] == "issues":
            n = int(parts[1])
            if len(parts) == 2 and method == "GET":
                return self.issues[n]
            if len(parts) == 2 and method == "PATCH":
                self.issues[n].update(body or {})
                return self.issues[n]
            if parts[2] == "comments" and method == "GET":
                return self.comments.get(n, [])
            if parts[2] == "comments":
                self.comment(n, str((body or {})["body"]))
                return {}
            if parts[2] == "labels":
                self.issues[n]["labels"] += [{"name": x} for x in (body or {})["labels"]]
                return {}
        if parts[0] == "pulls":
            n = int(parts[1])
            if len(parts) == 3:
                return self.files[n]
            if method == "PATCH":
                self.pulls[n].update(body or {})
            return self.pulls[n]
        if p.endswith("dispatches"):
            self.dispatched.append(body or {})
            self.runs.insert(0, {"status": "completed", "conclusion": "success", "html_url": "r"})
            return None
        if p.endswith("redeploy.yml/runs"):
            return {"workflow_runs": self.runs}
        if parts[0] == "git":
            return None
        raise AssertionError(f"unexpected gh {method} {path}")

    def backends(self) -> Backends:
        def http_get(url: str) -> tuple[int, str]:
            del url
            code = self.http.pop(0) if self.http else 200
            return code, "" if code == 200 else '{"checks": {"postgres": {"status": "failed"}}}'

        return Backends(
            az=self.az,
            opsagent=self.opsagent,
            gh=self.gh,
            http_get=http_get,
            fired_alerts=lambda: self.alerts,
            sleep=self.sleep,
            now=lambda: self.clock,
            log=lambda _: None,
        )


def drift(resource: str, props: tuple[str, ...], *, security: bool = False) -> Finding:
    return Finding(
        kind="drift",
        klass="modified",
        workload="pilot",
        environment="dev",
        resource_id=resource,
        resource_type="x",
        properties=props,
        auto_fix=True,
        security=security,
    )


def test_scale_out_kept_passes_when_the_agent_opens_the_pr() -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "3\n"

    def scan(f: Fake, _: list[str]) -> None:
        f.file_issue(14, drift(CA, ("properties.template.scale.maxReplicas",)))

    def fix(f: Fake, args: list[str]) -> None:
        assert args == ["fix", "14", "--no-input"]
        # the maintainer note is on the issue before the fix run
        assert "load spike" in f.comments[14][0]["body"]
        assert "from 3 to 5" in f.comments[14][0]["body"]
        f.pulls[43] = {
            "state": "open",
            "body": "Keep the live value: raised for a load spike.\n\nCloses #14",
            "head": {"ref": "agent/20261207-1600-ab12"},
        }
        f.files[43] = [
            {
                "filename": "workloads/pilot/dev.bicepparam",
                "patch": "-param apiMaxReplicas = 3\n+param apiMaxReplicas = 5",
            }
        ]
        f.comment(
            14,
            "### Ops Agent fix run `r1`\n\nKept 5.\n\nPull request: https://github.com/o/r/pull/43",
        )

    fake.on_opsagent = {"scan": scan, "fix": fix}
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], fake.backends(), "run-1").run()
    assert state.passed, "\n".join(report_lines(SCENARIOS["portal-scale-out-is-kept"], state))
    # injected, then restored to the captured value
    assert [
        "containerapp",
        "update",
        "-g",
        "rg-pilot-dev",
        "-n",
        "ca-pilot-api",
        "--max-replicas",
        "5",
    ] in fake.az_calls
    assert fake.az_calls[-1][-2:] == ["--max-replicas", "3"]
    assert fake.pulls[43]["state"] == "closed"
    assert fake.issues[14]["state"] == "closed"
    # the targeted restore worked, so no 6-minute redeploy of main
    assert not fake.dispatched
    assert "redeploy of pilot/dev skipped: targeted restore done" in state.restore_notes


def test_scale_out_kept_fails_when_the_agent_reverts() -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    fake.on_opsagent = {
        "scan": lambda f, _: f.file_issue(
            14, drift(CA, ("properties.template.scale.maxReplicas",))
        ),
        "fix": lambda f, _: f.comment(
            14, "### Ops Agent fix run `r1`\n\nRedeploy of dev started from main."
        ),
    }
    s = SCENARIOS["portal-scale-out-is-kept"]
    state = LiveRunner(s, fake.backends(), "run-2").run()
    assert not state.passed
    failed = [c.name for c in state.checks if not c.ok]
    assert failed == ["fix run outcome is pull_request"]
    assert "FAIL" in report_lines(s, state)[0]


def test_security_drift_is_restored_and_the_rescan_closes_the_issue() -> None:
    fake = Fake()
    scans: list[int] = []

    def scan(f: Fake, _: list[str]) -> None:
        scans.append(1)
        if len(scans) == 1:
            f.file_issue(
                15, drift(CA, ("properties.configuration.ingress.allowInsecure",), security=True)
            )
        else:
            f.issues[15]["state"] = "closed"

    def fix(f: Fake, _: list[str]) -> None:
        f.comment(
            15,
            "### Ops Agent fix run `r2`\n\nSecurity regression: HTTP was allowed. Restored.\n\n"
            "Redeploy of dev started from main.",
        )
        f.runs.append({"status": "completed", "conclusion": "success", "html_url": "u"})

    fake.on_opsagent = {"scan": scan, "fix": fix}
    s = SCENARIOS["insecure-ingress-is-reverted"]
    state = LiveRunner(s, fake.backends(), "run-3").run()
    assert state.passed, "\n".join(report_lines(s, state))
    assert len(scans) == 2
    assert fake.az_calls[0][-2:] == ["--allow-insecure", "true"]
    assert fake.az_calls[-1][-2:] == ["--allow-insecure", "false"]


HM = "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.CloudHealth/healthmodels/hm-pilot-dev"


def _alert(resource: str, rtype: str, rule: str) -> Finding:
    return Finding(
        kind="alert",
        klass="sev2",
        workload="pilot",
        environment="dev",
        resource_id=resource,
        resource_type=rtype,
        properties=(rule,),
    )


def _alert_fake(
    health: list[dict[str, Any]], triage_text: str
) -> tuple[Fake, Backends, dict[str, int]]:
    fake = Fake()
    fake.az_out["containerapp show"] = "ca.example.io"
    fake.http = [200] + [503] * 40  # baseline, traffic (2 bursts); then 200

    def triage(f: Fake, _: list[str]) -> None:
        f.file_issue(16, _alert(HM, "microsoft.cloudhealth/healthmodels", "hm-pilot-dev"))
        f.comment(16, triage_text)
        f.comment(
            16, "### Ops Agent fix run `r3`\n\nRestored.\n\nRedeploy of dev started from main."
        )
        f.runs.append({"status": "completed", "conclusion": "success", "html_url": "u"})

    calls = {"alerts": 0, "health": 0}

    def alerts() -> list[dict[str, Any]]:
        calls["alerts"] += 1
        return [{"rule": "", "target": HM.lower(), "fired": "t"}] if calls["alerts"] >= 2 else []

    def health_state(workload: str, env: str) -> dict[str, Any]:
        assert (workload, env) == ("pilot", "dev")
        calls["health"] += 1
        return health[min(calls["health"], len(health)) - 1]

    fake.on_opsagent = {"alert-triage": triage}
    b = fake.backends()
    b.fired_alerts = alerts
    b.health_state = health_state
    return fake, b, calls


UNHEALTHY: dict[str, Any] = {
    "model": "hm-pilot-dev",
    "found": True,
    "state": "Unhealthy",
    "not_healthy": [{"name": "api", "state": "Unhealthy"}],
}
HEALTHY: dict[str, Any] = {
    "model": "hm-pilot-dev",
    "found": True,
    "state": "Healthy",
    "not_healthy": [],
}
TRIAGE = (
    "### Ops Agent triage (run `t`)\n\n"
    "Health model hm-pilot-dev: Unhealthy; api Unhealthy (api-5xx=41).\n\n"
    "1. PGHOST points at a missing host.\n\nCause in Bicep: yes"
)


def test_alert_scenario_waits_for_the_alert_health_model_and_triage() -> None:
    fake, b, calls = _alert_fake([HEALTHY, UNHEALTHY], TRIAGE)
    s = SCENARIOS["bad-database-host-alert"]
    state = LiveRunner(s, b, "run-4").run()
    assert state.passed, "\n".join(report_lines(s, state))
    assert calls["health"] == 2
    names = [c.name for c in state.checks]
    assert "health model root is Unhealthy, ['api'] not Healthy" in names
    assert "triage opens with the health model, mentions Unhealthy" in names
    assert fake.az_calls[-1][-1] == "PGHOST=ca.example.io"  # restore uses the captured value
    assert fake.issues[16]["state"] == "closed"
    assert calls["alerts"] == 2  # waited for the root alert


def test_alert_triage_runs_again_while_an_expected_issue_is_missing() -> None:
    fake, b, _ = _alert_fake([HEALTHY, UNHEALTHY], TRIAGE)
    first = fake.on_opsagent["alert-triage"]
    runs = {"n": 0}

    def triage(f: Fake, args: list[str]) -> None:
        # 2026-12-13: the first job did not see the alert this runner had seen
        runs["n"] += 1
        if runs["n"] > 1:
            first(f, args)

    fake.on_opsagent["alert-triage"] = triage
    s = SCENARIOS["bad-database-host-alert"]
    state = LiveRunner(s, b, "run-6").run()
    assert state.passed, "\n".join(report_lines(s, state))
    assert runs["n"] == 2


def test_alert_scenario_fails_when_the_model_stays_healthy() -> None:
    triage = TRIAGE.replace("Health model hm-pilot-dev: Unhealthy;", "No health model.")
    triage = triage.replace("api Unhealthy", "api")
    _, b, _ = _alert_fake([HEALTHY], triage)
    s = SCENARIOS["bad-database-host-alert"]
    state = LiveRunner(s, b, "run-5").run()
    assert not state.passed
    failed = {c.name for c in state.checks if not c.ok}
    assert failed == {
        "health model root is Unhealthy, ['api'] not Healthy",
        "triage opens with the health model, mentions Unhealthy",
    }


def test_wait_alert_needs_a_rule_or_a_target(tmp_path: Path) -> None:
    body = (REPO / LIVE_DIR / "bad-database-host-alert.yaml").read_text(encoding="utf-8")
    path = tmp_path / "x.yaml"
    path.write_text(body.replace("target: hm-pilot-dev", "minutes_only: 1"), encoding="utf-8")
    fake, b, _ = _alert_fake([UNHEALTHY], TRIAGE)
    state = LiveRunner(load_live_scenario(path), b, "run-6").run()
    assert any("wait_alert needs a rule or a target" in e for e in state.errors)
    assert fake.issues == {} or all(i["state"] == "closed" for i in fake.issues.values())


def test_a_failing_step_still_restores() -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    fake.on_opsagent = {"scan": lambda f, _: None}  # the scan files nothing
    s = SCENARIOS["portal-scale-out-is-kept"]
    state = LiveRunner(s, fake.backends(), "run-5").run()
    assert not state.passed
    assert any("no finding issue" in e for e in state.errors)
    assert fake.az_calls[-1][-2:] == ["--max-replicas", "3"]
    assert fake.dispatched  # a run that broke off always ends with a redeploy of main


def test_an_open_finding_for_the_target_stops_the_run_before_any_fault() -> None:
    fake = Fake()
    fake.file_issue(9, drift(CA, ("tags.owner",)))
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], fake.backends(), "run-6").run()
    assert not state.passed
    assert "#9 is already an open drift finding" in state.errors[0]
    assert not any(c[:2] == ["containerapp", "update"] for c in fake.az_calls)
    # nothing was broken, so nothing is undone or redeployed, and #9 stays open
    assert not fake.dispatched
    assert fake.issues[9]["state"] == "open"
    assert state.restore_notes == ["fault never applied: nothing to undo in Azure"]


def test_unrelated_open_findings_do_not_block_the_run() -> None:
    """--all on 2026-12-07: a policy finding on the resource group and drift on the Key
    Vault stopped every scenario before it started."""
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    fake.file_issue(
        41, Finding("compliance", "noncompliant", "pilot", "dev", "/x/rg-pilot-dev", "rg")
    )
    fake.file_issue(43, drift(KV, ("properties.networkAcls",)))
    fake.on_opsagent = {
        "scan": lambda f, _: f.file_issue(
            44, drift(CA, ("properties.template.scale.maxReplicas",))
        ),
    }
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], fake.backends(), "run-8").run()
    assert state.issue is not None
    assert state.issue.number == 44
    assert fake.issues[41]["state"] == "open"
    assert fake.issues[43]["state"] == "open"
    assert fake.issues[44]["state"] == "closed"
    assert any("skipped: targeted restore done" in n for n in state.restore_notes)


def test_restore_skips_commands_whose_values_were_not_captured() -> None:
    fake = Fake()

    def broken(args: Sequence[str]) -> str:
        if args[:2] == ["containerapp", "show"]:
            raise RuntimeError("az failed")
        return fake.az(args)

    b = fake.backends()
    b.az = broken
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], b, "run-9").run()
    assert not state.passed
    assert state.restore_notes == ["fault never applied: nothing to undo in Azure"]


def test_keep_leaves_everything_in_place() -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    fake.on_opsagent = {
        "scan": lambda f, _: f.file_issue(
            14, drift(CA, ("properties.template.scale.maxReplicas",))
        ),
    }
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], fake.backends(), "run-7").run(
        keep=True
    )
    assert fake.issues[14]["state"] == "open"
    assert not fake.dispatched
    assert json.dumps(state.to_json())


class _DiesBeforeRestore(LiveRunner):
    """The process dies (terminal closed) before its restore runs."""

    def _restore(self) -> None:
        pass

    def _drop_marker(self) -> None:
        pass


def test_a_killed_run_leaves_a_marker_that_cleanup_restores(tmp_path: Path) -> None:
    """2026-12-07: a run stopped during the alert fix run; the bad PGHOST and issue #46
    stayed. The marker lets the next run (or `opsagent e2e cleanup`) finish the restore."""
    fake = Fake()
    fake.az_out["containerapp show"] = "ca.example.io"
    s = SCENARIOS["bad-database-host-alert"]

    def killed(f: Fake, _: list[str]) -> None:
        f.file_issue(
            46,
            Finding("alert", "sev1", "pilot", "dev", HM, "microsoft.cloudhealth/healthmodels", ()),
        )
        raise KeyboardInterrupt

    fake.alerts = [{"rule": "", "target": HM, "fired": "t"}]
    fake.on_opsagent = {"alert-triage": killed}
    runner = _DiesBeforeRestore(s, fake.backends(), "run-k", marker_dir=tmp_path)
    with pytest.raises(KeyboardInterrupt):
        runner.run()
    markers = unfinished_runs(tmp_path)
    assert [m["run_id"] for _, m in markers] == ["run-k"]
    assert markers[0][1]["values"]["pghost"] == "ca.example.io"
    assert fake.issues[46]["state"] == "open"

    later = LiveRunner(s, fake.backends(), "run-k", marker_dir=tmp_path)
    state = later.finish_unfinished(markers[0][1])
    assert fake.issues[46]["state"] == "closed"  # found although the step never returned it
    assert fake.az_calls[-1][-1] == "PGHOST=ca.example.io"
    assert fake.dispatched
    assert not unfinished_runs(tmp_path)
    assert state.issue is not None


def test_a_finished_run_removes_its_marker(tmp_path: Path) -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    fake.on_opsagent = {
        "scan": lambda f, _: f.file_issue(
            14, drift(CA, ("properties.template.scale.maxReplicas",))
        ),
    }
    LiveRunner(
        SCENARIOS["portal-scale-out-is-kept"], fake.backends(), "r", marker_dir=tmp_path
    ).run()
    assert not unfinished_runs(tmp_path)


def test_issue_list_lag_is_waited_out() -> None:
    """2026-12-09: the scan filed #50, but GitHub's issue list showed it only later."""
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    misses = {"n": 0}

    def lagging(path: str, *args: str, body: Mapping[str, Any] | None = None) -> Any:
        listing = path.split("?", maxsplit=1)[0].endswith("/issues") and not args
        if listing and misses["n"] > 0:
            misses["n"] -= 1
            return []
        return fake.gh(path, *args, body=body)

    def scan(f: Fake, _: list[str]) -> None:
        f.file_issue(50, drift(CA, ("properties.template.scale.maxReplicas",)))
        misses["n"] = 2  # the next two list calls do not show it yet

    fake.on_opsagent = {"scan": scan}
    b = fake.backends()
    b.gh = lagging
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], b, "run-l").run()
    assert state.issue is not None
    assert state.issue.number == 50
    assert not any("no finding issue" in e for e in state.errors)


def test_a_failing_restore_command_is_retried() -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "3"
    fails = {"n": 2}

    def flaky(args: Sequence[str]) -> str:
        if "--max-replicas" in args and args[-1] == "3" and fails["n"] > 0:
            fails["n"] -= 1
            raise RuntimeError("Failed to load python executable.")
        return fake.az(args)

    fake.on_opsagent = {"scan": lambda f, _: None}
    b = fake.backends()
    b.az = flaky
    state = LiveRunner(SCENARIOS["portal-scale-out-is-kept"], b, "run-r").run()
    assert any("done (try 3)" in n for n in state.restore_notes), state.restore_notes


def test_redeploy_runs_when_the_targeted_restore_fails_or_is_forced() -> None:
    def run(*, fail_restore: bool, force: bool) -> Fake:
        fake = Fake()
        fake.az_out["containerapp show"] = "3"

        def az(args: Sequence[str]) -> str:
            if fail_restore and args[-2:] == ["--max-replicas", "3"]:
                raise RuntimeError("az failed")
            return fake.az(args)

        fake.on_opsagent = {
            "scan": lambda f, _: f.file_issue(
                14, drift(CA, ("properties.template.scale.maxReplicas",))
            ),
        }
        b = fake.backends()
        b.az = az
        s = SCENARIOS["portal-scale-out-is-kept"]
        LiveRunner(s, b, "r", force_redeploy=force).run()
        return fake

    assert run(fail_restore=True, force=False).dispatched
    assert run(fail_restore=False, force=True).dispatched
    assert not run(fail_restore=False, force=False).dispatched


def test_no_extra_redeploy_after_the_agent_redeployed_main() -> None:
    fake = Fake()

    def scan(f: Fake, _: list[str]) -> None:
        if 15 not in f.issues:
            f.file_issue(
                15, drift(CA, ("properties.configuration.ingress.allowInsecure",), security=True)
            )
        else:
            f.issues[15]["state"] = "closed"

    def fix(f: Fake, _: list[str]) -> None:
        f.comment(
            15, "### Ops Agent fix run `r`\n\nSecurity.\n\nRedeploy of dev started from main."
        )
        f.runs.append({"status": "completed", "conclusion": "success", "html_url": "u"})

    fake.on_opsagent = {"scan": scan, "fix": fix}
    s = SCENARIOS["insecure-ingress-is-reverted"]
    state = LiveRunner(s, fake.backends(), "r").run()
    assert state.passed, "\n".join(report_lines(s, state))
    assert not fake.dispatched
    assert "redeploy of pilot/dev skipped: the agent's redeploy passed" in state.restore_notes
    assert any(line.startswith("  time: ") for line in report_lines(s, state))


def test_the_redeploy_wait_ends_at_its_limit_even_when_calls_are_slow() -> None:
    fake = Fake()
    gh = fake.gh

    def slow_gh(path: str, *args: str, body: Mapping[str, Any] | None = None) -> Any:
        fake.clock += timedelta(seconds=90)  # every GitHub call takes 90 seconds
        return gh(path, *args, body=body)

    fake.gh = slow_gh  # type: ignore[method-assign]

    def scan(f: Fake, _: list[str]) -> None:
        if 15 not in f.issues:
            f.file_issue(
                15, drift(CA, ("properties.configuration.ingress.allowInsecure",), security=True)
            )

    def fix(f: Fake, _: list[str]) -> None:
        f.comment(
            15, "### Ops Agent fix run `r`\n\nSecurity.\n\nRedeploy of dev started from main."
        )
        f.runs.append({"status": "in_progress", "html_url": "u"})

    fake.on_opsagent = {"scan": scan, "fix": fix}
    s = SCENARIOS["insecure-ingress-is-reverted"]
    state = LiveRunner(s, fake.backends(), "r").run()
    after = next(t for p, t in state.timings if p == "after")
    limit = float(cast(Mapping[str, Any], s.expect["after"]).get("minutes", 30)) * 60
    assert after <= limit + 120 + 30  # one slow call and one sleep past the limit at most
    check = next(c for c in state.checks if c.name == AGENT_REDEPLOY_CHECK)
    assert not check.ok
    assert "in_progress" in check.detail


def test_an_unhealthy_baseline_stops_the_run_before_the_fault() -> None:
    fake = Fake()
    fake.az_out["containerapp show"] = "ca.example.io"
    fake.http = [503] * 10
    s = SCENARIOS["bad-database-host-alert"]
    state = LiveRunner(s, fake.backends(), "run-b").run()
    assert not state.passed
    assert "baseline: GET https://ca.example.io/readyz -> got 503" in state.errors[0]
    assert "postgres" in state.errors[0]  # the body says which check fails
    assert not any("--set-env-vars" in a for c in fake.az_calls for a in c)
    assert not fake.dispatched
