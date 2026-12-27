import io
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from typer.testing import CliRunner

import opsagent_cli
from opsagent_agent.jobs import Job, Scheduler
from opsagent_cli import agent, feedback, main

runner = CliRunner()


def _patch_get(monkeypatch: pytest.MonkeyPatch, response: httpx.Response) -> None:
    def fake_get(url: str, timeout: float) -> httpx.Response:
        del timeout
        response.request = httpx.Request("GET", url)
        return response

    monkeypatch.setattr(httpx, "get", fake_get)


def test_health_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get(monkeypatch, httpx.Response(200, json={"status": "ok"}))
    result = runner.invoke(main.app, ["health", "--api-url", "http://x"])
    assert result.exit_code == 0
    assert "ok" in result.output


def test_health_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get(monkeypatch, httpx.Response(503))
    result = runner.invoke(main.app, ["health", "--api-url", "http://x"])
    assert result.exit_code == 1


def test_version_shows_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get(monkeypatch, httpx.Response(200, json={"version": "0.1.0", "region": None}))
    result = runner.invoke(main.app, ["version"])
    assert result.exit_code == 0
    assert "region: (not set)" in result.output


def test_graph_sync_needs_a_subscription(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AZURE_SUBSCRIPTION_ID", raising=False)
    result = runner.invoke(main.app, ["graph", "sync"])
    assert result.exit_code == 2
    assert "AZURE_SUBSCRIPTION_ID" in result.output


def test_graph_help_lists_commands() -> None:
    result = runner.invoke(main.app, ["graph", "--help"])
    assert result.exit_code == 0
    assert "migrate" in result.output
    assert "sync" in result.output


def test_answer_for_opa_and_hitl(monkeypatch: pytest.MonkeyPatch) -> None:
    def yes(*_a: object, **_k: object) -> bool:
        return True

    monkeypatch.setattr("typer.confirm", yes)
    assert agent.answer_for({"type": "approval"}, no_input=False) == {"decision": "approve"}
    hitl = agent.answer_for({"action_requests": [{}, {}]}, no_input=False)
    assert hitl == {"decisions": [{"type": "approve"}, {"type": "approve"}]}
    rejected = agent.answer_for({"type": "approval"}, no_input=True)
    assert rejected["decision"] == "reject"


def test_ask_setup_error_is_one_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPSAGENT_FOUNDRY_ENDPOINT", raising=False)
    result = runner.invoke(main.app, ["ask", "hi"])
    assert result.exit_code == 1
    assert "error: OPSAGENT_FOUNDRY_ENDPOINT is not set" in result.output
    assert "Traceback" not in result.output


def test_stdout_is_utf8_even_on_a_legacy_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    opsagent_cli._utf8_stdio()  # pyright: ignore[reportPrivateUsage]
    sys.stdout.write("Here\u2019s")
    sys.stdout.flush()
    assert raw.getvalue() == "Here\u2019s".encode()


def test_jobs_serve_once_starts_due_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "agent-config").mkdir()
    (tmp_path / "agent-config" / "jobs.yaml").write_text(
        "jobs:\n  - name: alert-triage\n    cron: '* * * * *'\n"
    )
    launched: list[tuple[str, Path]] = []

    class Proc:
        def poll(self) -> int | None:
            return None

        def kill(self) -> None:
            pass

    def launch(job: object, log_path: Path, _args: object = ()) -> Proc:
        launched.append((getattr(job, "name", ""), log_path))
        return Proc()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(feedback, "_launch", launch)
    result = runner.invoke(main.app, ["jobs", "serve", "--once"])
    assert result.exit_code == 0, result.output
    assert [name for name, _ in launched] == ["alert-triage"]
    assert launched[0][1].parent == tmp_path / ".opsagent" / "logs"
    assert (tmp_path / ".opsagent" / "jobs-state.json").exists()


def test_jobs_serve_rejects_unknown_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "agent-config").mkdir()
    (tmp_path / "agent-config" / "jobs.yaml").write_text(
        "jobs:\n  - name: nope\n    cron: '* * * * *'\n"
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main.app, ["jobs", "serve", "--once"])
    assert result.exit_code != 0
    assert "unknown jobs" in result.output


def test_jobs_serve_refuses_when_jobs_run_in_azure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "agent-config").mkdir()
    (tmp_path / "agent-config" / "jobs.yaml").write_text(
        "jobs:\n  - name: alert-triage\n    cron: '* * * * *'\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPSAGENT_JOBS_HOST", "azure")
    monkeypatch.setattr(feedback, "_launch", _no_launch)
    result = runner.invoke(main.app, ["jobs", "serve", "--once"])
    assert result.exit_code != 0
    assert "run in Azure" in result.output


