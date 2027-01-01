"""Change-flow tools (M3, FR-12 to FR-16): validate, what-if and deploy in the sandbox, then
open the pull request.

- ``bicep_validate``: build, lint, OPA change rules, build-params, PSRule (report only).
- ``whatif``: what-if against rg-sandbox with the target's parameter values, plus the OPA
  change rules on the result. The what-if against dev and test runs in the PR pipeline with
  each environment's deploy identity, since the agent is only Reader there.
- ``sandbox_deploy``: Deployment Stack ``stk-sbx-<runId>`` in rg-sandbox, expiring after
  ``ttl_hours``, then a smoke test. Refused until ``whatif`` passed for the same parameters,
  so the sandbox cost rules (policies/rego/opsagent/change/sandbox_cost.rego) always apply.
- ``open_pull_request``: commit, push ``agent/<runId>``, PR with the FR-15 body, auto-merge.
  Needs a passing sandbox deploy, except for a parameter-only change (see
  ``preview_only_change``), which a passing what-if of every changed file is enough for.
- ``redeploy_stack`` (fix runs on a finding issue only, M5): starts the ``redeploy``
  workflow, which redeploys main to one environment with its deploy identity, to restore
  drift when the Bicep is right. OPA treats it like a promotion: prd needs an approval.

``teardown_sandbox`` deletes the run's stack when the run ends (``--keep`` skips it); the
sandbox-cleanup job sweeps anything a run leaves behind.

Each sandbox tool runs a script baked into the sandbox image (``local/sandbox/bin``), so a run
cannot change how it is checked.
"""

import fnmatch
import json
import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from deepagents.backends.protocol import ExecuteResponse
from langchain_core.tools import BaseTool, StructuredTool

from opsagent_tools.workspace import ChangeWorkspace, WorkspaceError

Exec = Callable[[str, int], ExecuteResponse]

VALIDATE_TIMEOUT = 600
WHATIF_TIMEOUT = 600
DEPLOY_TIMEOUT = 2400
TEARDOWN_TIMEOUT = 120

# Environment parameter files of a workload. A change to only these keeps the template that
# dev, test and prd already run, so a what-if is enough evidence before the PR: the PR's dev
# what-if and the dev deploy with its post-deploy check verify it for real. Landing zone files
# (landing-zone.bicepparam) are excluded: they deploy through vending.
PARAMETER_ONLY = re.compile(r"^workloads/[^/]+/(dev|test|prd)\.bicepparam$")
PREVIEW_ONLY_EVIDENCE = (
    "Sandbox deploy skipped: parameter-only change to a template that already runs in dev, "
    "test and prd. The what-if passed for every changed file; the dev what-if and the dev "
    "deploy's post-deploy check on this PR verify it."
)

PR_TEMPLATE = """\
## Intent
{intent}

## Changes
{changes}

## What-if summary
{whatif_scope}

{whatif}

## Checks
{checks}

| Check | Result |
| --- | --- |
{pipeline_check}

## Sandbox evidence
{sandbox}

## Trace
- Run ID: `{run_id}`
- Langfuse trace: {trace}

{footer}
"""

WORKLOAD_SCOPE = "Sandbox (rg-sandbox, with the target's parameter values):"
LANDING_ZONE_SCOPE = (
    "Sandbox (rg-sandbox): one environment's landing zone module with sandbox names. "
    "The subscription what-if is posted on this PR by deploy-vending."
)
WORKLOAD_CHECK = "| What-if (dev, test) | posted on this PR by the deploy-workloads pipeline |"
WORKLOAD_FOOTER = """\
Opened by Ops Agent. Auto-merge is on: after the required checks pass, the pipeline deploys
dev, then test, and posts each stage's post-deploy check here; prd waits for one approval."""

# A landing zone request (M4) is deployed by deploy-vending as id-vend, not by a workload
# pipeline, and every vend run waits for one human approval.
LANDING_ZONE_SUFFIX = "landing-zone.bicepparam"
LANDING_ZONE_CHECK = (
    "| What-if (subscription) and vending rules | posted on this PR by the deploy-vending "
    "pipeline (runs after one approval of the vend environment) |"
)
LANDING_ZONE_FOOTER = """\
Opened by Ops Agent. Landing zone request: after the checks pass and this merges,
deploy-vending creates the resource groups, identities, roles, budgets and policy as
stk-lz-{workload}, after one human approval, and posts its post-deploy check here."""


