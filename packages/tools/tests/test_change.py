"""Change-flow tools: Docker sandbox commands, the Git worktree and the PR tool. Docker and
``gh`` are faked; Git is real, against a local bare repository standing in for origin."""

import json
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from deepagents.backends.protocol import ExecuteResponse

from opsagent_tools import (
    ChangeContext,
    ChangeWorkspace,
    DockerSandbox,
    LocalPaths,
    LocalSandbox,
    SandboxSpec,
    make_change_tools,
    make_design_tools,
    preview_only_change,
    render_pr_body,
    teardown_sandbox,
)
from opsagent_tools.workspace import _run as git_run  # pyright: ignore[reportPrivateUsage]

# --- sandbox -------------------------------------------------------------------------------


class FakeDocker:
    def __init__(self, rc: int = 0, stdout: bytes = b"ok", stderr: bytes = b"") -> None:
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.rc, self.stdout, self.stderr = rc, stdout, stderr

    def __call__(
        self, cmd: list[str], stdin: bytes | None, timeout: int
    ) -> subprocess.CompletedProcess[bytes]:
        del timeout
        self.calls.append((cmd, stdin))
        return subprocess.CompletedProcess(cmd, self.rc, self.stdout, self.stderr)


def _spec(tmp_path: Path, cert: Path | None = None) -> SandboxSpec:
    return SandboxSpec(
        run_id="20261206-2100-ab12",
        workspace=tmp_path / "wt",
        policies=tmp_path / "pol",
        certificate=cert,
        env={"AZURE_CLIENT_ID": "cid"},
    )


def test_start_mounts_worktree_policies_and_certificate(tmp_path: Path) -> None:
    docker = FakeDocker()
    sbx = DockerSandbox(_spec(tmp_path, cert=tmp_path / "sp.pem"), runner=docker)
    sbx.start()
    run_cmd = docker.calls[0][0]
    assert run_cmd[:2] == ["docker", "run"]
    assert "opsagent-sbx-20261206-2100-ab12" in run_cmd
    mounts = [run_cmd[i + 1] for i, a in enumerate(run_cmd) if a == "--mount"]
    assert f"type=bind,source={tmp_path / 'wt'},target=/workspace" in mounts
    assert f"type=bind,source={tmp_path / 'pol'},target=/opt/opsagent/policies,readonly" in mounts
    assert (
        f"type=bind,source={tmp_path / 'sp.pem'},target=/run/secrets/azure.pem,readonly" in mounts
    )
    assert "OPSAGENT_RUN_ID=20261206-2100-ab12" in run_cmd
    assert "AZURE_CLIENT_ID=cid" in run_cmd
    assert run_cmd[-1] == "opsagent-sandbox:local"
    sbx.stop()
    assert docker.calls[-1][0][:3] == ["docker", "rm", "--force"]


def test_start_fails_with_a_hint(tmp_path: Path) -> None:
    sbx = DockerSandbox(_spec(tmp_path), runner=FakeDocker(rc=125, stderr=b"no such image"))
    with pytest.raises(RuntimeError, match=r"scripts/setup\.sh"):
        sbx.start()


def test_execute_runs_in_workspace_and_truncates(tmp_path: Path) -> None:
    docker = FakeDocker(stdout=b"x" * 40_000)
    resp = DockerSandbox(_spec(tmp_path), runner=docker).execute("bicep build main.bicep")
    cmd = docker.calls[0][0]
    assert cmd[:4] == ["docker", "exec", "--workdir", "/workspace"]
    assert cmd[-3:] == ["bash", "-lc", "bicep build main.bicep"]
    assert resp.exit_code == 0
    assert resp.truncated
    assert "[truncated]" in resp.output


def test_upload_and_download(tmp_path: Path) -> None:
    docker = FakeDocker(stdout=b"content")
    sbx = DockerSandbox(_spec(tmp_path), runner=docker)
    up = sbx.upload_files([("/workspace/workloads/a b/x.bicep", b"param x int")])
    assert up[0].error is None
    cmd, stdin = docker.calls[0]
    assert stdin == b"param x int"
    assert "mkdir -p '/workspace/workloads/a b'" in cmd[-1]
    down = sbx.download_files(["/workspace/x"])
    assert down[0].content == b"content"
    missing = DockerSandbox(
        _spec(tmp_path), runner=FakeDocker(rc=1, stderr=b"cat: x: No such file or directory")
    ).download_files(["/workspace/x"])
    assert missing[0].error == "file_not_found"