def _no_launch(_job: Job, _log: Path, _args: Sequence[str]) -> Any:
    raise AssertionError("not started in this test")


def test_event_router_debounces_changes_and_requests_alert_triage(tmp_path: Path) -> None:
    jobs = [Job("drift-check", event="resource-change"), Job("alert-triage", event="alert")]
    sched = Scheduler(jobs, tmp_path / "state.json", tmp_path / "logs", _no_launch)
    lines: list[str] = []
    router = feedback.EventRouter(jobs, sched, lines.append)
    t0 = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    rid = "/subscriptions/x/resourceGroups/rg-pilot-dev/providers/Microsoft.App/containerApps/a"
    change = json.dumps(
        {
            "eventType": "Microsoft.Resources.ResourceWriteSuccess",
            "subject": rid,
            "data": {"operationName": "Microsoft.App/containerApps/write"},
        }
    )
    alert = json.dumps(
        {
            "trigger": "alert",
            "payload": {
                "data": {"essentials": {"monitorCondition": "Fired", "alertTargetIDs": [rid]}}
            },
        }
    )
    router.route([change, change, alert, "junk"], t0)
    assert sched.requested == [("alert-triage", ())]
    router.flush(t0 + timedelta(minutes=1))
    assert len(sched.requested) == 1
    router.flush(t0 + timedelta(minutes=4))
    assert sched.requested[-1] == ("drift-check", ("--target", "pilot/dev"))
    assert any("ignored" in line for line in lines)


def test_event_router_starts_the_wakeup_job_with_the_id(tmp_path: Path) -> None:
    jobs = [Job("wakeup", event="wakeup")]
    sched = Scheduler(jobs, tmp_path / "state.json", tmp_path / "logs", _no_launch)
    router = feedback.EventRouter(jobs, sched, lambda _line: None)
    router.route(['{"trigger": "wakeup", "wake_id": "0a1b2c3d4e5f"}'], datetime.now(UTC))
    assert sched.requested == [("wakeup", ("--wake", "0a1b2c3d4e5f"))]


def test_event_router_passes_a_command_to_the_command_job(tmp_path: Path) -> None:
    jobs = [Job("command", event="command")]
    sched = Scheduler(jobs, tmp_path / "state.json", tmp_path / "logs", _no_launch)
    router = feedback.EventRouter(jobs, sched, lambda _line: None)
    msg = {"trigger": "command", "command": "fix", "actor": "aramis", "number": 7, "kind": "issue"}
    router.route([json.dumps(msg)], datetime.now(UTC))
    [(job, args)] = sched.requested
    assert job == "command"
    assert args[0] == "--msg"
    assert json.loads(args[1])["number"] == 7


def test_command_job_needs_a_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main.app, ["jobs", "run", "command"])
    assert result.exit_code != 0
    assert "--msg" in result.output


def test_wakeup_job_needs_an_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main.app, ["jobs", "run", "wakeup"])
    assert result.exit_code != 0
    assert "--wake" in result.output


def test_build_steps_follow_what_is_on_main() -> None:
    from opsagent_cli.build import BuildStep, build_request, build_step  # noqa: PLC0415

    have: set[str] = set()

    def exists(path: str) -> bool:
        return path in have

    with pytest.raises(agent.SetupError, match="design the workload first"):
        build_step("shop", exists)
    with pytest.raises(agent.SetupError, match="2 to 8"):
        build_step("Shop-API", exists)
    have.add("workloads/shop/design/design.yaml")
    assert build_step("shop", exists) is BuildStep.LANDING_ZONE
    have.add("workloads/shop/landing-zone.bicepparam")
    assert build_step("shop", exists) is BuildStep.WORKLOAD
    have.add("workloads/shop/main.bicep")
    assert build_step("shop", exists) is BuildStep.BUILT
    assert build_step("shop", exists, lambda name: name == "shop") is BuildStep.UPDATE

    lz = build_request("shop", BuildStep.LANDING_ZONE)
    assert "lz_vendor" in lz
    assert "Do not write main.bicep" in lz
    wl = build_request("shop", BuildStep.WORKLOAD)
    assert "rg-shop-<env>" in wl
    assert "autoStop" in wl
    assert "build-from-design" in wl
    up = build_request("shop", BuildStep.UPDATE)
    assert "revised" in up
    assert "lz_vendor" in up
    assert "bicep_author" in up