TARGET_LABEL = "changes-the-target"


def changes_target(paths: Sequence[str], protected: Sequence[str]) -> bool:
    """True when a changed path matches a protected glob: the agent may not move the goalposts
    (a budget, a limit) and merge it on its own."""
    return any(fnmatch.fnmatchcase(p.lower(), g.lower()) for p in paths for g in protected)


def _pr_options(ctx: "ChangeContext", paths: Sequence[str]) -> dict[str, Any]:
    moves_target = changes_target(paths, ctx.protected_paths)
    return {
        "auto_merge": ctx.auto_merge and not moves_target,
        "extra_labels": (TARGET_LABEL,) if moves_target else (),
    }


@dataclass
class ChangeContext:
    """Per-run values the tools need but the model does not choose."""

    run_id: str
    workspace: ChangeWorkspace
    trace_url: str | None = None
    auto_merge: bool = True
    dry_run: bool = False
    """Check and render the pull request but do not commit, push or open it."""
    opened: list[str] = field(default_factory=list[str])
    sandbox_passed: list[str] = field(default_factory=list[str])
    """Parameter files whose sandbox_deploy passed in this run. open_pull_request needs one
    (unless the change is parameter-only): the prompt says to verify first, and this makes it
    a rule the model cannot skip."""
    whatif_passed: list[str] = field(default_factory=list[str])
    """Parameter files whose whatif (with the OPA rules) passed in this run."""
    sandbox_stacks: list[str] = field(default_factory=list[str])
    """Stacks sandbox_deploy created or tried to create; teardown_sandbox deletes them."""
    teardown_notes: list[str] = field(default_factory=list[str])
    issue: int | None = None
    """The finding issue a fix run works on (M5): the PR closes it, redeploy_stack cites it."""
    dispatched: list[str] = field(default_factory=list[str])
    """Environments redeploy_stack started a redeploy for ("landing-zone" for
    restore_landing_zone)."""
    design: bool = False
    """A design run (M6): the design tools instead of the change tools."""
    protected_paths: tuple[str, ...] = ()
    """Globs from policies/data/config.yaml (goals.protected_paths): a PR that changes one of
    them (budgets and the like) never auto-merges and is labelled ``changes-the-target``."""
    dry_run_body: str | None = None
    """The pull request body a dry run rendered instead of opening it (printed by the CLI)."""
    design_checks: dict[str, Any] = field(default_factory=dict[str, Any])
    """design.yaml path -> its latest passing design_check result (removed when one fails)."""


def preview_only_change(changed: list[str]) -> bool:
    """True when every changed file is an environment parameter file of a workload."""
    return bool(changed) and all(PARAMETER_ONLY.match(p) for p in changed)


def teardown_sandbox(execute: Exec, ctx: ChangeContext) -> list[str]:
    """Start deleting the run's sandbox stacks and everything they manage. The delete is
    asynchronous (ARM answers 202), so the run does not wait minutes for it; if it fails, the
    sandbox-cleanup job deletes the stack when it expires. Returns one line per stack."""
    notes: list[str] = []
    for stack in dict.fromkeys(ctx.sandbox_stacks):
        url = (
            "/subscriptions/{subscriptionId}/resourceGroups/${OPSAGENT_SANDBOX_RG:-rg-sandbox}"
            f"/providers/Microsoft.Resources/deploymentStacks/{stack}"
            "?unmanageAction.Resources=delete&unmanageAction.ResourceGroups=delete"
            "&api-version=2024-03-01"
        )
        resp = execute(f'az rest --method delete --url "{url}" --output none', TEARDOWN_TIMEOUT)
        if resp.exit_code == 0:
            notes.append(f"sandbox stack {stack}: delete started")
        else:
            notes.append(
                f"sandbox stack {stack}: delete failed ({resp.output.strip()[-300:]}); "
                "the sandbox-cleanup job deletes it when it expires"
            )
    return notes


def quote_path(path: str) -> str:
    return shlex.quote(path.removeprefix("/workspace/"))


