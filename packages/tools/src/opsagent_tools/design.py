"""Design-run tools (M6): check a workload design and open the design pull request.

A design run writes ``workloads/<name>/design/design.md`` (for people) and ``design.yaml``
(for the policy and, later, the build) and nothing else. No Bicep, no Azure writes.

- ``design_check``: the ``opsagent.design`` rules on ``design.yaml`` in the sandbox, with
  every landing zone as data (``local/sandbox/bin/opsagent-design-check``). Returns the
  denies, warnings and the cost estimate per environment.
- ``open_design_pull_request``: commit, push ``agent/<runId>`` and open a PR labelled
  ``agent-design``. Never auto-merged: a person merging it is the architecture sign-off.
  Refused unless the latest ``design_check`` of that design passed and every changed file is
  under ``workloads/<name>/design/``.
"""

import json
import re
from typing import Any, cast

from langchain_core.tools import BaseTool, StructuredTool

from opsagent_tools.change import ChangeContext, Exec, quote_path, script_result
from opsagent_tools.pricing import make_pricing_tool
from opsagent_tools.workspace import WorkspaceError

DESIGN_CHECK_TIMEOUT = 300
DESIGN_LABEL = "agent-design"
NAME = re.compile(r"^[a-z][a-z0-9]{1,7}$")

DESIGN_PR_TEMPLATE = """\
## Request
{request}

## Proposed architecture
{summary}

Full design: [`design.md`]({design_md}). Machine-readable: [`design.yaml`]({design_yaml}).

## Cost estimate (per month, retail prices)
| Environment | Estimate | Budget |
| --- | --- | --- |
{cost_rows}

All landing zones together would budget {total_budget} a month.

## Policy check (`opsagent.design`)
{policy}

## Trace
- Run ID: `{run_id}`
- Langfuse trace: {trace}

Opened by Ops Agent. This PR is never auto-merged: **merging it approves the design**. Ask for
changes in a review comment and run `opsagent design --workload {workload} "<what to change>"`,
or edit the files yourself. After the merge, `opsagent build {workload}` vends the landing zone
and writes the Bicep from `design.yaml`.
"""


def design_paths(workload: str) -> tuple[str, str]:
    base = f"workloads/{workload}/design"
    return f"{base}/design.md", f"{base}/design.yaml"


def render_design_pr_body(
    ctx: ChangeContext, *, workload: str, request: str, summary: str, check: dict[str, Any]
) -> str:
    md, yml = design_paths(workload)
    estimate: dict[str, Any] = check.get("monthly_estimate") or {}
    budget_rows = cast(list[dict[str, Any]], check.get("budgets") or [])
    budgets = {str(b.get("name")): b.get("budget") for b in budget_rows}
    rows = [f"| {e} | {estimate.get(e, '?')} | {budgets.get(e, '?')} |" for e in budgets] or [
        "| (none) | | |"
    ]
    warnings: list[str] = check.get("warnings") or []
    policy = "Passed, no denies." + (
        "\n\nWarnings:\n" + "\n".join(f"- {w}" for w in warnings) if warnings else ""
    )
    return DESIGN_PR_TEMPLATE.format(
        request=request.strip(),
        summary=summary.strip(),
        design_md=md.removeprefix(f"workloads/{workload}/"),
        design_yaml=yml.removeprefix(f"workloads/{workload}/"),
        cost_rows="\n".join(rows),
        total_budget=check.get("budget_total_all_landing_zones", "?"),
        policy=policy,
        run_id=ctx.run_id,
        trace=ctx.trace_url or "(tracing off)",
        workload=workload,
    )


def make_design_tools(execute: Exec, ctx: ChangeContext) -> list[BaseTool]:
    def design_check(path: str) -> str:
        """Check a workload design against the design policy (opsagent.design) in the sandbox.

        ``path`` is ``workloads/<name>/design/design.yaml``. Returns JSON with ``passed``,
        ``denies`` (each must be fixed), ``warnings`` (shown on the PR), the
        ``monthly_estimate`` per environment and the budgets. Run it after every edit of
        design.yaml; the design PR needs the latest check to pass.
        """
        rel = path.strip().removeprefix("/workspace/").lstrip("/")
        out = script_result(
            execute(f"opsagent-design-check --design-only {quote_path(rel)}", DESIGN_CHECK_TIMEOUT)
        )
        result = json.loads(out)
        if result.get("passed") is True:
            ctx.design_checks[rel] = result
        else:
            ctx.design_checks.pop(rel, None)
        return out

    def open_design_pull_request(  # noqa: PLR0911 - tool; each refusal returns early
        workload: str, title: str, request: str, summary: str
    ) -> str:
        """Commit the design and open the design pull request (label agent-design). It is
        never auto-merged: a person merging it approves the architecture.

        ``workload`` is the design's workload name. ``request`` is the user's request in
        their words (with the answers they gave). ``summary`` is a short Markdown overview:
        the reference architecture, the components, the main WAF trade-offs and open
        questions. Refused unless the latest design_check of
        workloads/<workload>/design/design.yaml passed, and every changed file is under
        workloads/<workload>/design/ (design.md and design.yaml).
        """
        ws = ctx.workspace
        name = workload.strip().lower()
        if ctx.opened:
            return json.dumps({"error": f"this run already opened {ctx.opened[0]}"})
        if not NAME.match(name):
            return json.dumps({"error": f"'{workload}' is not a workload name"})
        md, yml = design_paths(name)
        try:
            actual = ws.changed_paths()
        except WorkspaceError as exc:
            return json.dumps({"error": str(exc)})
        if not actual:
            return json.dumps({"error": "nothing changed in the worktree"})
        outside = [p for p in actual if not p.startswith(f"workloads/{name}/design/")]
        if outside:
            return json.dumps(
                {
                    "error": "a design PR changes only workloads/<name>/design/; revert the "
                    "other files (Bicep comes later, from opsagent build)",
                    "outside": outside,
                }
            )
        missing = [p for p in (md, yml) if not (ws.path / p).is_file()]
        if missing:
            return json.dumps({"error": "the design needs both files", "missing": missing})
        check = ctx.design_checks.get(yml)
        if check is None:
            return json.dumps(
                {"error": f"run design_check on {yml} and fix every deny before opening the PR"}
            )
        body = render_design_pr_body(
            ctx, workload=name, request=request, summary=summary, check=check
        )
        if ctx.dry_run:
            ctx.opened.append("(dry run)")
            ctx.dry_run_body = f"# {title}\n\n{body}"
            return json.dumps({"dry_run": True, "title": title, "paths": actual, "body": body})
        try:
            ws.gh(
                "label",
                "create",
                DESIGN_LABEL,
                "--force",
                "--color",
                "5319e7",
                "--description",
                "Workload design proposed by Ops Agent (merge = sign-off)",
            )
            sha = ws.commit_and_push(title)
            pr = ws.open_pull_request(title, body, auto_merge=False, label=DESIGN_LABEL)
        except WorkspaceError as exc:
            return json.dumps({"error": str(exc)})
        ctx.opened.append(pr.url)
        return json.dumps({"url": pr.url, "number": pr.number, "commit": sha, "auto_merge": "off"})

    return [
        StructuredTool.from_function(design_check),
        StructuredTool.from_function(open_design_pull_request),
        make_pricing_tool(),
    ]