def test_docker_stdio_command_execs_in_the_container(tmp_path: Path) -> None:
    sbx = DockerSandbox(_spec(tmp_path))
    assert sbx.stdio_command("/opt/opsagent/bin/bicep-mcp") == [
        "docker",
        "exec",
        "-i",
        "--workdir",
        "/workspace",
        "opsagent-sbx-20261206-2100-ab12",
        "/opt/opsagent/bin/bicep-mcp",
    ]


# --- local sandbox (M8: the agent's own container) -------------------------------------------


posix_only = pytest.mark.skipif(sys.platform == "win32", reason="LocalSandbox runs in Linux")


def _local(tmp_path: Path, login: str = "echo signed-in") -> LocalSandbox:
    (tmp_path / "wt").mkdir()
    (tmp_path / "pol").mkdir()
    (tmp_path / "wt" / "main.bicep").write_text("param x int")
    paths = LocalPaths(
        workspace=tmp_path / "root" / "workspace",
        policies=tmp_path / "root" / "policies",
        scratch=tmp_path / "root" / "scratch",
        login=login,
    )
    return LocalSandbox(_spec(tmp_path), paths)


@posix_only
def test_local_sandbox_links_the_run_and_signs_in(tmp_path: Path) -> None:
    (tmp_path / "root" / "workspace").mkdir(parents=True)  # the image's empty /workspace
    with _local(tmp_path) as sbx:
        ws = sbx.paths.workspace
        assert ws.is_symlink()
        assert ws.resolve() == (tmp_path / "wt").resolve()
        assert sbx.paths.policies.resolve() == (tmp_path / "pol").resolve()
        out = sbx.execute("pwd; cat main.bicep; echo $OPSAGENT_RUN_ID $AZURE_CLIENT_ID")
        assert out.exit_code == 0
        assert "param x int" in out.output
        assert "20261206-2100-ab12 cid" in out.output
    assert not ws.exists()


@posix_only
def test_local_sandbox_hides_the_agents_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret-token")
    monkeypatch.setenv("IDENTITY_ENDPOINT", "http://localhost:42356/msi/token")
    with _local(tmp_path) as sbx:
        out = sbx.execute("env")
    assert "secret-token" not in out.output
    assert "IDENTITY_ENDPOINT=http://localhost:42356/msi/token" in out.output
    assert f"AZURE_CONFIG_DIR={tmp_path / 'root' / 'scratch' / 'azure'}" in out.output


@posix_only
def test_local_sandbox_failed_sign_in_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="sign-in failed"):
        _local(tmp_path, login="echo no such identity; exit 1").start()


@posix_only
def test_local_sandbox_timeout_and_exit_codes(tmp_path: Path) -> None:
    with _local(tmp_path) as sbx:
        assert sbx.execute("exit 3").exit_code == 3
        slow = sbx.execute("sleep 5", timeout=1)
        assert slow.exit_code == 124
        assert "timed out" in slow.output
        big = sbx.execute("head -c 40000 /dev/zero | tr '\\0' x")
        assert big.truncated


@posix_only
def test_local_sandbox_runs_take_turns(tmp_path: Path) -> None:
    import threading  # noqa: PLC0415

    first = _local(tmp_path)
    (tmp_path / "wt2").mkdir()
    second = LocalSandbox(
        SandboxSpec(run_id="r2", workspace=tmp_path / "wt2", policies=tmp_path / "pol"),
        first.paths,
    )
    started = threading.Event()
    first.start()
    t = threading.Thread(target=lambda: (second.start(), started.set()))
    t.start()
    assert not started.wait(0.5)  # the second run waits for the sandbox
    first.stop()
    assert started.wait(5)
    assert second.paths.workspace.resolve() == (tmp_path / "wt2").resolve()
    second.stop()
    t.join()


@posix_only
def test_local_sandbox_files_and_stdio(tmp_path: Path) -> None:
    with _local(tmp_path) as sbx:
        ws = sbx.paths.workspace
        up = sbx.upload_files([(str(ws / "workloads" / "a b" / "x.bicep"), b"param y int")])
        assert up[0].error is None
        assert (tmp_path / "wt" / "workloads" / "a b" / "x.bicep").read_bytes() == b"param y int"
        down = sbx.download_files([str(ws / "main.bicep"), str(ws / "nope")])
        assert down[0].content == b"param x int"
        assert down[1].error == "file_not_found"
        assert sbx.stdio_command("/opt/opsagent/bin/bicep-mcp") == [
            "env",
            "-C",
            str(ws),
            "/opt/opsagent/bin/bicep-mcp",
        ]


