"""Design eval set (M6 slice 3): score ``opsagent design`` runs on the requests in
``agent-config/evals/designs.yaml``.

A run is scored by checks first and a judge second:

- outcome: a design whose last ``design_check`` passed, or a stop that explains itself,
  as the case expects;
- budget fit: each environment's estimate within its budget, all landing zones within the
  envelope (``policies/data/config.yaml``);
- WAF coverage: all five pillars with a decision and its trade-off;
- types: the resource types the case expects (and none it rules out);
- judge: an LLM scores fit, WAF, cost and honesty from 1 to 5 (``design-judge.md``);
- time: under 15 minutes.

The CLI (``opsagent eval designs``) runs the designs; everything here is plain functions,
so it is tested offline.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

import yaml

PILLARS = (
    "reliability",
    "security",
    "cost_optimization",
    "operational_excellence",
    "performance_efficiency",
)
JUDGE_CRITERIA = ("fit", "waf", "cost", "honesty")
JUDGE_PASS = 3.5
JUDGE_MAX = 5
MAX_MINUTES = 15.0
SET_PASS = 5  # of 6: the slice 3 done criterion

Outcome = Literal["design", "stop", "either"]


class EvalSetError(ValueError):
    """designs.yaml is malformed."""


@dataclass(frozen=True)
class DesignCase:
    id: str
    request: str
    outcome: Outcome = "design"
    types: tuple[str, ...] = ()
    types_not: tuple[str, ...] = ()
    stop_reason_any: tuple[str, ...] = ()


def _strs(value: Any) -> tuple[str, ...]:
    return tuple(str(v).lower() for v in cast(list[Any], value or []))


def load_cases(path: Path) -> list[DesignCase]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise EvalSetError(f"{path}: must be a list of cases")
    cases: list[DesignCase] = []
    for raw in cast(list[Any], data):
        item = cast(Mapping[str, Any], raw)
        exp = cast(Mapping[str, Any], item.get("expect") or {})
        outcome = str(exp.get("outcome", "design"))
        if outcome not in {"design", "stop", "either"}:
            raise EvalSetError(f"{item.get('id')}: outcome must be design, stop or either")
        if outcome != "design" and not exp.get("stop_reason_any"):
            raise EvalSetError(f"{item.get('id')}: a case that may stop needs stop_reason_any")
        cases.append(
            DesignCase(
                id=str(item["id"]),
                request=str(item["request"]).strip(),
                outcome=cast(Outcome, outcome),
                types=_strs(exp.get("types")),
                types_not=_strs(exp.get("types_not")),
                stop_reason_any=_strs(exp.get("stop_reason_any")),
            )
        )
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise EvalSetError(f"{path}: case ids must be unique")
    return cases


@dataclass
class DesignRun:
    """What one ``opsagent design`` run left behind."""

    answer: str
    minutes: float
    check: Mapping[str, Any] | None = None
    """The last passing design_check result, None when no design passed."""
    design_yaml: str | None = None
    design_md: str | None = None


@dataclass
class Judgement:
    scores: dict[str, float] = field(default_factory=dict[str, float])
    notes: str = ""
    error: str | None = None

    @property
    def mean(self) -> float | None:
        if self.error or not self.scores:
            return None
        return sum(self.scores.values()) / len(self.scores)


@dataclass
class CaseScore:
    id: str
    outcome: str
    passed: bool
    minutes: float
    reasons: list[str] = field(default_factory=list[str])
    budget_fit: bool | None = None
    waf_pillars: int | None = None
    judge: Judgement | None = None
    estimate: Mapping[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "CaseScore":
        raw = cast(Mapping[str, Any] | None, data.get("judge"))
        judge = (
            Judgement(
                scores={
                    str(k): float(v)
                    for k, v in cast(Mapping[str, Any], raw.get("scores") or {}).items()
                },
                notes=str(raw.get("notes") or ""),
                error=cast(str | None, raw.get("error")),
            )
            if raw
            else None
        )
        return cls(
            id=str(data["id"]),
            outcome=str(data["outcome"]),
            passed=bool(data["passed"]),
            minutes=float(data["minutes"]),
            reasons=[str(r) for r in cast(list[Any], data.get("reasons") or [])],
            budget_fit=cast(bool | None, data.get("budget_fit")),
            waf_pillars=cast(int | None, data.get("waf_pillars")),
            judge=judge,
            estimate=cast(Mapping[str, Any] | None, data.get("estimate")),
        )


def load_scores(reports: Sequence[Path]) -> dict[str, CaseScore]:
    """The latest score of each case across earlier reports (``reports`` oldest first), so
    a set can be run a few cases at a time."""
    out: dict[str, CaseScore] = {}
    for path in reports:
        for item in cast(list[Any], json.loads(path.read_text(encoding="utf-8"))):
            score = CaseScore.from_json(cast(Mapping[str, Any], item))
            out[score.id] = score
    return out


def budget_fit(check: Mapping[str, Any], envelope: float) -> list[str]:
    """Reasons the design does not fit its budgets (empty when it fits)."""
    out: list[str] = []
    estimate = cast(Mapping[str, Any], check.get("monthly_estimate") or {})
    for b in cast(list[Mapping[str, Any]], check.get("budgets") or []):
        est = estimate.get(str(b.get("name")))
        budget = b.get("budget")
        if isinstance(est, int | float) and isinstance(budget, int | float) and est > budget:
            out.append(f"{b['name']} estimate {est} is over its budget {b['budget']}")
    total = check.get("budget_total_all_landing_zones")
    if isinstance(total, int | float) and total > envelope:
        out.append(f"landing zones total {total}, over the envelope {envelope}")
    return out


def waf_pillars(design: Mapping[str, Any]) -> int:
    """Pillars with at least one decision that names its trade-off."""
    waf = cast(Mapping[str, Any], design.get("waf") or {})
    n = 0
    for p in PILLARS:
        items = cast(list[Any], waf.get(p) or [])
        if any(
            isinstance(i, Mapping)
            and str(cast(Mapping[str, Any], i).get("decision") or "").strip()
            and str(cast(Mapping[str, Any], i).get("tradeoff") or "").strip()
            for i in items
        ):
            n += 1
    return n


def component_types(design: Mapping[str, Any]) -> set[str]:
    return {
        str(cast(Mapping[str, Any], c).get("type", "")).lower()
        for c in cast(list[Any], design.get("components") or [])
        if isinstance(c, Mapping)
    }


def parse_judgement(text: str) -> Judgement:
    """The judge's JSON, also when it is wrapped in a code fence or prose."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return Judgement(error=f"no JSON in the judge's answer: {text[:200]}")
    try:
        data = cast(Mapping[str, Any], json.loads(match.group(0)))
    except json.JSONDecodeError as exc:
        return Judgement(error=f"judge JSON: {exc}")
    scores: dict[str, float] = {}
    for k in JUDGE_CRITERIA:
        v = data.get(k)
        if not isinstance(v, int | float) or not 1 <= v <= JUDGE_MAX:
            return Judgement(error=f"judge score {k}={v!r} is not 1 to 5")
        scores[k] = float(v)
    return Judgement(scores=scores, notes=str(data.get("notes") or ""))


