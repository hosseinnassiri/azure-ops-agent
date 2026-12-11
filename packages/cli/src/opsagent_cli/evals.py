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


ResumeOpt = Annotated[
    bool,
    typer.Option(
        "--resume",
        help="Skip cases already scored in earlier reports and count their scores, so the "
        "set can run a few cases at a time.",
    ),
]


def _judge_model(root: Path) -> Any:
    """The strong model judges (the same Foundry deployment as the solution architect)."""
    try:
        settings = load_settings(root)
        from opsagent_agent.models import foundry_model_factory  # noqa: PLC0415
        from opsagent_core import ModelRole  # noqa: PLC0415

        return foundry_model_factory(settings)(ModelRole.STRONG)
    except Exception as exc:
        if change_failed(exc):
            fail(exc)
        raise


def _design_run(root: Path, case: Any) -> tuple[Any, bool]:
    """One non-interactive design run with no PR; False when the run itself failed (a setup
    error, or a model error such as a 429 that outlasted the retries): the case is shown as
    failed, not saved, and the next case runs."""
    from opsagent_agent.design_eval import DesignRun  # noqa: PLC0415

    start = time.monotonic()
    try:
        out = run_change(
            root,
            design_request(case.request, None, no_input=True),
            no_input=True,
            no_pr=True,
            design=True,
        )
    except Exception as exc:  # one case failing must not end the set
        typer.secho(f"run failed: {type(exc).__name__}: {exc}", fg=typer.colors.RED, err=True)
        return DesignRun(
            answer=f"run failed: {exc}", minutes=(time.monotonic() - start) / 60
        ), False
    check, design_yaml, design_md = picked_run(out)
    run = DesignRun(
        answer=out.answer,
        minutes=(time.monotonic() - start) / 60,
        check=check,
        design_yaml=design_yaml,
        design_md=design_md,
    )
    return run, True


@app.command("designs")
def designs(ids: CaseIds = None, resume: ResumeOpt = False) -> None:
    """Run the design eval set: each request through a design run (no PR), scored by the
    design policy, budget fit, WAF coverage, expected types, an LLM judge and time. The
    report is written after every case, so a stopped run keeps what it finished."""
    from opsagent_agent.design_eval import (  # noqa: PLC0415
        SET_PASS,
        judge_prompt,
        load_cases,
        load_scores,
        parse_judgement,
        score_case,
        summary,
    )

    root = Path(os.getcwd())
    cases = load_cases(root / CASES)
    all_ids = [c.id for c in cases]
    report_dir = root / ".opsagent" / "evals"
    earlier = load_scores(sorted(report_dir.glob("designs-*.json"))) if resume else {}
    if ids:
        unknown = sorted(set(ids) - {c.id for c in cases})
        if unknown:
            fail(ValueError(f"unknown case ids {unknown}"))
        cases = [c for c in cases if c.id in ids]
    cases = [c for c in cases if c.id not in earlier]
    for case_id in earlier:
        typer.secho(f"{case_id}: scored earlier, skipped (--resume)", err=True)
    judge_model = _judge_model(root)
    rubric = (root / RUBRIC).read_text(encoding="utf-8")
    envelope = _envelope(root)
    scores: list[Any] = []
    crashed: set[str] = set()
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / f"designs-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}.json"
    for case in cases:
        typer.secho(f"\n=== {case.id}", fg=typer.colors.CYAN, bold=True)
        run, ok = _design_run(root, case)
        if not ok:
            crashed.add(case.id)  # not saved: --resume runs it again
        judgement = None
        if run.check is not None and run.design_yaml is not None:
            reply = judge_model.invoke(judge_prompt(rubric, case, run))
            judgement = parse_judgement(str(getattr(reply, "text", "") or reply.content))
        score = score_case(case, run, envelope=envelope, judge=judgement)
        scores.append(score)
        typer.echo(summary([score]).split("\n", 1)[1])
        saved = [s.to_json() for s in scores if s.id not in crashed]
        report.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    merged = {**earlier, **{s.id: s for s in scores}}
    every = [merged[i] for i in all_ids if i in merged]
    typer.echo("\n" + summary(every))
    if scores:
        typer.secho(f"report: {report}", fg=typer.colors.BRIGHT_BLACK, err=True)
    left = [i for i in all_ids if i not in merged]
    if left:
        typer.secho(f"not scored yet: {', '.join(left)}", err=True)
    elif sum(s.passed for s in every) < SET_PASS:
        raise typer.Exit(code=1)