# --- sandbox tools -------------------------------------------------------------------------


class FakeExec:
    def __init__(self, output: str, code: int = 0) -> None:
        self.output, self.code = output, code
        self.commands: list[tuple[str, int]] = []

    def __call__(self, cmd: str, timeout: int) -> ExecuteResponse:
        self.commands.append((cmd, timeout))
        return ExecuteResponse(output=self.output, exit_code=self.code)


def _tools(exec_: FakeExec, ctx: ChangeContext | None = None) -> dict[str, Any]:
    ctx = ctx or ChangeContext(run_id="r1", workspace=ChangeWorkspace(Path("."), "r1"))
    return {t.name: t for t in make_change_tools(exec_, ctx)}


def test_validate_returns_the_scripts_json() -> None:
    fx = FakeExec('login noise\n{\n  "passed": true,\n  "steps": []\n}\n')
    out = json.loads(
        _tools(fx)["bicep_validate"].invoke({"path": "/workspace/workloads/pilot/main.bicep"})
    )
    assert out == {"passed": True, "steps": []}
    assert fx.commands[0][0] == "opsagent-validate workloads/pilot/main.bicep"


def test_non_json_output_is_wrapped_with_the_exit_code() -> None:
    fx = FakeExec("bash: opsagent-whatif: command not found", code=127)
    out = json.loads(
        _tools(fx)["whatif"].invoke({"template": "a.bicep", "parameters": "a.bicepparam"})
    )
    assert out["passed"] is False
    assert out["exit_code"] == 127


def _ctx(*whatif_passed: str) -> ChangeContext:
    ctx = ChangeContext(run_id="r1", workspace=ChangeWorkspace(Path("."), "r1"))
    ctx.whatif_passed.extend(whatif_passed)
    return ctx


def test_sandbox_deploy_clamps_ttl_and_quotes_paths() -> None:
    fx = FakeExec('{"passed": true}')
    bad = "workloads/pilot/dev.bicepparam; rm -rf /"
    tool = _tools(fx, _ctx(bad))["sandbox_deploy"]
    tool.invoke(
        {
            "template": "workloads/pilot/main.bicep",
            "parameters": bad,
            "environment": "sandbox",
            "ttl_hours": 99,
            "include_database": True,
        }
    )
    cmd = fx.commands[0][0]
    assert cmd.startswith("INCLUDE_DATABASE=1 opsagent-deploy workloads/pilot/main.bicep")
    assert "'workloads/pilot/dev.bicepparam; rm -rf /'" in cmd
    assert cmd.endswith(" 4")


def test_pr_body_has_every_template_section() -> None:
    ctx = ChangeContext(
        run_id="r9", workspace=ChangeWorkspace(Path("."), "r9"), trace_url="https://lf/t"
    )
    body = render_pr_body(
        ctx, intent="i", changes="c", whatif_summary="w", checks="k", sandbox_evidence="s"
    )
    for heading in (
        "## Intent",
        "## Changes",
        "## What-if summary",
        "## Checks",
        "## Sandbox evidence",
        "## Trace",
    ):
        assert heading in body
    assert "`r9`" in body
    assert "https://lf/t" in body


def test_sandbox_deploy_records_a_pass_only_when_it_passed() -> None:
    ctx = _ctx("w/dev.bicepparam")
    args = {
        "template": "t.bicep",
        "parameters": "/workspace/w/dev.bicepparam",
        "environment": "sandbox",
    }
    _tools(FakeExec('{"passed": false, "failed_step": "smoke"}', code=1), ctx)[
        "sandbox_deploy"
    ].invoke(args)
    assert ctx.sandbox_passed == []
    _tools(FakeExec('{"passed": true}'), ctx)["sandbox_deploy"].invoke(args)
    assert ctx.sandbox_passed == ["w/dev.bicepparam"]
    # Both attempts may have created the stack, so the run deletes it either way.
    assert ctx.sandbox_stacks == ["stk-sbx-r1", "stk-sbx-r1"]


def test_sandbox_deploy_refused_until_whatif_passed() -> None:
    ctx = _ctx()
    args = {"template": "t.bicep", "parameters": "w/dev.bicepparam", "environment": "sandbox"}
    fx = FakeExec('{"passed": true}')
    tools = _tools(fx, ctx)
    out = json.loads(tools["sandbox_deploy"].invoke(args))
    assert out["failed_step"] == "precondition"
    assert fx.commands == []
    assert ctx.sandbox_stacks == []

    tools["whatif"].invoke({"template": "t.bicep", "parameters": "/workspace/w/dev.bicepparam"})
    assert ctx.whatif_passed == ["w/dev.bicepparam"]
    out = json.loads(tools["sandbox_deploy"].invoke(args))
    assert out["passed"] is True
    assert fx.commands[-1][0].startswith("opsagent-deploy t.bicep w/dev.bicepparam")