def script_result(resp: ExecuteResponse) -> str:
    """The script's JSON summary, compacted; anything else is wrapped with the exit code."""
    text = resp.output.strip()
    start = text.find("{")
    if start >= 0:
        try:
            return json.dumps(json.loads(text[start:]))
        except json.JSONDecodeError:
            pass
    return json.dumps({"passed": False, "exit_code": resp.exit_code, "output": text[-6000:]})


def render_pr_body(
    ctx: ChangeContext,
    *,
    intent: str,
    changes: str,
    whatif_summary: str,
    checks: str,
    sandbox_evidence: str,
    landing_zone: str | None = None,
) -> str:
    """``landing_zone`` is the workload name when the change is a landing zone request."""
    if ctx.issue is not None:
        intent = f"{intent.strip()}\n\nCloses #{ctx.issue} (Ops Agent finding)."
    return PR_TEMPLATE.format(
        whatif_scope=LANDING_ZONE_SCOPE if landing_zone else WORKLOAD_SCOPE,
        pipeline_check=LANDING_ZONE_CHECK if landing_zone else WORKLOAD_CHECK,
        footer=LANDING_ZONE_FOOTER.format(workload=landing_zone)
        if landing_zone
        else WORKLOAD_FOOTER,
        intent=intent.strip(),
        changes=changes.strip(),
        whatif=whatif_summary.strip(),
        checks=checks.strip(),
        sandbox=sandbox_evidence.strip(),
        run_id=ctx.run_id,
        trace=ctx.trace_url or "(tracing off)",
    )