def test_design_ahead_follows_git_history(tmp_path: Path) -> None:
    import subprocess  # noqa: PLC0415

    from opsagent_cli.build import PathCheck  # noqa: PLC0415

    origin = tmp_path / "origin"
    work = tmp_path / "work"

    def git(cwd: Path, *args: str) -> None:
        subprocess.run(  # noqa: S603
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    def commit(paths: dict[str, str], msg: str) -> None:
        for rel, text in paths.items():
            f = work / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-m", msg)
        git(work, "push", "-q", "origin", "HEAD:main")

    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    git(tmp_path, "clone", "-q", str(origin), str(work))
    git(work, "checkout", "-q", "-b", "main")
    commit(
        {
            "workloads/shop/design/design.yaml": "v1\n",
            "workloads/shop/main.bicep": "// v1\n",
            "workloads/shop/dev.bicepparam": "// v1\n",
        },
        "design and build together",
    )
    assert not PathCheck(work, "main").design_ahead("shop")
    commit({"workloads/shop/design/design.yaml": "v2\n"}, "revised design")
    assert PathCheck(work, "main").design_ahead("shop")
    commit({"workloads/shop/dev.bicepparam": "// v2\n"}, "build follows")
    assert not PathCheck(work, "main").design_ahead("shop")


def test_build_without_a_design_is_one_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from opsagent_cli import build  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)

    class NothingOnMain:
        def __init__(self, root: Path, base: str) -> None:
            del root, base

        def __call__(self, path: str) -> bool:
            del path
            return False

        def design_ahead(self, name: str) -> bool:
            del name
            return False

    monkeypatch.setattr(build, "PathCheck", NothingOnMain)
    result = runner.invoke(main.app, ["build", "shop"])
    assert result.exit_code == 1
    assert "opsagent design" in result.output


def test_eval_designs_picks_the_checked_design() -> None:
    from opsagent_cli import evals  # noqa: PLC0415

    out = agent.ChangeOutcome(run_id="r", answer="a")
    assert evals.picked_run(out) == (None, None, None)
    out.design_checks = {"workloads/shop/design/design.yaml": {"passed": True}}
    out.design_files = {
        "workloads/shop/design/design.yaml": "workload: shop",
        "workloads/shop/design/design.md": "# shop",
    }
    assert evals.picked_run(out) == ({"passed": True}, "workload: shop", "# shop")
    result = runner.invoke(main.app, ["eval", "designs", "--help"])
    assert result.exit_code == 0
    assert "design eval set" in result.output


def test_eval_design_run_survives_a_model_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from opsagent_agent.design_eval import DesignCase  # noqa: PLC0415
    from opsagent_cli import evals  # noqa: PLC0415

    def rate_limited(*args: Any, **kwargs: Any) -> agent.ChangeOutcome:
        del args, kwargs
        raise RuntimeError("Error code: 429 - exceeded token rate limit")

    monkeypatch.setattr(evals, "run_change", rate_limited)
    run, ok = evals._design_run(tmp_path, DesignCase(id="c", request="r"))  # pyright: ignore[reportPrivateUsage]
    assert not ok
    assert "429" in run.answer