def test_failed_whatif_is_not_recorded() -> None:
    ctx = _ctx()
    _tools(FakeExec('{"passed": false, "failed_step": "policy"}', code=1), ctx)["whatif"].invoke(
        {"template": "t.bicep", "parameters": "w/dev.bicepparam"}
    )
    assert ctx.whatif_passed == []


def test_teardown_starts_an_async_stack_delete_per_stack() -> None:
    ctx = _ctx()
    ctx.sandbox_stacks += ["stk-sbx-r1", "stk-sbx-r1"]
    fx = FakeExec("")
    notes = teardown_sandbox(fx, ctx)
    assert len(fx.commands) == 1
    cmd = fx.commands[0][0]
    assert cmd.startswith("az rest --method delete")
    assert "/deploymentStacks/stk-sbx-r1?" in cmd
    assert "unmanageAction.Resources=delete" in cmd
    assert "${OPSAGENT_SANDBOX_RG:-rg-sandbox}" in cmd
    assert notes == ["sandbox stack stk-sbx-r1: delete started"]


def test_teardown_failure_points_at_the_cleanup_job() -> None:
    ctx = _ctx()
    ctx.sandbox_stacks.append("stk-sbx-r1")
    notes = teardown_sandbox(FakeExec("AuthorizationFailed", code=1), ctx)
    assert "AuthorizationFailed" in notes[0]
    assert "cleanup job" in notes[0]


def test_teardown_without_a_deploy_does_nothing() -> None:
    fx = FakeExec("")
    assert teardown_sandbox(fx, _ctx()) == []
    assert fx.commands == []


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["workloads/pilot/dev.bicepparam"], True),
        (["workloads/pilot/dev.bicepparam", "workloads/pilot/prd.bicepparam"], True),
        (["workloads/pilot/main.bicep", "workloads/pilot/dev.bicepparam"], False),
        (["workloads/shop/landing-zone.bicepparam"], False),
        (["workloads/pilot/sandbox.bicepparam"], False),
        (["workloads/pilot/nested/dev.bicepparam"], False),
        ([], False),
    ],
)
def test_preview_only_change(paths: list[str], expected: bool) -> None:
    assert preview_only_change(paths) is expected


def test_landing_zone_pr_body_names_deploy_vending() -> None:
    ctx = ChangeContext(run_id="r9", workspace=ChangeWorkspace(Path("."), "r9"))
    body = render_pr_body(
        ctx,
        intent="i",
        changes="c",
        whatif_summary="w",
        checks="k",
        sandbox_evidence="s",
        landing_zone="shop",
    )
    assert "stk-lz-shop" in body
    assert "target's parameter values" not in body
    assert "deploy-vending" in body
    assert "deploy-workloads" not in body
    assert "one human approval" in body


# --- worktree and pull request (real git, fake gh) -----------------------------------------

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(origin))
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "--quiet", str(origin), str(clone))
    _git(clone, "config", "user.email", "t@example.com")
    _git(clone, "config", "user.name", "t")
    (clone / "workloads" / "pilot").mkdir(parents=True)
    (clone / "workloads" / "pilot" / "dev.bicepparam").write_text("param apiMaxReplicas = 2\n")
    (clone / "workloads" / "pilot" / "landing-zone.bicepparam").write_text("// lz\n")
    (clone / "policies" / "data").mkdir(parents=True)
    (clone / "policies" / "data" / "config.yaml").write_text("x: 1\n")
    _git(clone, "add", ".")
    _git(clone, "commit", "--quiet", "-m", "init")
    _git(clone, "push", "--quiet", "origin", "main")
    return clone