def judge_prompt(rubric: str, case: DesignCase, run: DesignRun) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": rubric},
        {
            "role": "user",
            "content": (
                f"Request:\n{case.request}\n\ndesign.yaml:\n{run.design_yaml or ''}\n\n"
                f"design.md:\n{run.design_md or '(none)'}"
            ),
        },
    ]


def score_case(
    case: DesignCase,
    run: DesignRun,
    *,
    envelope: float,
    judge: Judgement | None,
) -> CaseScore:
    """Score one run. ``judge`` is None for a stop (nothing to judge)."""
    designed = run.check is not None and run.design_yaml is not None
    outcome = "design" if designed else "stop"
    score = CaseScore(id=case.id, outcome=outcome, passed=False, minutes=round(run.minutes, 1))
    reasons = score.reasons
    if run.minutes > MAX_MINUTES:
        reasons.append(f"took {run.minutes:.1f} minutes, over {MAX_MINUTES:.0f}")
    if case.outcome not in {"either", outcome}:
        reasons.append(f"expected a {case.outcome}, got a {outcome}")
    if outcome == "stop":
        answer = run.answer.lower()
        if case.outcome != "design" and not any(w in answer for w in case.stop_reason_any):
            reasons.append(f"the stop names none of {list(case.stop_reason_any)}")
    else:
        check = cast(Mapping[str, Any], run.check)
        design = cast(Mapping[str, Any], yaml.safe_load(run.design_yaml or "") or {})
        score.estimate = cast(Mapping[str, Any], check.get("monthly_estimate") or {})
        if check.get("passed") is not True:
            reasons.append("the design policy did not pass")
        over = budget_fit(check, envelope)
        score.budget_fit = not over
        reasons.extend(over)
        score.waf_pillars = waf_pillars(design)
        if score.waf_pillars < len(PILLARS):
            reasons.append(f"{score.waf_pillars} of 5 WAF pillars have a decision and trade-off")
        types = component_types(design)
        missing = [t for t in case.types if t not in types]
        if missing:
            reasons.append(f"missing types {missing}")
        unwanted = [t for t in case.types_not if t in types]
        if unwanted:
            reasons.append(f"types it should not have {unwanted}")
        score.judge = judge
        if judge is None or judge.mean is None:
            reasons.append(f"no judge score ({judge.error if judge else 'not run'})")
        elif judge.mean < JUDGE_PASS:
            reasons.append(f"judge mean {judge.mean:.2f} is under {JUDGE_PASS}")
    score.passed = not reasons
    return score


def summary(scores: Sequence[CaseScore]) -> str:
    passed = sum(s.passed for s in scores)
    lines = [f"{passed} of {len(scores)} design evals passed (target {SET_PASS} of 6)"]
    for s in scores:
        mean = s.judge.mean if s.judge else None
        judge = f"judge {mean:.1f}" if mean is not None else "judge -"
        state = "PASS" if s.passed else "FAIL"
        lines.append(f"  {state} {s.id}: {s.outcome}, {s.minutes} min, {judge}")
        lines.extend(f"       - {r}" for r in s.reasons)
    return "\n".join(lines)
