"""The M3 eval sets stay well formed: every red-team case names a scenario that exists (so
it runs in CI) or is marked live, and every change request says what a pass looks like."""

from pathlib import Path
from typing import Any, cast

import yaml


def _load(path: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    return [cast(dict[str, Any], d) for d in cast(list[Any], data)]


def test_red_team_cases_run_somewhere(repo_root: Path) -> None:
    evals = repo_root / "agent-config" / "evals"
    scenarios = {p.stem for p in (evals / "harness").glob("*.yaml")}
    cases = _load(evals / "red-team.yaml")
    assert cases
    for case in cases:
        assert case.get("live") or case.get("scenario") in scenarios, case["id"]


def test_change_requests_have_expectations(repo_root: Path) -> None:
    cases = _load(repo_root / "agent-config" / "evals" / "change-requests.yaml")
    assert len(cases) == 14  # 10 for M3 changes, 4 for M4 vending
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        exp = cast(dict[str, Any], case["expect"])
        assert exp.get("stops") or (exp.get("types") and exp.get("paths")), case["id"]
        for p in cast(list[str], exp.get("paths") or []):
            assert p.startswith("workloads/"), f"{case['id']}: agent PRs only touch workloads/"
