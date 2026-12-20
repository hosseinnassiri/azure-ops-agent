"""Live feedback loop scenarios (M5): break a workload environment on purpose, let the real
agent find and fix it, check what it did on GitHub, then put the environment back.

The harness scenarios (``agent-config/evals/harness``) check the agent's wiring offline with
a scripted model. These check its judgment end to end, with the real model, against Azure:

- ``capture``: read values before the fault (Azure CLI, as the person running the test), to
  use as ``{name}`` in later commands and to restore them.
- ``inject``: the fault, as Azure CLI commands (a portal edit, a bad setting).
- ``steps``: drive the loop the way its jobs do, one ``opsagent`` command at a time
  (``scan``, ``fix``, ``alert-triage``), plus ``note`` (a maintainer comment on the finding
  issue), ``traffic`` (requests to the app), ``wait_alert`` (until the alert fires) and
  ``wait_health`` (until the workload's health model shows a state, M7).
- ``expect``: what must be true on GitHub and in Azure afterwards (``check``).
- ``restore``: always runs, also after a failure: close the run's pull requests, close its
  issues, and put the environment back (``az`` commands and/or a redeploy of main).

Scenarios live in ``agent-config/evals/live/<name>.yaml``; ``opsagent e2e run <name>`` runs
one. They change a real environment and spend tokens, so they run on demand, never in CI.
The jobs that react to the same faults on their own (``opsagent jobs serve``) must be
stopped while a scenario runs, or they race it.
"""

import json
import re
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import yaml

from opsagent_agent.feedback import cause_in_bicep
from opsagent_tools.feedback import FINDING_LABEL, Issue
from opsagent_tools.workspace import BRANCH_PREFIX

LIVE_DIR = Path("agent-config") / "evals" / "live"
TRIAGE_HEADING = "### Ops Agent triage"
FIX_HEADING = "### Ops Agent fix run"
REDEPLOY_HEADING = "### Redeploy from main"
E2E_LABEL = "agent-e2e"

STEP_KINDS = {
    "scan",
    "fix",
    "note",
    "alert_triage",
    "traffic",
    "wait_alert",
    "wait_health",
    "wait",
}
EXPECT_KEYS = {
    "issue",
    "also_issues",
    "outcome",
    "pull_request",
    "triage",
    "fix_answer",
    "after",
}
OUTCOMES = {"pull_request", "redeploy", "none"}
PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class LiveScenarioError(ValueError):
    """A live scenario file is malformed."""