class FakeGh:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(
        self, cmd: Sequence[str], cwd: Path, stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        if cmd[0] != "gh":
            return git_run(cmd, cwd, stdin)
        self.calls.append([*cmd, stdin or ""])
        out = "https://github.com/o/r/pull/7\n" if cmd[1:3] == ["pr", "create"] else ""
        return subprocess.CompletedProcess(list(cmd), 0, out, "")


@needs_git
def test_change_run_end_to_end(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r1", runner=gh)
    ws.create()
    assert (ws.path / "workloads" / "pilot" / "dev.bicepparam").is_file()
    assert (ws.policies / "data" / "config.yaml").read_text() == "x: 1\n"
    assert ws.changed_paths() == []

    _git(ws.path, "config", "user.email", "t@example.com")
    _git(ws.path, "config", "user.name", "t")
    (ws.path / "workloads" / "pilot" / "dev.bicepparam").write_text("param apiMaxReplicas = 3\n")
    ctx = ChangeContext(run_id="r1", workspace=ws, trace_url=None)
    pr = _tools(FakeExec("{}"), ctx)["open_pull_request"]
    ctx.sandbox_passed.append("workloads/pilot/dev.bicepparam")
    args: dict[str, Any] = {
        "title": "pilot: 3 replicas",
        "paths": ["workloads/pilot/dev.bicepparam", "policies/data/config.yaml"],
        "intent": "i",
        "changes": "c",
        "whatif_summary": "w",
        "checks": "k",
        "sandbox_evidence": "s",
    }
    mismatch = json.loads(pr.invoke(args))
    assert mismatch["error"] == "paths must list exactly the changed files"

    args["paths"] = ["/workspace/workloads/pilot/dev.bicepparam"]
    out = json.loads(pr.invoke(args))
    assert out["url"] == "https://github.com/o/r/pull/7"
    assert out["number"] == 7
    assert out["auto_merge"].startswith("on")
    assert ctx.opened == ["https://github.com/o/r/pull/7"]
    pushed = _git(repo, "ls-remote", "origin", "agent/r1")
    assert out["commit"] in pushed
    create = next(c for c in gh.calls if c[1:3] == ["pr", "create"])
    assert "## Intent" in create[-1]
    assert any(c[1:4] == ["pr", "merge", "https://github.com/o/r/pull/7"] for c in gh.calls)
    again = json.loads(pr.invoke(args))
    assert "already opened" in again["error"]
    ws.remove()
    assert not ws.path.exists()


@needs_git
def test_open_pr_with_nothing_changed(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r2", runner=FakeGh())
    ws.create()
    ctx = ChangeContext(run_id="r2", workspace=ws)
    out = json.loads(
        _tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(
            {
                "title": "t",
                "paths": ["workloads/x"],
                "intent": "i",
                "changes": "c",
                "whatif_summary": "w",
                "checks": "k",
                "sandbox_evidence": "s",
            }
        )
    )
    assert out == {"error": "nothing changed in the worktree"}


@needs_git
def test_open_pr_refused_before_a_sandbox_deploy_passed(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r4", runner=gh)
    ws.create()
    (ws.path / "workloads" / "pilot" / "dev.bicepparam").write_text("param apiMaxReplicas = 5\n")
    (ws.path / "workloads" / "pilot" / "main.bicep").write_text("param apiMaxReplicas int\n")
    ctx = ChangeContext(run_id="r4", workspace=ws, dry_run=True)
    ctx.whatif_passed.append("workloads/pilot/dev.bicepparam")
    out = json.loads(
        _tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(
            {
                "title": "t",
                "paths": ["workloads/pilot/dev.bicepparam", "workloads/pilot/main.bicep"],
                "intent": "i",
                "changes": "c",
                "whatif_summary": "w",
                "checks": "k",
                "sandbox_evidence": "s",
            }
        )
    )
    assert "no sandbox_deploy passed" in out["error"]
    assert ctx.opened == []


@needs_git
def test_landing_zone_dry_run_uses_the_vending_text(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r5", runner=FakeGh())
    ws.create()
    (ws.path / "workloads" / "shop").mkdir()
    (ws.path / "workloads" / "shop" / "landing-zone.bicepparam").write_text("param x = 1\n")
    ctx = ChangeContext(run_id="r5", workspace=ws, dry_run=True)
    ctx.sandbox_passed.append("workloads/shop/landing-zone.bicepparam")
    out = json.loads(
        _tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(
            {
                "title": "vend shop",
                "paths": ["workloads/shop/landing-zone.bicepparam"],
                "intent": "i",
                "changes": "c",
                "whatif_summary": "w",
                "checks": "k",
                "sandbox_evidence": "s",
            }
        )
    )
    assert "deploy-vending" in out["body"]
    assert "stk-lz-shop" in out["body"]
    assert "deploy-workloads" not in out["body"]


@needs_git
def test_dry_run_renders_without_pushing(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r3", runner=gh)
    ws.create()
    (ws.path / "workloads" / "pilot" / "dev.bicepparam").write_text("param apiMaxReplicas = 4\n")
    ctx = ChangeContext(run_id="r3", workspace=ws, dry_run=True)
    ctx.sandbox_passed.append("workloads/pilot/dev.bicepparam")
    out = json.loads(
        _tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(
            {
                "title": "t",
                "paths": ["workloads/pilot/dev.bicepparam"],
                "intent": "i",
                "changes": "c",
                "whatif_summary": "w",
                "checks": "k",
                "sandbox_evidence": "s",
            }
        )
    )
    assert out["dry_run"] is True
    assert "## Intent" in out["body"]
    assert "deploy-workloads pipeline" in out["body"]
    assert gh.calls == []
    assert _git(repo, "ls-remote", "origin", "agent/r3") == ""


PR_ARGS: dict[str, Any] = {
    "title": "pilot: 5 replicas",
    "paths": ["workloads/pilot/dev.bicepparam"],
    "intent": "i",
    "changes": "c",
    "whatif_summary": "w",
    "checks": "k",
    "sandbox_evidence": "what-if passed",
}


@needs_git
def test_parameter_only_change_needs_a_whatif_of_every_changed_file(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r6", runner=FakeGh())
    ws.create()
    (ws.path / "workloads" / "pilot" / "dev.bicepparam").write_text("param apiMaxReplicas = 5\n")
    ctx = ChangeContext(run_id="r6", workspace=ws, dry_run=True)
    out = json.loads(_tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(PR_ARGS))
    assert "parameter-only change" in out["error"]
    assert out["missing_whatif"] == ["workloads/pilot/dev.bicepparam"]
    assert ctx.opened == []


@needs_git
def test_parameter_only_change_opens_without_a_sandbox_deploy(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r7", runner=FakeGh())
    ws.create()
    (ws.path / "workloads" / "pilot" / "dev.bicepparam").write_text("param apiMaxReplicas = 5\n")
    ctx = ChangeContext(run_id="r7", workspace=ws, dry_run=True)
    ctx.whatif_passed.append("workloads/pilot/dev.bicepparam")
    out = json.loads(_tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(PR_ARGS))
    assert out["dry_run"] is True
    assert "Sandbox deploy skipped: parameter-only change" in out["body"]
    assert "what-if passed" in out["body"]
    assert ctx.sandbox_stacks == []


# --- fix runs on a finding issue (M5) ------------------------------------------------------


def test_redeploy_is_only_offered_in_fix_runs() -> None:
    assert "redeploy_stack" not in _tools(FakeExec("{}"))
    assert "restore_landing_zone" not in _tools(FakeExec("{}"))
    ctx = ChangeContext(run_id="r1", workspace=ChangeWorkspace(Path("."), "r1"), issue=12)
    assert "redeploy_stack" in _tools(FakeExec("{}"), ctx)
    assert "restore_landing_zone" in _tools(FakeExec("{}"), ctx)


@needs_git
def test_restore_landing_zone_dispatches_vending_once(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r7", runner=gh)
    ws.create()
    ctx = ChangeContext(run_id="r7", workspace=ws, issue=47)
    tool = _tools(FakeExec("{}"), ctx)["restore_landing_zone"]
    bad = json.loads(tool.invoke({"workload": "refdata", "reason": "r"}))
    assert "no workloads/refdata/landing-zone.bicepparam" in bad["error"]
    out = json.loads(tool.invoke({"workload": "pilot", "reason": "costCenter tag removed"}))
    assert out["started"].startswith("deploy-vending for pilot")
    call = gh.calls[-1]
    assert "repos/{owner}/{repo}/actions/workflows/deploy-vending.yml/dispatches" in call
    assert "inputs[workload]=pilot" in call
    assert ctx.dispatched == ["landing-zone"]
    assert (
        "already started" in json.loads(tool.invoke({"workload": "pilot", "reason": "r"}))["error"]
    )
    ws.remove()


def test_fix_run_pr_body_closes_the_issue() -> None:
    ctx = ChangeContext(run_id="r1", workspace=ChangeWorkspace(Path("."), "r1"), issue=12)
    body = render_pr_body(
        ctx,
        intent="Keep the live value.",
        changes="c",
        whatif_summary="w",
        checks="k",
        sandbox_evidence="s",
    )
    assert "Keep the live value.\n\nCloses #12" in body


@needs_git
def test_redeploy_dispatches_the_workflow_once(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r5", runner=gh)
    ws.create()
    ctx = ChangeContext(run_id="r5", workspace=ws, issue=12)
    tool = _tools(FakeExec("{}"), ctx)["redeploy_stack"]
    args = {"workload": "pilot", "environment": "dev", "reason": "hand edit,\n no PR"}
    out = json.loads(tool.invoke(args))
    assert out["started"] == "redeploy of stk-pilot-dev from main"
    call = gh.calls[-1]
    assert call[1:5] == [
        "api",
        "-X",
        "POST",
        "repos/{owner}/{repo}/actions/workflows/redeploy.yml/dispatches",
    ]
    assert "inputs[workload]=pilot" in call
    assert "inputs[environment]=dev" in call
    assert "inputs[issue]=12" in call
    assert "inputs[reason]=hand edit, no PR" in call
    assert ctx.dispatched == ["dev"]
    assert "already started" in json.loads(tool.invoke(args))["error"]
    ws.remove()


@needs_git
def test_redeploy_refuses_unknown_workloads(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r6", runner=FakeGh())
    ws.create()
    ctx = ChangeContext(run_id="r6", workspace=ws, issue=3, dry_run=True)
    tool = _tools(FakeExec("{}"), ctx)["redeploy_stack"]
    bad = json.loads(tool.invoke({"workload": "../x", "environment": "dev", "reason": "r"}))
    assert "no workloads/../x/dev.bicepparam" in bad["error"]
    missing = json.loads(tool.invoke({"workload": "pilot", "environment": "prd", "reason": "r"}))
    assert "error" in missing
    dry = json.loads(tool.invoke({"workload": "pilot", "environment": "dev", "reason": "r"}))
    assert dry["dry_run"] is True
    assert dry["inputs"]["issue"] == "3"
    ws.remove(delete_branch=True)
    assert "agent/r6" not in _git(repo, "branch", "--list")


# --- design runs (M6) ---------------------------------------------------------------------

PASS = json.dumps(
    {
        "passed": True,
        "path": "workloads/shop/design/design.yaml",
        "monthly_estimate": {"dev": 1.2, "prd": 2},
        "budgets": [{"name": "dev", "budget": 3}, {"name": "prd", "budget": 3}],
        "budget_total_all_landing_zones": 32,
        "denies": [],
        "warnings": ["open question: CDN?"],
    }
)
YML = "workloads/shop/design/design.yaml"


def _dtools(exec_: FakeExec, ctx: ChangeContext) -> dict[str, Any]:
    return {t.name: t for t in make_design_tools(exec_, ctx)}


def _dctx(ws: ChangeWorkspace | None = None, **kw: Any) -> ChangeContext:
    return ChangeContext(
        run_id="r1", workspace=ws or ChangeWorkspace(Path("."), "r1"), design=True, **kw
    )


def test_design_check_runs_the_script_and_remembers_a_pass() -> None:
    ctx = _dctx()
    fx = FakeExec("noise\n" + PASS)
    out = json.loads(_dtools(fx, ctx)["design_check"].invoke({"path": f"/workspace/{YML}"}))
    assert out["passed"] is True
    assert fx.commands[0][0] == f"opsagent-design-check --design-only {YML}"
    assert ctx.design_checks[YML]["monthly_estimate"]["dev"] == 1.2


def test_a_failing_check_forgets_the_earlier_pass() -> None:
    ctx = _dctx()
    _dtools(FakeExec(PASS), ctx)["design_check"].invoke({"path": YML})
    _dtools(FakeExec('{"passed": false, "denies": ["x"]}', 1), ctx)["design_check"].invoke(
        {"path": YML}
    )
    assert YML not in ctx.design_checks


def _write_design(ws: ChangeWorkspace) -> None:
    d = ws.path / "workloads" / "shop" / "design"
    d.mkdir(parents=True)
    (d / "design.md").write_text("# Shop\n")
    (d / "design.yaml").write_text("workload: shop\n")


ARGS = {"workload": "shop", "title": "shop: design", "request": "an order API", "summary": "s"}


@needs_git
def test_design_pr_needs_a_passing_check(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r1", runner=FakeGh())
    ws.create()
    _write_design(ws)
    out = json.loads(_dtools(FakeExec("{}"), _dctx(ws))["open_design_pull_request"].invoke(ARGS))
    assert "run design_check" in out["error"]


@needs_git
def test_design_pr_changes_only_the_design_folder(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r1", runner=FakeGh())
    ws.create()
    _write_design(ws)
    (ws.path / "workloads" / "shop" / "main.bicep").write_text("// too early\n")
    ctx = _dctx(ws)
    ctx.design_checks[YML] = json.loads(PASS)
    out = json.loads(_dtools(FakeExec("{}"), ctx)["open_design_pull_request"].invoke(ARGS))
    assert out["outside"] == ["workloads/shop/main.bicep"]


@needs_git
def test_design_pr_needs_both_files(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r1", runner=FakeGh())
    ws.create()
    _write_design(ws)
    (ws.path / "workloads" / "shop" / "design" / "design.md").unlink()
    ctx = _dctx(ws)
    ctx.design_checks[YML] = json.loads(PASS)
    out = json.loads(_dtools(FakeExec("{}"), ctx)["open_design_pull_request"].invoke(ARGS))
    assert out["missing"] == ["workloads/shop/design/design.md"]


@needs_git
def test_design_pr_is_labelled_and_never_auto_merged(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r1", runner=gh)
    ws.create()
    _git(ws.path, "config", "user.email", "t@example.com")
    _git(ws.path, "config", "user.name", "t")
    _write_design(ws)
    ctx = _dctx(ws, trace_url="https://lf/t")
    ctx.design_checks[YML] = json.loads(PASS)
    out = json.loads(_dtools(FakeExec("{}"), ctx)["open_design_pull_request"].invoke(ARGS))
    assert out["number"] == 7
    assert out["auto_merge"] == "off"
    assert ctx.dry_run_body is None
    create = next(c for c in gh.calls if c[1:3] == ["pr", "create"])
    assert create[create.index("--label") + 1] == "agent-design"
    body = create[-1]
    assert "| dev | 1.2 | 3 |" in body
    assert "- open question: CDN?" in body
    assert "merging it approves the design" in body
    assert "opsagent build shop" in body
    assert not any(c[1:3] == ["pr", "merge"] for c in gh.calls)
    assert any(c[1:3] == ["label", "create"] for c in gh.calls)


def test_bad_workload_name() -> None:
    out = json.loads(
        _dtools(FakeExec("{}"), _dctx())["open_design_pull_request"].invoke(
            {**ARGS, "workload": "../x"}
        )
    )
    assert "not a workload name" in out["error"]


@needs_git
def test_design_dry_run_keeps_the_body_for_the_cli(repo: Path) -> None:
    ws = ChangeWorkspace(repo, "r1", runner=FakeGh())
    ws.create()
    _write_design(ws)
    ctx = _dctx(ws, dry_run=True)
    ctx.design_checks[YML] = json.loads(PASS)
    out = json.loads(_dtools(FakeExec("{}"), ctx)["open_design_pull_request"].invoke(ARGS))
    assert out["dry_run"] is True
    assert ctx.dry_run_body is not None
    assert ctx.dry_run_body.startswith("# shop: design\n\n## Request")


def test_changes_target_matches_protected_globs() -> None:
    from opsagent_tools.change import changes_target  # noqa: PLC0415

    protected = ("workloads/*/landing-zone.bicepparam",)
    assert changes_target(["workloads/pilot/landing-zone.bicepparam"], protected)
    assert changes_target(["Workloads/Pilot/Landing-Zone.bicepparam"], protected)
    assert not changes_target(["workloads/pilot/dev.bicepparam"], protected)
    assert not changes_target(["workloads/pilot/landing-zone.bicepparam"], ())


@needs_git
def test_a_pr_that_moves_a_target_never_auto_merges_and_is_labelled(repo: Path) -> None:
    gh = FakeGh()
    ws = ChangeWorkspace(repo, "r8", runner=gh)
    ws.create()
    _git(ws.path, "config", "user.email", "t@example.com")
    _git(ws.path, "config", "user.name", "t")
    (ws.path / "workloads" / "pilot" / "landing-zone.bicepparam").write_text("param budget = 99\n")
    ctx = ChangeContext(
        run_id="r8",
        workspace=ws,
        protected_paths=("workloads/*/landing-zone.bicepparam",),
    )
    ctx.sandbox_passed.append("workloads/pilot/landing-zone.bicepparam")
    args = {**PR_ARGS, "paths": ["workloads/pilot/landing-zone.bicepparam"]}
    out = json.loads(_tools(FakeExec("{}"), ctx)["open_pull_request"].invoke(args))
    assert out["auto_merge"] == "off"
    create = next(c for c in gh.calls if c[1:3] == ["pr", "create"])
    assert "changes-the-target" in create
    assert "agent-change" in create
    assert not any(c[1:3] == ["pr", "merge"] for c in gh.calls)