def test_e2e_skips_paused_scenarios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = tmp_path / "agent-config" / "evals" / "live"
    live.mkdir(parents=True)
    (live / "x.yaml").write_text(
        "name: x\ndescription: d\ntarget: lab/dev\ninject: [a]\nsteps: [scan]\n"
        "expect: {outcome: none}\npaused: lab not deployed\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    listed = runner.invoke(main.app, ["e2e", "list"])
    assert listed.exit_code == 0
    assert "(paused: lab not deployed)" in listed.output
    result = runner.invoke(main.app, ["e2e", "run", "--all"])
    assert result.exit_code == 1
    assert "x: skipped, paused (lab not deployed)" in result.output
    assert "every chosen scenario is paused" in result.output


class _FakeTracker:
    comments: ClassVar[list[tuple[int, str]]] = []

    def __init__(self, _root: Path) -> None:
        pass

    def comment(self, number: int, text: str) -> None:
        self.comments.append((number, text))


def _deny(_root: Path, _cmd: Any) -> tuple[bool, list[str]]:
    return False, ["stranger has no role"]


def _allow(_root: Path, _cmd: Any) -> tuple[bool, list[str]]:
    return True, []


def _command_msg(cmd: str, actor: str = "stranger") -> str:
    return json.dumps(
        {"trigger": "command", "command": cmd, "actor": actor, "number": 9, "kind": "issue"}
    )


def test_a_refused_command_is_answered_on_the_issue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _FakeTracker.comments = []
    monkeypatch.setattr("opsagent_tools.feedback.IssueTracker", _FakeTracker)
    monkeypatch.setattr("opsagent_agent.commands.decide", _deny)
    assert feedback._command(tmp_path, _command_msg("fix")) == 0  # pyright: ignore[reportPrivateUsage]
    [(number, text)] = _FakeTracker.comments
    assert number == 9
    assert "Not done: stranger has no role" in text


def test_a_command_that_is_not_built_yet_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _FakeTracker.comments = []
    monkeypatch.setattr("opsagent_tools.feedback.IssueTracker", _FakeTracker)
    monkeypatch.setattr("opsagent_agent.commands.decide", _allow)
    feedback._command(tmp_path, _command_msg("stop", "aramis"))  # pyright: ignore[reportPrivateUsage]
    assert "not available yet" in _FakeTracker.comments[0][1]


def _allow_any(*_args: Any, **_kwargs: Any) -> tuple[bool, list[str]]:
    return True, []


def _state_docs_for(docs: dict[str, Any], tmp_path: Path) -> Any:
    from opsagent_agent.state import FileDocs  # noqa: PLC0415

    def state_docs(_root: Path) -> tuple[None, dict[str, Any]]:
        return None, {**docs, "control": FileDocs(tmp_path / "c")}

    return state_docs


def _approval_run(thread: str = "run-7", env: str | None = "prd") -> dict[str, Any]:
    return {
        "id": "r",
        "thread_id": thread,
        "status": "waiting",
        "issue": 9,
        "kind": "change",
        "started_at": "2026-12-27T00:00:00+00:00",
        "approval": {"tool": "redeploy_stack", "environment": env},
    }


def _approve_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from opsagent_agent.state import RUNS, FileDocs  # noqa: PLC0415

    _FakeTracker.comments = []
    docs = {RUNS: FileDocs(tmp_path / "runs")}
    docs[RUNS].upsert(_approval_run())
    monkeypatch.setattr("opsagent_tools.feedback.IssueTracker", _FakeTracker)
    monkeypatch.setattr(feedback, "state_docs", _state_docs_for(docs, tmp_path))


def test_approve_checks_the_environment_of_the_waiting_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _approve_setup(monkeypatch, tmp_path)
    seen: list[str | None] = []

    def decide(_root: Path, _cmd: Any, environment: str | None = None) -> tuple[bool, list[str]]:
        seen.append(environment)
        return False, ["lead may not /approve an approval for prd"]

    monkeypatch.setattr("opsagent_agent.commands.decide", decide)
    assert feedback._command(tmp_path, _command_msg("approve", "lead")) == 0  # pyright: ignore[reportPrivateUsage]
    assert seen == ["prd"]
    assert "Not done: lead may not /approve" in _FakeTracker.comments[0][1]


def test_an_allowed_approval_resumes_the_parked_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from opsagent_cli.agent import ChangeOutcome  # noqa: PLC0415

    _approve_setup(monkeypatch, tmp_path)
    monkeypatch.setattr("opsagent_agent.commands.decide", _allow_any)
    calls: list[tuple[str, tuple[bool, str] | None]] = []

    def resume(_root: Path, thread: str, *, decision: tuple[bool, str] | None) -> ChangeOutcome:
        calls.append((thread, decision))
        return ChangeOutcome(run_id=thread, answer="Redeploy started.", dispatched=["prd"])

    monkeypatch.setattr("opsagent_cli.agent.resume_run", resume)
    assert feedback._command(tmp_path, _command_msg("approve", "aramis")) == 0  # pyright: ignore[reportPrivateUsage]
    assert calls == [("run-7", (True, "approved by @aramis"))]
    text = _FakeTracker.comments[0][1]
    assert "Approved for prd" in text
    assert "Redeploy of prd started" in text


def test_reject_passes_the_reason_and_a_failed_resume_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _approve_setup(monkeypatch, tmp_path)
    monkeypatch.setattr("opsagent_agent.commands.decide", _allow_any)

    def boom(_root: Path, _thread: str, *, decision: tuple[bool, str] | None) -> None:
        raise RuntimeError("worktree missing")

    monkeypatch.setattr("opsagent_cli.agent.resume_run", boom)
    msg = json.loads(_command_msg("reject", "aramis"))
    msg["args"] = "wrong stack"
    assert feedback._command(tmp_path, json.dumps(msg)) == 1  # pyright: ignore[reportPrivateUsage]
    assert "could not go on: worktree missing" in _FakeTracker.comments[0][1]


def test_approve_with_nothing_waiting_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _approve_setup(monkeypatch, tmp_path)
    msg = json.loads(_command_msg("approve", "aramis"))
    msg["number"] = 99
    feedback._command(tmp_path, json.dumps(msg))  # pyright: ignore[reportPrivateUsage]
    assert "No run is waiting" in _FakeTracker.comments[0][1]