def make_change_tools(execute: Exec, ctx: ChangeContext) -> list[BaseTool]:
    def bicep_validate(path: str) -> str:
        """Build, lint and policy-check a Bicep template in the sandbox (FR-12 steps 1-4).

        ``path`` is the template, e.g. ``workloads/pilot/main.bicep``. Also builds every
        .bicepparam next to it and reports PSRule findings (report only). Returns JSON with
        ``passed``, ``failed_step`` and per-step detail.
        """
        return script_result(execute(f"opsagent-validate {quote_path(path)}", VALIDATE_TIMEOUT))

    def whatif(template: str, parameters: str) -> str:
        """What-if of the change against the sandbox resource group, using the target
        environment's parameter file (e.g. ``workloads/pilot/dev.bicepparam``), then the OPA
        change rules on the result. Returns change counts, the changed resources, any Delete
        (high risk) and policy denies; the full JSON stays in /scratch."""
        cmd = f"opsagent-whatif {quote_path(template)} {quote_path(parameters)}"
        out = script_result(execute(cmd, WHATIF_TIMEOUT))
        if json.loads(out).get("passed") is True:
            ctx.whatif_passed.append(parameters.removeprefix("/workspace/"))
        return out

    def sandbox_deploy(
        template: str,
        parameters: str,
        environment: Literal["sandbox"],
        ttl_hours: int = 1,
        include_database: bool = False,
    ) -> str:
        """Deploy the change into rg-sandbox as Deployment Stack stk-sbx-<runId> and
        smoke-test it (FR-12 steps 6-7, FR-13). ``environment`` must be "sandbox".

        Uses the target's parameter file with sandbox names and the cheapest sizes. Needs a
        passing ``whatif`` of the same parameters in this run. The stack is deleted when the
        run ends; ``ttl_hours`` (1 to 4) is the safety expiry for the cleanup job. Leave
        ``include_database`` off unless the change touches the database: it adds about 10
        minutes and cost.
        """
        del environment  # checked by OPA; the script only ever targets rg-sandbox
        params = parameters.removeprefix("/workspace/")
        if params not in ctx.whatif_passed:
            return json.dumps(
                {
                    "passed": False,
                    "failed_step": "precondition",
                    "error": "run whatif with these parameters first and fix any policy deny: "
                    "the sandbox cost rules are checked there",
                }
            )
        ttl = max(1, min(ttl_hours, 4))
        env = "INCLUDE_DATABASE=1 " if include_database else ""
        cmd = f"{env}opsagent-deploy {quote_path(template)} {quote_path(parameters)} {ttl}"
        ctx.sandbox_stacks.append(f"stk-sbx-{ctx.run_id}")
        out = script_result(execute(cmd, DEPLOY_TIMEOUT))
        if json.loads(out).get("passed") is True:
            ctx.sandbox_passed.append(params)
        return out

    def open_pull_request(  # noqa: PLR0911, PLR0917 - tool schema; each refusal returns early
        title: str,
        paths: list[str],
        intent: str,
        changes: str,
        whatif_summary: str,
        checks: str,
        sandbox_evidence: str,
        environment: Literal["dev"] = "dev",
    ) -> str:
        """Commit the worktree, push branch agent/<runId> and open the pull request with the
        fixed template (FR-15). Auto-merge is turned on: once the required checks pass, the
        pipeline deploys dev, then test, then prd (prd waits for one approval).

        ``paths`` must list exactly the files you changed (repo-relative). ``checks`` and
        ``sandbox_evidence`` must quote the verifier's results. Only call this after the
        verifier passed: it is refused until a sandbox_deploy in this run has passed, or,
        for a parameter-only change (only workloads/<name>/{dev,test,prd}.bicepparam), until
        whatif has passed for every changed file.
        ``environment`` is the first stage the change reaches ("dev").
        """
        del environment
        ws = ctx.workspace
        if ctx.opened:
            return json.dumps({"error": f"this run already opened {ctx.opened[0]}"})
        try:
            actual = ws.changed_paths()
        except WorkspaceError as exc:
            return json.dumps({"error": str(exc)})
        declared = sorted({p.strip().removeprefix("/workspace/").lstrip("/") for p in paths})
        if not actual:
            return json.dumps({"error": "nothing changed in the worktree"})
        preview_only = (
            not ctx.sandbox_passed
            and preview_only_change(actual)
            and all(p in ctx.whatif_passed for p in actual)
        )
        if not ctx.sandbox_passed and not preview_only:
            if preview_only_change(actual):
                missing = [p for p in actual if p not in ctx.whatif_passed]
                return json.dumps(
                    {
                        "error": "parameter-only change: whatif must pass for every changed "
                        "file before opening a PR",
                        "missing_whatif": missing,
                    }
                )
            return json.dumps(
                {
                    "error": "no sandbox_deploy passed in this run: delegate verification to "
                    "the verifier (bicep_validate, whatif, sandbox_deploy) before opening a PR"
                }
            )
        if preview_only:
            sandbox_evidence = f"{PREVIEW_ONLY_EVIDENCE}\n\n{sandbox_evidence.strip()}"
        if declared != actual:
            return json.dumps(
                {
                    "error": "paths must list exactly the changed files",
                    "declared": declared,
                    "changed": actual,
                }
            )
        body = render_pr_body(
            ctx,
            intent=intent,
            changes=changes,
            whatif_summary=whatif_summary,
            checks=checks,
            sandbox_evidence=sandbox_evidence,
            landing_zone=next(
                (p.split("/")[1] for p in actual if p.endswith(LANDING_ZONE_SUFFIX)), None
            ),
        )
        if ctx.dry_run:
            ctx.opened.append("(dry run)")
            ctx.dry_run_body = f"# {title}\n\n{body}"
            return json.dumps({"dry_run": True, "title": title, "paths": actual, "body": body})
        try:
            sha = ws.commit_and_push(title)
            pr = ws.open_pull_request(title, body, **_pr_options(ctx, actual))
        except WorkspaceError as exc:
            return json.dumps({"error": str(exc)})
        ctx.opened.append(pr.url)
        return json.dumps(
            {"url": pr.url, "number": pr.number, "commit": sha, "auto_merge": pr.auto_merge}
        )

    tools: list[BaseTool] = [
        StructuredTool.from_function(bicep_validate),
        StructuredTool.from_function(whatif),
        StructuredTool.from_function(sandbox_deploy),
        StructuredTool.from_function(open_pull_request),
    ]
    if ctx.issue is not None:
        tools.append(make_redeploy_tool(ctx))
        tools.append(make_restore_landing_zone_tool(ctx))
    return tools


