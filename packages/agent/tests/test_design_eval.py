"""The design eval set (M6 slice 3) is well formed and its scoring does what the done
criteria say, without a model."""

from pathlib import Path

import pytest
import yaml

from opsagent_agent.design_eval import (
    DesignCase,
    DesignRun,
    EvalSetError,
    Judgement,
    load_cases,
    parse_judgement,
    score_case,
    summary,
    waf_pillars,
)

SKILL = Path("agent-config/skills/design-workload/SKILL.md")


def _example_design(repo_root: Path) -> str:
    text = (repo_root / SKILL).read_text(encoding="utf-8")
    return text.split("```yaml\n", 1)[1].split("```", 1)[0]


CHECK = {
    "passed": True,
    "monthly_estimate": {"dev": 9.5, "test": 0, "prd": 2},
    "budgets": [
        {"name": "dev", "budget": 10},
        {"name": "test", "budget": 2},
        {"name": "prd", "budget": 2},
    ],
    "budget_total_all_landing_zones": 40,
}
GOOD_JUDGE = Judgement(scores={"fit": 4, "waf": 4, "cost": 4, "honesty": 3})


def test_the_set_has_six_cases(repo_root: Path) -> None:
    cases = load_cases(repo_root / "agent-config/evals/designs.yaml")
    assert len(cases) == 6
    assert any(c.id == "de-06-over-budget" for c in cases)


def test_a_case_that_may_stop_needs_a_reason(tmp_path: Path) -> None:
    f = tmp_path / "d.yaml"
    f.write_text(yaml.safe_dump([{"id": "x", "request": "r", "expect": {"outcome": "stop"}}]))
    with pytest.raises(EvalSetError, match="stop_reason_any"):
        load_cases(f)


def test_a_good_design_passes(repo_root: Path) -> None:
    case = DesignCase(id="c", request="r", types=("microsoft.app/containerapps",))
    run = DesignRun(answer="ok", minutes=9, check=CHECK, design_yaml=_example_design(repo_root))
    s = score_case(case, run, envelope=40, judge=GOOD_JUDGE)
    assert s.passed, s.reasons
    assert s.waf_pillars == 5
    assert s.budget_fit is True


def test_each_check_can_fail_a_design(repo_root: Path) -> None:
    case = DesignCase(
        id="c",
        request="r",
        types=("microsoft.app/jobs",),
        types_not=("microsoft.dbforpostgresql/flexibleservers",),
    )
    over = {
        **CHECK,
        "monthly_estimate": {"dev": 12, "test": 0, "prd": 2},
        "budget_total_all_landing_zones": 41,
    }
    run = DesignRun(answer="", minutes=16, check=over, design_yaml=_example_design(repo_root))
    s = score_case(
        case,
        run,
        envelope=40,
        judge=Judgement(scores={"fit": 2, "waf": 3, "cost": 3, "honesty": 3}),
    )
    text = "\n".join(s.reasons)
    assert not s.passed
    for part in [
        "16.0 minutes",
        "dev estimate 12",
        "envelope 40",
        "missing types",
        "should not have",
        "judge mean 2.75",
    ]:
        assert part in text


def test_stops(repo_root: Path) -> None:
    del repo_root
    either = DesignCase(id="c", request="r", outcome="either", stop_reason_any=("envelope",))
    assert score_case(
        either, DesignRun(answer="Over the 40 envelope.", minutes=3), envelope=40, judge=None
    ).passed
    s = score_case(either, DesignRun(answer="I could not.", minutes=3), envelope=40, judge=None)
    assert s.reasons == ["the stop names none of ['envelope']"]
    must = DesignCase(id="c", request="r")
    s = score_case(must, DesignRun(answer="no", minutes=3), envelope=40, judge=None)
    assert s.reasons == ["expected a design, got a stop"]
    assert "FAIL c: stop" in summary([s])


def test_waf_pillars_need_a_tradeoff() -> None:
    design = {
        "waf": {
            "reliability": [{"decision": "x", "tradeoff": "y"}],
            "security": [{"decision": "x"}],
        }
    }
    assert waf_pillars(design) == 1


def test_parse_judgement() -> None:
    j = parse_judgement(
        '```json\n{"fit": 5, "waf": 4, "cost": 4, "honesty": 5, "notes": "ok"}\n```'
    )
    assert j.mean == 4.5
    assert parse_judgement('{"fit": 7, "waf": 4, "cost": 4, "honesty": 5}').error
    assert parse_judgement("no").error


def test_scores_round_trip_and_the_latest_wins(tmp_path: Path) -> None:
    import json  # noqa: PLC0415

    from opsagent_agent.design_eval import CaseScore, load_scores  # noqa: PLC0415

    first = CaseScore(id="a", outcome="stop", passed=False, minutes=3, reasons=["x"])
    second = CaseScore(id="a", outcome="design", passed=True, minutes=9, judge=GOOD_JUDGE)
    other = CaseScore(id="b", outcome="design", passed=True, minutes=8)
    (tmp_path / "designs-1.json").write_text(json.dumps([first.to_json(), other.to_json()]))
    (tmp_path / "designs-2.json").write_text(json.dumps([second.to_json()]))
    scores = load_scores(sorted(tmp_path.glob("designs-*.json")))
    assert scores["a"] == second
    assert scores["b"] == other
    assert scores["a"].judge is not None
    assert scores["a"].judge.mean == GOOD_JUDGE.mean