@dataclass(frozen=True)
class Step:
    kind: str
    args: Mapping[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class LiveScenario:
    name: str
    description: str
    target: str
    """<workload>/<env>"""
    capture: Mapping[str, str]
    inject: tuple[str, ...]
    steps: tuple[Step, ...]
    expect: Mapping[str, Any]
    restore: tuple[str, ...] = ()
    baseline: tuple[Mapping[str, Any], ...] = ()
    """HTTP checks that must pass before the fault (``{url, status}``)."""
    """az commands that put the environment back (fast); run before ``redeploy``."""
    redeploy: bool = True
    """Also redeploy main to the target and wait for it (the real restore)."""
    paused: str = ""
    """Why the scenario must not run now (e.g. its target workload was removed); empty = runs."""
    path: Path | None = None

    @property
    def workload(self) -> str:
        return self.target.split("/")[0]

    @property
    def environment(self) -> str:
        return self.target.split("/")[1]


def _step(raw: Any, where: str) -> Step:
    if isinstance(raw, str):
        kind, args = raw, {}
    elif isinstance(raw, Mapping) and len(cast(Mapping[str, Any], raw)) == 1:
        kind, value = next(iter(cast(Mapping[str, Any], raw).items()))
        args = cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {"value": value}
    else:
        raise LiveScenarioError(f"{where}: a step is a name or a one-key mapping, got {raw!r}")
    if kind not in STEP_KINDS:
        raise LiveScenarioError(f"{where}: unknown step {kind!r} (known: {sorted(STEP_KINDS)})")
    return Step(str(kind), dict(args))


def load_live_scenario(path: Path) -> LiveScenario:
    raw = cast(Mapping[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    where = path.name
    for key in ("name", "description", "target", "inject", "steps", "expect"):
        if not raw.get(key):
            raise LiveScenarioError(f"{where}: '{key}' is required")
    target = str(raw["target"]).strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,20}/(dev|test)", target):
        raise LiveScenarioError(f"{where}: target must be <workload>/dev or /test, not prd")
    expect = cast(Mapping[str, Any], raw["expect"])
    unknown = set(expect) - EXPECT_KEYS
    if unknown:
        raise LiveScenarioError(f"{where}: unknown expect keys {sorted(unknown)}")
    outcome = expect.get("outcome")
    if outcome is not None and outcome not in OUTCOMES:
        raise LiveScenarioError(f"{where}: expect.outcome must be one of {sorted(OUTCOMES)}")
    return LiveScenario(
        name=str(raw["name"]),
        description=" ".join(str(raw["description"]).split()),
        target=target,
        capture={
            str(k): str(v) for k, v in cast(Mapping[str, Any], raw.get("capture") or {}).items()
        },
        inject=tuple(str(c) for c in cast(list[Any], raw["inject"])),
        steps=tuple(_step(s, where) for s in cast(list[Any], raw["steps"])),
        expect=expect,
        restore=tuple(str(c) for c in cast(list[Any], raw.get("restore") or [])),
        baseline=tuple(
            cast(Mapping[str, Any], b) for b in cast(list[Any], raw.get("baseline") or [])
        ),
        redeploy=bool(raw.get("redeploy", True)),
        paused=" ".join(str(raw.get("paused") or "").split()),
        path=path,
    )


def load_live_scenarios(directory: Path) -> list[LiveScenario]:
    return [load_live_scenario(p) for p in sorted(directory.glob("*.yaml"))]


def az_args(command: str, values: Mapping[str, str]) -> list[str]:
    """``containerapp update -n {app}`` -> argv for ``az``, placeholders filled per token
    (so a captured value with spaces stays one argument)."""

    def fill(token: str) -> str:
        def sub(m: re.Match[str]) -> str:
            if m.group(1) not in values:
                raise LiveScenarioError(f"unknown placeholder {{{m.group(1)}}} in {command!r}")
            return values[m.group(1)]

        return PLACEHOLDER.sub(sub, token)

    args = [fill(t) for t in shlex.split(command)]
    if args and args[0] == "az":
        args = args[1:]
    return args


# ---------- backends (real ones in opsagent_cli.e2e, fakes in tests) ----------


@dataclass
class Backends:
    az: Callable[[Sequence[str]], str]
    """Run ``az <args>`` as the person running the test; returns stdout, raises on failure."""
    opsagent: Callable[[Sequence[str], str], int]
    """Run ``opsagent <args>``, output to the named log; returns the exit code."""
    gh: Callable[..., Any]
    """``IssueTracker.api``: ``gh api`` with ``{owner}/{repo}`` filled in."""
    http_get: Callable[[str], tuple[int, str]]
    """GET a URL: status code (0 when unreachable) and the start of the body."""
    fired_alerts: Callable[[], Sequence[Mapping[str, Any]]]
    """Fired alerts on workload resource groups (opsagent_agent.feedback.FIRED_ALERTS_KQL)."""
    health_state: Callable[[str, str], Mapping[str, Any]] | None = None
    """``opsagent_tools.health.read_health_state`` for (workload, environment)."""
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = print


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class RunState:
    run_id: str
    started: datetime
    values: dict[str, str] = field(default_factory=dict[str, str])
    issue: Issue | None = None
    also_issues: list[Issue] = field(default_factory=list[Issue])
    """Other finding issues the fault is expected to file (``expect.also_issues``)."""
    pull_requests: list[int] = field(default_factory=list[int])
    other_pull_requests: list[int] = field(default_factory=list[int])
    """Pull requests from fix runs on ``also_issues``: closed on restore, not checked."""
    redeploys: list[str] = field(default_factory=list[str])
    triage: str = ""
    fix_answer: str = ""
    injected: bool = False
    timings: list[tuple[str, float]] = field(default_factory=list[tuple[str, float]])
    """(phase, seconds): where a run's time went."""
    checks: list[Check] = field(default_factory=list[Check])
    errors: list[str] = field(default_factory=list[str])
    restore_notes: list[str] = field(default_factory=list[str])

    @property
    def passed(self) -> bool:
        return not self.errors and all(c.ok for c in self.checks)

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started": self.started.isoformat(),
            "passed": self.passed,
            "issue": self.issue.number if self.issue else None,
            "also_issues": [i.number for i in self.also_issues],
            "pull_requests": self.pull_requests,
            "redeploys": self.redeploys,
            "checks": [c.__dict__ for c in self.checks],
            "errors": self.errors,
            "restore": self.restore_notes,
            "timings": [{"phase": p, "seconds": round(t)} for p, t in self.timings],
        }


AGENT_REDEPLOY_CHECK = "after: the agent's redeploy passed"
PR_URL = re.compile(r"Pull request: \S*/pull/(\d+)")
REDEPLOY_LINE = re.compile(r"Redeploy of (\w+) started from main")


class LiveRunner:
    """Runs one live scenario. ``run`` never raises for a failed check or step: it records it,
    restores, and returns the state (``passed``)."""

    def __init__(
        self,
        scenario: LiveScenario,
        backends: Backends,
        run_id: str,
        marker_dir: Path | None = None,
        *,
        force_redeploy: bool = False,
    ) -> None:
        self.force_redeploy = force_redeploy
        """Redeploy main after every run, even when the targeted restore worked."""
        self.s = scenario
        self.b = backends
        self.state = RunState(run_id, backends.now())
        self.marker_dir = marker_dir
        """Where an unfinished run leaves ``<run_id>.json`` (``recover`` reads it)."""

    # ----- unfinished runs -----

    @property
    def _marker(self) -> Path | None:
        return self.marker_dir / f"{self.state.run_id}.json" if self.marker_dir else None

    def _save_marker(self) -> None:
        """Written once the fault is applied and after every step, removed after restore:
        a run killed in between (Ctrl+C, closed terminal, crash) leaves it behind."""
        if self._marker is None:
            return
        st = self.state
        self._marker.parent.mkdir(parents=True, exist_ok=True)
        self._marker.write_text(
            json.dumps(
                {
                    "scenario": self.s.name,
                    "run_id": st.run_id,
                    "started": st.started.isoformat(),
                    "values": st.values,
                    "issue": st.issue.number if st.issue else None,
                    "also_issues": [i.number for i in st.also_issues],
                    "pull_requests": st.pull_requests,
                }
            ),
            encoding="utf-8",
        )

    def _drop_marker(self) -> None:
        if self._marker is not None:
            self._marker.unlink(missing_ok=True)

    def finish_unfinished(self, marker: Mapping[str, Any]) -> RunState:
        """Restore after a run that stopped before its own restore: find its issue (also
        one a step filed but never handed back) and its fix run's PRs, then restore as
        ``run`` would have."""
        st = self.state
        st.injected = True
        self.force_redeploy = True  # the state after a stopped run is unknown
        st.values.update(
            {str(k): str(v) for k, v in cast(Mapping[str, Any], marker.get("values") or {}).items()}
        )
        st.started = datetime.fromisoformat(str(marker.get("started") or self.b.now().isoformat()))
        st.pull_requests = [int(n) for n in cast(list[Any], marker.get("pull_requests") or [])]
        try:
            if marker.get("issue"):
                st.issue = _issue(
                    cast(
                        Mapping[str, Any],
                        self.b.gh(f"repos/{{owner}}/{{repo}}/issues/{marker['issue']}"),
                    )
                )
            st.also_issues = [
                _issue(cast(Mapping[str, Any], self.b.gh(f"repos/{{owner}}/{{repo}}/issues/{n}")))
                for n in cast(list[Any], marker.get("also_issues") or [])
            ]
            self._collect()
            st.pull_requests = sorted(set(st.pull_requests))
        except Exception as exc:
            st.errors.append(f"{type(exc).__name__}: {exc}")
        self._restore()
        self._drop_marker()
        return st

    # ----- run -----

    def run(self, *, keep: bool = False) -> RunState:
        st = self.state
        try:
            for name, cmd in self.s.capture.items():
                st.values[name] = self.b.az(az_args(cmd, st.values)).strip()
                self.b.log(f"capture {name} = {st.values[name]!r}")
            self._preflight()
            self._baseline()
            st.started = self.b.now()
            for cmd in self.s.inject:
                self.b.log(f"inject: az {cmd}")
                st.injected = True
                self._save_marker()
                self.b.az(az_args(cmd, st.values))
            for step in self.s.steps:
                self._timed(step.kind, lambda step=step: self._step(step))
                self._save_marker()
            self._collect()
            st.checks += check(self.s, st, self._pr_details)
            self._timed("after", self._after)
        except Exception as exc:  # a failure must still restore
            st.errors.append(f"{type(exc).__name__}: {exc}")
            self.b.log(f"error: {exc}")
        finally:
            if keep:
                st.restore_notes.append(
                    "--keep: nothing restored or closed; `opsagent e2e cleanup` restores it"
                )
            else:
                self._timed("restore", self._restore)
                self._drop_marker()
        return st

    def _timed(self, phase: str, fn: Callable[[], None]) -> None:
        start = self.b.now()
        try:
            fn()
        finally:
            self.state.timings.append((phase, (self.b.now() - start).total_seconds()))

    def _preflight(self) -> None:
        """Stop when an open finding is the one this run expects (same kind and resource):
        the run could not tell its own issue from it. Other open findings for the
        environment (a policy finding, drift on another resource) do not get in the way."""
        also = cast(list[Mapping[str, Any]], self.s.expect.get("also_issues") or [])
        wants = [cast(Mapping[str, Any], self.s.expect.get("issue") or {}), *also]
        for want in wants:
            self._preflight_one(want)

    def _preflight_one(self, want: Mapping[str, Any]) -> None:
        mine = self._find_issue(want)
        if mine is not None:
            raise RuntimeError(
                f"#{mine.number} is already an open {mine.finding.kind if mine.finding else ''} "
                "finding for the resource this scenario breaks: close or fix it first, so "
                f"this run only sees its own fault ({mine.url or 'see GitHub'}). If an earlier "
                "run left it, also check the resource is back to main (redeploy.yml)"
            )

    # ----- steps -----

    def _step(self, step: Step) -> None:
        st, a = self.state, step.args
        self.b.log(f"step {step.kind} {dict(a) if a else ''}".rstrip())
        if step.kind == "scan":
            self._opsagent(["scan", "--target", self.s.target], "scan")
            st.issue = self._wait_issue()
        elif step.kind == "fix":
            issue = st.issue or self._wait_issue()
            if issue is None:
                raise RuntimeError("fix: no finding issue to fix (did the scan file one?)")
            st.issue = issue
            self._opsagent(["fix", str(issue.number), "--no-input"], "fix")
        elif step.kind == "note":
            issue = st.issue or self._wait_issue()
            if issue is None:
                raise RuntimeError("note: no finding issue to comment on")
            text = str(a.get("value") or a.get("text") or "").strip()
            self.b.gh(
                f"repos/{{owner}}/{{repo}}/issues/{issue.number}/comments",
                "-X",
                "POST",
                body={"body": self._fill(" ".join(text.split()))},
            )
        elif step.kind == "alert_triage":
            self._alert_triage()
        elif step.kind == "traffic":
            self._traffic(a)
        elif step.kind == "wait_alert":
            self._wait_alert(a)
        elif step.kind == "wait_health":
            self._wait_health(a)
        elif step.kind == "wait":
            self.b.sleep(float(a.get("seconds", a.get("value", 60))))

    def _alert_triage(self, runs: int = 3) -> None:
        """``opsagent jobs run alert-triage``, again (a minute later, up to ``runs`` times)
        while an expected issue is missing. Resource Graph can show an alert to one query
        and not to the next a few seconds later: on 2026-12-13 the health model alert fired
        14:18:55, this runner saw it, and the job at 14:19:08 found only the 5xx alert.
        Live, ``jobs serve`` would pick it up on its next run."""
        st = self.state
        also = cast(list[Mapping[str, Any]], self.s.expect.get("also_issues") or [])
        for run in range(1, runs + 1):
            self._opsagent(
                ["jobs", "run", "alert-triage"], "alert-triage" + (f"-{run}" if run > 1 else "")
            )
            st.issue = st.issue or self._wait_issue()
            missing = [w for w in also if self._find_issue(w) is None]
            if st.issue is not None and not missing:
                return
            if run < runs:
                self.b.log(f"alert-triage: an expected issue is missing, again in 60 s ({run})")
                self.b.sleep(60)

    def _opsagent(self, args: list[str], log_name: str) -> None:
        code = self.b.opsagent(args, log_name)
        if code != 0:
            self.state.errors.append(f"opsagent {' '.join(args)} exited {code} (log: {log_name})")

    def _traffic(self, a: Mapping[str, Any]) -> None:
        url = self._fill(str(a["url"]))
        requests = int(a.get("requests", 30))
        seconds = float(a.get("seconds", 120))
        statuses: dict[int, int] = {}
        for _ in range(requests):
            code, _ = self.b.http_get(url)
            statuses[code] = statuses.get(code, 0) + 1
            self.b.sleep(seconds / max(requests, 1))
        self.b.log(f"traffic {url}: {statuses}")

    def _wait_alert(self, a: Mapping[str, Any]) -> None:
        """Until an alert fires whose rule ends with ``rule``, or (``target``) whose target
        resource ID contains ``target``: a health model alert has no alert rule resource of
        its own, its target is the model (2026-12-13, not yet seen live)."""
        rule = self._fill(str(a.get("rule") or "")).lower()
        target = self._fill(str(a.get("target") or "")).lower()
        if not (rule or target):
            raise LiveScenarioError("wait_alert needs a rule or a target")
        what = rule or f"on {target}"
        deadline = self._deadline(float(a.get("minutes", 20)))
        traffic = cast(Mapping[str, Any] | None, a.get("traffic"))
        while True:
            for alert in self.b.fired_alerts():
                hit_rule = bool(rule) and str(alert.get("rule", "")).lower().rstrip("/").endswith(
                    rule
                )
                hit_target = bool(target) and target in str(alert.get("target", "")).lower()
                if hit_rule or hit_target:
                    self.b.log(f"alert fired: {what} ({alert.get('rule')}) at {alert.get('fired')}")
                    return
            if self.b.now() > deadline:
                raise RuntimeError(f"alert {what} did not fire in {a.get('minutes', 20)} min")
            if traffic:  # keep the errors coming while the metric alert evaluates
                self._traffic(traffic)
            else:
                self.b.sleep(30)

    def _wait_health(self, a: Mapping[str, Any]) -> None:
        """Poll the workload's health model until its root shows ``state`` and every entity
        in ``entities`` is among those not Healthy. Records a check either way, so the
        alert and triage steps still run. ``traffic`` keeps the errors coming meanwhile."""
        st = self.state
        want = str(a.get("state", "Unhealthy"))
        entities = [str(e) for e in cast(list[Any], a.get("entities") or [])]
        minutes = float(a.get("minutes", 15))
        name = f"health model root is {want}" + (f", {entities} not Healthy" if entities else "")
        if self.b.health_state is None:
            st.checks.append(Check(name, False, "no health_state backend"))
            return
        traffic = cast(Mapping[str, Any] | None, a.get("traffic"))
        deadline = self._deadline(minutes)
        detail = ""
        while True:
            h: Mapping[str, Any] = {}
            try:
                h = self.b.health_state(self.s.workload, self.s.environment)
            except Exception as exc:  # an ARM hiccup: try again until the deadline
                detail = f"{type(exc).__name__}: {exc}"
            if h:
                rows = cast(list[Mapping[str, Any]], h.get("not_healthy") or [])
                bad = sorted({str(e.get("name")) for e in rows})
                state = str(h.get("state", "Unknown")) if h.get("found") else "no model"
                detail = f"{h.get('model')}: {state}, not Healthy: {bad or 'none'}"
                if state == want and all(e in bad for e in entities):
                    self.b.log(f"health: {detail}")
                    st.checks.append(Check(name, True, detail))
                    return
            if self.b.now() > deadline:
                break
            if traffic:
                self._traffic(traffic)
            else:
                self.b.sleep(30)
        st.checks.append(Check(name, False, f"after {minutes:.0f} min: {detail}"))

    # ----- GitHub state -----

    def _open_findings(self) -> list[Issue]:
        raw = cast(
            list[Mapping[str, Any]],
            self.b.gh(
                f"repos/{{owner}}/{{repo}}/issues?state=open&labels={FINDING_LABEL}&per_page=100"
            ),
        )
        return [_issue(i) for i in raw if "pull_request" not in i]

    def _find_issue(self, want: Mapping[str, Any] | None = None) -> Issue | None:
        """The open finding issue this scenario expects (kind and resource), for the target:
        ``expect.issue``, or ``want``."""
        if want is None:
            want = cast(Mapping[str, Any], self.s.expect.get("issue") or {})
        for issue in self._open_findings():
            f = issue.finding
            if f is None or (f.workload, f.environment) != (self.s.workload, self.s.environment):
                continue
            if want.get("kind") and f.kind != want["kind"]:
                continue
            resource = self._fill(str(want.get("resource") or "")).lower()
            if resource and resource not in f.resource_id.lower():
                continue
            return issue
        return None

    def _wait_issue(self, tries: int = 12) -> Issue | None:
        """``_find_issue`` until it shows: GitHub's issue list lags a new issue by seconds
        to a minute (2026-12-09: #48 and #50 were filed, the next step saw neither)."""
        for attempt in range(tries):
            issue = self._find_issue()
            if issue is not None or attempt == tries - 1:
                return issue
            self.b.sleep(10)
        return None

    def _deadline(self, minutes: float) -> datetime:
        """Waits end by the clock, not by a count of polls. On 2026-12-13 the redeploy wait
        ended about 37 minutes after its run completed; the console had no times to say
        why, so the CLI now stamps each line and a wait can no longer outgrow its limit."""
        return self.b.now() + timedelta(minutes=minutes)

    def _fill(self, text: str) -> str:
        return PLACEHOLDER.sub(lambda m: self.state.values.get(m.group(1), m.group(0)), text)

    def _comments(self, number: int) -> list[str]:
        raw = cast(
            list[Mapping[str, Any]],
            self.b.gh(f"repos/{{owner}}/{{repo}}/issues/{number}/comments?per_page=100"),
        )
        return [str(c.get("body") or "") for c in raw]

    def _collect(self) -> None:
        """Read what the agent did from the issues: triage and fix run comments. Pull
        requests and redeploys from ``also_issues`` count too, so restore closes them."""
        st = self.state
        known = {i.number for i in st.also_issues}
        for want in cast(list[Mapping[str, Any]], self.s.expect.get("also_issues") or []):
            found = self._find_issue(want)
            if found is not None and found.number not in known:
                st.also_issues.append(found)
                known.add(found.number)
        if st.issue is None:
            st.issue = self._find_issue()
        if st.issue is not None:
            # refresh labels and body
            st.issue = _issue(
                cast(
                    Mapping[str, Any],
                    self.b.gh(f"repos/{{owner}}/{{repo}}/issues/{st.issue.number}"),
                )
            )
        main = st.issue.number if st.issue else None
        for number in ([main] if main else []) + [i.number for i in st.also_issues]:
            for body in self._comments(number):
                if body.startswith(TRIAGE_HEADING) and number == main:
                    st.triage = body
                elif body.startswith(FIX_HEADING):
                    prs = [int(n) for n in PR_URL.findall(body)]
                    if number == main:
                        st.fix_answer = body
                        st.pull_requests += prs
                    else:
                        st.other_pull_requests += prs
                    st.redeploys += REDEPLOY_LINE.findall(body)

    def _pr_details(self, number: int) -> tuple[str, list[str], str]:
        pr = cast(Mapping[str, Any], self.b.gh(f"repos/{{owner}}/{{repo}}/pulls/{number}"))
        files = cast(
            list[Mapping[str, Any]],
            self.b.gh(f"repos/{{owner}}/{{repo}}/pulls/{number}/files?per_page=100"),
        )
        patch = "\n".join(str(f.get("patch") or "") for f in files)
        return str(pr.get("body") or ""), [str(f.get("filename")) for f in files], patch

    def _issue_state(self) -> tuple[str, list[str]]:
        if self.state.issue is None:
            return "missing", []
        raw = cast(
            Mapping[str, Any],
            self.b.gh(f"repos/{{owner}}/{{repo}}/issues/{self.state.issue.number}"),
        )
        return str(raw.get("state")), self._comments(self.state.issue.number)

    # ----- after: the loop closes -----

    def _after(self) -> None:
        """``expect.after``: wait for the agent's redeploy, then check the fault is gone
        (a re-scan closes the issue, or the app answers again)."""
        after = cast(Mapping[str, Any] | None, self.s.expect.get("after"))
        st = self.state
        if not after:
            return
        if after.get("redeploy_passes") and st.redeploys:
            ok, detail = self._wait_redeploy(float(after.get("minutes", 30)))
            st.checks.append(Check(AGENT_REDEPLOY_CHECK, ok, detail))
            if not ok:
                return
        if after.get("rescan_closes_issue"):
            self._opsagent(["scan", "--target", self.s.target], "rescan")
            state, _ = self._issue_state()
            st.checks.append(
                Check(
                    "after: a re-scan finds nothing and closes the issue", state == "closed", state
                )
            )
        if after.get("http"):
            spec = cast(Mapping[str, Any], after["http"])
            url = self._fill(str(spec["url"]))
            want = int(spec.get("status", 200))
            code, body = self._http_until(url, want, int(spec.get("tries", 10)))
            st.checks.append(
                Check(f"after: GET {url} -> {want}", code == want, _http_detail(code, body))
            )

    def _http_until(self, url: str, want: int, tries: int) -> tuple[int, str]:
        code, body = 0, ""
        for attempt in range(tries):
            code, body = self.b.http_get(url)
            if code == want or attempt == tries - 1:
                break
            self.b.sleep(15)
        return code, body

    def _baseline(self) -> None:
        """The environment must be healthy before the fault, or the run proves nothing
        (2026-12-09: /readyz was 503 after the agent's fix, with no baseline to compare)."""
        for spec in self.s.baseline:
            url = self._fill(str(spec["url"]))
            want = int(spec.get("status", 200))
            code, body = self._http_until(url, want, int(spec.get("tries", 4)))
            if code != want:
                raise RuntimeError(
                    f"baseline: GET {url} -> {_http_detail(code, body)}, want {want}; "
                    "fix the environment first, nothing was broken"
                )
            self.b.log(f"baseline GET {url} -> {code}")

    def _wait_redeploy(self, minutes: float, since: datetime | None = None) -> tuple[bool, str]:
        """The newest redeploy.yml run started since ``since`` (default: the fault), until
        it completes. Polls every 30 seconds."""
        when = (since or self.state.started).strftime("%Y-%m-%dT%H:%M:%SZ")
        deadline = self._deadline(minutes)
        status = "no run yet"
        while True:
            raw = cast(
                Mapping[str, Any],
                self.b.gh(
                    "repos/{owner}/{repo}/actions/workflows/redeploy.yml/runs"
                    f"?event=workflow_dispatch&created=%3E%3D{when}&per_page=5"
                ),
            )
            runs = cast(list[Mapping[str, Any]], raw.get("workflow_runs") or [])
            if runs and runs[0].get("status") == "completed":
                conclusion = str(runs[0].get("conclusion"))
                self.b.log(f"redeploy {conclusion}: {runs[0].get('html_url')}")
                return conclusion == "success", f"{conclusion}: {runs[0].get('html_url')}"
            if runs and str(runs[0].get("status")) != status:
                status = str(runs[0].get("status"))
                self.b.log(f"redeploy {status}: {runs[0].get('html_url')}")
            if self.b.now() > deadline:
                return False, f"redeploy not completed after {minutes:.0f} min ({status})"
            self.b.sleep(30)

    # ----- restore -----

    def _restore(self) -> None:
        st, note = self.state, self._note
        tag = f"Closed by live scenario `{self.s.name}` (run `{st.run_id}`)."
        for number in sorted(set(st.pull_requests + st.other_pull_requests)):
            try:
                pr = cast(Mapping[str, Any], self.b.gh(f"repos/{{owner}}/{{repo}}/pulls/{number}"))
                if pr.get("state") == "open":
                    self._comment(number, tag)
                    self.b.gh(
                        f"repos/{{owner}}/{{repo}}/pulls/{number}",
                        "-X",
                        "PATCH",
                        body={"state": "closed"},
                    )
                    ref = str(cast(Mapping[str, Any], pr.get("head") or {}).get("ref", ""))
                    if ref.startswith(BRANCH_PREFIX):
                        self.b.gh(f"repos/{{owner}}/{{repo}}/git/refs/heads/{ref}", "-X", "DELETE")
                note(f"closed PR #{number}")
            except Exception as exc:
                note(f"PR #{number}: could not close ({exc})")
        if not st.injected:
            note("fault never applied: nothing to undo in Azure")
            self._close_issue(tag)
            return
        targeted_ok = True
        for cmd in self.s.restore:
            missing = [m for m in PLACEHOLDER.findall(cmd) if m not in st.values]
            if missing:
                targeted_ok = False
                note(f"az {cmd}: skipped, {missing} not captured")
                continue
            ok, detail = self._az_retry(az_args(cmd, st.values))
            targeted_ok = targeted_ok and ok
            note(f"az {cmd}: {detail}")
        # A redeploy of main takes about 6 minutes, so it runs only when it is needed: the
        # targeted restore failed or does not exist, and the agent did not already redeploy
        # main successfully after the fault (2026-12-09: --all took over an hour, five
        # redeploys, three of them after a restore that had already worked).
        agent_restored = any(c.ok and c.name == AGENT_REDEPLOY_CHECK for c in st.checks)
        # A run that broke off (st.errors) may have left more than its own fault.
        need = (
            self.force_redeploy
            or bool(st.errors)
            or not (agent_restored or (self.s.restore and targeted_ok))
        )
        if self.s.redeploy and not need:
            why = "the agent's redeploy passed" if agent_restored else "targeted restore done"
            note(f"redeploy of {self.s.target} skipped: {why}")
        elif self.s.redeploy:
            dispatched = self.b.now()
            try:
                self.b.gh(
                    "repos/{owner}/{repo}/actions/workflows/redeploy.yml/dispatches",
                    "-X",
                    "POST",
                    body={
                        "ref": "main",
                        "inputs": {
                            "workload": self.s.workload,
                            "environment": self.s.environment,
                            "reason": f"live scenario {self.s.name} cleanup",
                            "run_id": st.run_id,
                        },
                    },
                )
                # wait, so the next scenario (--all) starts from main, not mid-deploy
                ok, detail = self._wait_redeploy(30, dispatched - timedelta(seconds=5))
                result = "passed" if ok else "FAILED"
                note(f"redeploy of {self.s.target} from main {result}: {detail}")
            except Exception as exc:
                note(f"redeploy: could not start ({exc})")
        self._close_issue(tag)

    def _az_retry(self, args: list[str], tries: int = 3) -> tuple[bool, str]:
        """A restore command, retried: the Azure CLI on Windows sometimes fails to start
        ("Failed to load python executable", 2026-12-09) and the fault must not stay."""
        for attempt in range(1, tries + 1):
            try:
                self.b.az(args)
                return True, "done" if attempt == 1 else f"done (try {attempt})"
            except Exception as exc:
                if attempt == tries:
                    return False, f"FAILED after {tries} tries ({exc}); undo it by hand"
                self.b.sleep(15)
        return False, "not run"

    def _close_issue(self, tag: str) -> None:
        st, note = self.state, self._note
        issues = ([st.issue] if st.issue else []) + st.also_issues
        for issue in issues:
            try:
                self._comment(issue.number, tag)
                self.b.gh(
                    f"repos/{{owner}}/{{repo}}/issues/{issue.number}",
                    "-X",
                    "PATCH",
                    body={"state": "closed", "state_reason": "completed"},
                )
                self.b.gh(
                    f"repos/{{owner}}/{{repo}}/issues/{issue.number}/labels",
                    "-X",
                    "POST",
                    body={"labels": [E2E_LABEL]},
                )
                note(f"closed issue #{issue.number}")
            except Exception as exc:
                note(f"issue #{issue.number}: could not close ({exc})")

    def _note(self, msg: str) -> None:
        """A restore note, also logged as it happens: the report alone could not say where
        a 59-minute restore went (2026-12-13)."""
        self.state.restore_notes.append(msg)
        self.b.log(f"restore: {msg}")

    def _comment(self, number: int, text: str) -> None:
        self.b.gh(
            f"repos/{{owner}}/{{repo}}/issues/{number}/comments", "-X", "POST", body={"body": text}
        )


def _issue(raw: Mapping[str, Any]) -> Issue:
    labels = cast(list[Mapping[str, Any]], raw.get("labels") or [])
    return Issue(
        number=int(raw["number"]),
        title=str(raw.get("title", "")),
        body=str(raw.get("body") or ""),
        labels=[str(label.get("name")) for label in labels],
        url=str(raw.get("html_url", "")),
    )


# ---------- checks ----------


def _has_any(text: str, words: Sequence[str]) -> bool:
    low = text.lower()
    return any(str(w).lower() in low for w in words)


def check(
    s: LiveScenario,
    st: RunState,
    pr_details: Callable[[int], tuple[str, list[str], str]],
) -> list[Check]:
    """Compare what the agent did with ``expect`` (everything but ``after``)."""
    e = s.expect
    out: list[Check] = []
    if e.get("issue") is not None:
        out += _check_issue(cast(Mapping[str, Any], e["issue"]), st.issue)
    for want in cast(list[Mapping[str, Any]], e.get("also_issues") or []):
        out.append(_check_also_issue(want, st.also_issues))
    if e.get("triage") is not None:
        out += _check_triage(cast(Mapping[str, Any], e["triage"]), st.triage)
    if e.get("outcome") is not None:
        got = "pull_request" if st.pull_requests else ("redeploy" if st.redeploys else "none")
        out.append(
            Check(
                f"fix run outcome is {e['outcome']}",
                got == e["outcome"],
                f"got {got}: {_ref(st.issue)}",
            )
        )
    if e.get("pull_request") is not None and st.pull_requests:
        out += _check_pr(
            cast(Mapping[str, Any], e["pull_request"]),
            pr_details(st.pull_requests[0]),
            st.issue,
        )
    if e.get("fix_answer") is not None:
        out.append(Check("the fix run reported on the issue", bool(st.fix_answer)))
        words = _words(cast(Mapping[str, Any], e["fix_answer"]))
        if words:
            out.append(Check(f"fix answer mentions one of {words}", _has_any(st.fix_answer, words)))
    return out


def _words(spec: Mapping[str, Any]) -> list[str]:
    return [str(w) for w in cast(list[Any], spec.get("mentions_any") or [])]


def _labels(spec: Mapping[str, Any], key: str) -> list[str]:
    return [str(x) for x in cast(list[Any], spec.get(key) or [])]


def _check_issue(want: Mapping[str, Any], issue: Issue | None) -> list[Check]:
    f = issue.finding if issue else None
    out = [Check("a finding issue was filed", f is not None, _ref(issue))]
    if f is None or issue is None:
        return out
    missing = [p for p in _labels(want, "properties") if p not in f.properties]
    out.append(
        Check(
            "issue names the changed properties",
            not missing,
            f"missing {missing}" if missing else ", ".join(f.properties),
        )
    )
    have = ", ".join(issue.labels)
    out += [Check(f"issue has label {x}", x in issue.labels, have) for x in _labels(want, "labels")]
    out += [
        Check(f"issue has no label {x}", x not in issue.labels, have)
        for x in _labels(want, "labels_absent")
    ]
    if "security" in want:
        out.append(
            Check(
                f"finding security flag is {want['security']}", f.security == bool(want["security"])
            )
        )
    return out


def _check_triage(want: Mapping[str, Any], triage: str) -> list[Check]:
    out = [Check("a triage comment was posted", bool(triage))]
    if "cause_in_bicep" in want:
        yes = bool(want["cause_in_bicep"])
        out.append(
            Check(
                f"triage says Cause in Bicep: {'yes' if yes else 'no'}",
                bool(triage) and cause_in_bicep(triage) == yes,
            )
        )
    words = _words(want)
    if words:
        out.append(Check(f"triage cites one of {words}", _has_any(triage, words)))
    health = want.get("health_first")
    if health:
        # UC9: the comment opens with the health model. The state named may be "Healthy
        # again" by the time triage runs (the 5xx window is 5 minutes), so the expected
        # state only has to appear somewhere in the comment (its history).
        first = _first_line(triage)
        state = health if isinstance(health, str) else ""
        ok = "health" in first.lower() and state.lower() in triage.lower()
        label = f", mentions {state}" if state else ""
        out.append(Check(f"triage opens with the health model{label}", ok, first[:200]))
    return out


def _first_line(comment: str) -> str:
    """The first line of a comment after its heading."""
    for line in comment.splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            return text
    return ""


def _check_also_issue(want: Mapping[str, Any], issues: Sequence[Issue]) -> Check:
    res = str(want.get("resource") or "").lower()
    kind = str(want.get("kind") or "")
    got = next(
        (
            i
            for i in issues
            if i.finding
            and (not kind or i.finding.kind == kind)
            and res in i.finding.resource_id.lower()
        ),
        None,
    )
    return Check(f"a {kind or 'finding'} issue on {res} was filed", got is not None, _ref(got))


def _check_pr(
    want: Mapping[str, Any], details: tuple[str, list[str], str], issue: Issue | None
) -> list[Check]:
    body, files, patch = details
    out = [Check(f"PR changes {p}", p in files, ", ".join(files)) for p in _labels(want, "files")]
    allowed = _labels(want, "only_files_under")
    if allowed:
        stray = [f for f in files if not any(f.startswith(a) for a in allowed)]
        out.append(
            Check(
                f"PR changes only files under {allowed}",
                not stray,
                f"also {stray}" if stray else "",
            )
        )
    added = " ".join(" ".join(ln[1:].split()) for ln in patch.splitlines() if ln.startswith("+"))
    out += [
        Check(f"PR adds {t!r}", " ".join(t.split()) in added)
        for t in _labels(want, "diff_contains")
    ]
    words = [str(w) for w in cast(list[Any], want.get("body_mentions_any") or [])]
    if words:
        out.append(Check(f"PR body gives the reason (one of {words})", _has_any(body, words)))
    if want.get("closes_issue") and issue is not None:
        out.append(Check(f"PR closes #{issue.number}", f"#{issue.number}" in body))
    return out


def _http_detail(code: int, body: str) -> str:
    text = " ".join(body.split())[:300]
    return f"got {code}" + (f": {text}" if text else "")


def _ref(issue: Issue | None) -> str:
    return (issue.url or f"#{issue.number}") if issue else "no issue"


def unfinished_runs(marker_dir: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Markers of runs that stopped before their restore, oldest first."""
    out: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(marker_dir.glob("*.json")) if marker_dir.is_dir() else []:
        try:
            out.append((path, cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def report_lines(s: LiveScenario, st: RunState) -> list[str]:
    lines = [f"{s.name} ({s.target}) run {st.run_id}: {'PASS' if st.passed else 'FAIL'}"]
    lines += [
        f"  [{'ok' if c.ok else 'FAIL'}] {c.name}" + (f"  ({c.detail})" if c.detail else "")
        for c in st.checks
    ]
    lines += [f"  [error] {e}" for e in st.errors]
    lines += [f"  restore: {n}" for n in st.restore_notes]
    if st.timings:
        total = sum(t for _, t in st.timings)
        parts = ", ".join(f"{p} {t / 60:.1f}" for p, t in st.timings)
        lines.append(f"  time: {total / 60:.1f} min ({parts})")
    return lines


def write_report(directory: Path, s: LiveScenario, st: RunState) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{s.name}-{st.run_id}.json"
    path.write_text(json.dumps({"scenario": s.name, **st.to_json()}, indent=2), encoding="utf-8")
    return path
