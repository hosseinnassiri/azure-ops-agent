"""``opsagent eval``: model evals that need the real model and sandbox, run on demand.

``opsagent eval designs`` (M6 slice 3) runs ``opsagent design --no-pr --no-input`` for each
request in ``agent-config/evals/designs.yaml`` and scores it (``opsagent_agent.design_eval``).
Nothing is pushed or deployed; it spends model tokens and about 10 minutes a case. The
report goes to ``.opsagent/evals/designs-<time>.json``.
"""

import json
import os
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

import typer
import yaml

from opsagent_cli.agent import (
    ChangeOutcome,
    change_failed,
    design_request,
    fail,
    load_settings,
    run_change,
)

app = typer.Typer(help="Model evals against the real model and sandbox (on demand, not CI).")

CASES = Path("agent-config/evals/designs.yaml")
RUBRIC = Path("agent-config/evals/design-judge.md")


def _envelope(root: Path) -> float:
    cfg = yaml.safe_load((root / "policies/data/config.yaml").read_text(encoding="utf-8"))
    return float(cfg["opsagent_config"]["vending"]["budget_envelope"])


def picked_run(out: ChangeOutcome) -> tuple[Mapping[str, Any] | None, str | None, str | None]:
    """The passing design_check and the files of the design it checked."""
    checks = out.design_checks
    files = out.design_files
    if not checks:
        return None, None, None
    path, check = list(checks.items())[-1]
    md = path.removesuffix("design.yaml") + "design.md"
    return cast(Mapping[str, Any], check), files.get(path), files.get(md)


CaseIds = Annotated[list[str] | None, typer.Argument(help="Case ids to run (default: all six).")]


@app.command("designs")
def designs(ids: CaseIds = None) -> None:
    """Run the design eval set: each request through a design run (no PR), scored by the
    design policy, budget fit, WAF coverage, expected types, an LLM judge and time."""
    from opsagent_agent.design_eval import (  # noqa: PLC0415
        SET_PASS,
        DesignRun,
        judge_prompt,
        load_cases,
        parse_judgement,
        score_case,
        summary,
    )

    root = Path(os.getcwd())
    cases = load_cases(root / CASES)
    if ids:
        unknown = sorted(set(ids) - {c.id for c in cases})
        if unknown:
            fail(ValueError(f"unknown case ids {unknown}"))
        cases = [c for c in cases if c.id in ids]
    try:
        settings = load_settings(root)
        from opsagent_agent.models import foundry_model_factory  # noqa: PLC0415
        from opsagent_core import ModelRole  # noqa: PLC0415

        judge_model = foundry_model_factory(settings)(ModelRole.STRONG)
    except Exception as exc:
        if change_failed(exc):
            fail(exc)
        raise
    rubric = (root / RUBRIC).read_text(encoding="utf-8")
    envelope = _envelope(root)
    scores: list[Any] = []
    for case in cases:
        typer.secho(f"\n=== {case.id}", fg=typer.colors.CYAN, bold=True)
        start = time.monotonic()
        try:
            out = run_change(
                root,
                design_request(case.request, None, no_input=True),
                no_input=True,
                no_pr=True,
                design=True,
            )
        except Exception as exc:
            if not change_failed(exc):
                raise
            typer.secho(f"run failed: {exc}", fg=typer.colors.RED, err=True)
            run = DesignRun(answer=f"run failed: {exc}", minutes=(time.monotonic() - start) / 60)
        else:
            check, design_yaml, design_md = picked_run(out)
            run = DesignRun(
                answer=out.answer,
                minutes=(time.monotonic() - start) / 60,
                check=check,
                design_yaml=design_yaml,
                design_md=design_md,
            )
        judgement = None
        if run.check is not None and run.design_yaml is not None:
            reply = judge_model.invoke(judge_prompt(rubric, case, run))
            judgement = parse_judgement(str(getattr(reply, "text", "") or reply.content))
        score = score_case(case, run, envelope=envelope, judge=judgement)
        scores.append(score)
        typer.echo(summary([score]).split("\n", 1)[1])
    report_dir = root / ".opsagent" / "evals"
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / f"designs-{datetime.now(UTC).strftime('%Y%m%d-%H%M')}.json"
    report.write_text(json.dumps([s.to_json() for s in scores], indent=2), encoding="utf-8")
    typer.echo("\n" + summary(scores))
    typer.secho(f"report: {report}", fg=typer.colors.BRIGHT_BLACK, err=True)
    if not ids and sum(s.passed for s in scores) < SET_PASS:
        raise typer.Exit(code=1)