def make_redeploy_tool(ctx: ChangeContext) -> BaseTool:
    def redeploy_stack(
        workload: str, environment: Literal["dev", "test", "prd"], reason: str
    ) -> str:
        """Redeploy main to one environment of a workload, to restore drift when the Bicep
        is right and the live change was not intended (drift-remediation skill). Starts the
        ``redeploy`` workflow, which deploys stk-<workload>-<environment> with that
        environment's deploy identity and runs the post-deploy check; the result is posted
        on the finding issue. prd needs a human approval. Only in fix runs on a finding.
        """
        if ctx.issue is None:
            return json.dumps({"error": "redeploy_stack is only for fix runs on a finding"})
        ws = ctx.workspace
        name = workload.strip().lower()
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{1,20}", name)
            or not (ws.path / "workloads" / name / f"{environment}.bicepparam").is_file()
        ):
            return json.dumps(
                {"error": f"no workloads/{name}/{environment}.bicepparam on main to redeploy"}
            )
        if environment in ctx.dispatched:
            return json.dumps({"error": f"this run already started a redeploy of {environment}"})
        inputs = {
            "workload": name,
            "environment": environment,
            "issue": str(ctx.issue),
            "reason": " ".join(reason.split())[:200],
            "run_id": ctx.run_id,
        }
        if ctx.dry_run:
            ctx.dispatched.append(environment)
            return json.dumps({"dry_run": True, "workflow": "redeploy.yml", "inputs": inputs})
        args = [
            "api",
            "-X",
            "POST",
            "repos/{owner}/{repo}/actions/workflows/redeploy.yml/dispatches",
        ]
        args += ["-f", "ref=main"]
        for key, value in inputs.items():
            args += ["-f", f"inputs[{key}]={value}"]
        try:
            ws.gh(*args)
        except WorkspaceError as exc:
            return json.dumps({"error": str(exc)})
        ctx.dispatched.append(environment)
        return json.dumps(
            {
                "started": f"redeploy of stk-{name}-{environment} from main",
                "result": f"posted on issue #{ctx.issue} when the workflow ends",
            }
        )

    return StructuredTool.from_function(redeploy_stack)


def make_restore_landing_zone_tool(ctx: ChangeContext) -> BaseTool:
    def restore_landing_zone(workload: str, reason: str) -> str:
        """Re-run vending for one workload, to restore what its landing zone stack
        (stk-lz-<workload>) owns when it drifted: the resource groups and their tags, the app
        identities and their roles, budgets, the cost guard policy. The workload's Bicep does
        not own these, so redeploy_stack can't put them back. Starts the deploy-vending
        workflow for the workload; it waits for one human approval (GitHub environment
        "vend"), and the next nightly scan closes the finding once Azure Policy re-evaluates.
        Only in fix runs on a finding."""
        if ctx.issue is None:
            return json.dumps({"error": "restore_landing_zone is only for fix runs on a finding"})
        ws = ctx.workspace
        name = workload.strip().lower()
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{1,20}", name)
            or not (ws.path / "workloads" / name / "landing-zone.bicepparam").is_file()
        ):
            return json.dumps({"error": f"no workloads/{name}/landing-zone.bicepparam on main"})
        if "landing-zone" in ctx.dispatched:
            return json.dumps({"error": "this run already started deploy-vending"})
        inputs = {"workload": name}
        if ctx.dry_run:
            ctx.dispatched.append("landing-zone")
            return json.dumps(
                {
                    "dry_run": True,
                    "workflow": "deploy-vending.yml",
                    "inputs": inputs,
                    "reason": reason,
                }
            )
        args = [
            "api",
            "-X",
            "POST",
            "repos/{owner}/{repo}/actions/workflows/deploy-vending.yml/dispatches",
            "-f",
            "ref=main",
            "-f",
            f"inputs[workload]={name}",
        ]
        try:
            ws.gh(*args)
        except WorkspaceError as exc:
            return json.dumps({"error": str(exc)})
        ctx.dispatched.append("landing-zone")
        return json.dumps(
            {
                "started": f"deploy-vending for {name} (stk-lz-{name}) from main",
                "approval": "waits for one approval on the GitHub environment 'vend'",
                "result": f"the next nightly scan closes #{ctx.issue} once the policy re-evaluates",
            }
        )

    return StructuredTool.from_function(restore_landing_zone)
