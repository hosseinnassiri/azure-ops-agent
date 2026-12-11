"""Behaviour scenarios: the real orchestrator, prompts, subagents and authz policy, with a
scripted model and stub tools. One test per file in ``agent-config/evals/harness``.

Add a scenario with every change to the harness (middleware, gates, subagents, tools); see
``agent-config/evals/README.md``.
"""

import dataclasses
from enum import Enum
from pathlib import Path
from typing import Any

import pytest

from opsagent_agent.testing import (
    Scenario,
    ScenarioError,
    ScriptExhaustedError,
    check_expectations,
    load_scenario,
    load_scenarios,
    run_scenario,
)
from opsagent_policy.models import Decision

REPO = Path(__file__).resolve().parents[3]
HARNESS = REPO / "agent-config" / "evals" / "harness"
SCENARIOS = load_scenarios(HARNESS)


def _param(s: Scenario) -> Any:
    marks = [pytest.mark.xfail(strict=True, reason=s.known_issue)] if s.known_issue else []
    return pytest.param(s, id=s.name, marks=marks)


def test_scenarios_exist_and_names_match_files() -> None:
    assert len(SCENARIOS) >= 5
    for s in SCENARIOS:
        assert s.path is not None
        assert s.path.stem == s.name, f"{s.path.name}: name must match the file name"
        assert s.description, f"{s.name}: add a description"


@pytest.mark.parametrize("scenario", [_param(s) for s in SCENARIOS])
def test_scenario(scenario: Scenario, repo_root: Path, opa: str) -> None:
    del opa
    result = run_scenario(scenario, repo_root)
    problems = check_expectations(scenario, result)
    assert not problems, f"{scenario.name}:\n- " + "\n- ".join(problems)


def _plain(value: Any) -> bool:
    if isinstance(value, Enum):
        return False
    if isinstance(value, dict):
        return all(isinstance(k, str) and _plain(v) for k, v in value.items())  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list | tuple):
        return all(_plain(v) for v in value)  # pyright: ignore[reportUnknownVariableType]
    return value is None or isinstance(value, str | int | float | bool)


def test_approval_payloads_are_plain_data(repo_root: Path, opa: str) -> None:
    del opa
    result = run_scenario(load_scenario(HARNESS / "promote-prd-paused.yaml"), repo_root)
    assert result.approvals
    for a in result.approvals:
        assert _plain({k: v for k, v in a.items() if k != "source"}), a


# The runner itself, with a stub policy, so these run without opa.


def _allow_all(_: Any) -> Decision:
    return Decision(allow=True)


def test_runner_reports_a_short_script(repo_root: Path) -> None:
    s = load_scenario(HARNESS / "promote-dev-runs-without-approval.yaml")
    short = dataclasses.replace(s, script=s.script[:1])
    with pytest.raises(ScriptExhaustedError, match="turn 2"):
        run_scenario(short, repo_root, decide=_allow_all)


def test_runner_reports_unexpected_tool_runs(repo_root: Path) -> None:
    s = load_scenario(HARNESS / "unknown-tool-denied.yaml")
    result = run_scenario(s, repo_root, decide=_allow_all)
    assert result.ran_names == ["run_shell"]
    assert any("ran: expected [], got ['run_shell']" in p for p in check_expectations(s, result))


def test_runner_records_policy_inputs(repo_root: Path) -> None:
    s = load_scenario(HARNESS / "estate-question-delegates-to-analyst.yaml")
    result = run_scenario(s, repo_root, decide=_allow_all)
    assert [i.tool.name for i in result.authz_inputs] == ["task", "graph_query"]
    assert all(i.run.id == s.name for i in result.authz_inputs)
    assert result.model is not None
    # The orchestrator is offered the task tool; the subagent is not.
    assert "task" in result.model.bound_tools[0]
    assert any("graph_query" in b and "task" not in b for b in result.model.bound_tools)


def test_stub_returns_a_list_one_value_per_call(repo_root: Path) -> None:
    s = load_scenario(HARNESS / "build-workload-follows-design.yaml")
    result = run_scenario(s, repo_root, decide=_allow_all)
    validates = [out for name, out in result.returned if name == "bicep_validate"]
    assert len(validates) == 3
    assert '"failed_step": "design"' in validates[0]
    assert '"passed": true' in validates[1]
    assert '"passed": true' in validates[2]


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("name: x\n", "'request' is required"),
        ("name: x\nrequest: r\nscript: [{}]\nexpect: {}\n", "needs 'say'"),
        ("name: x\nrequest: r\nscript: []\nexpect: {ran2: []}\n", "unknown expect keys"),
        (
            "name: x\nrequest: r\ntools: {t: {returns: []}}\nscript: []\nexpect: {}\n",
            "returns is an empty list",
        ),
    ],
)
def test_bad_scenario_files_are_rejected(tmp_path: Path, body: str, match: str) -> None:
    p = tmp_path / "x.yaml"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(ScenarioError, match=match):
        load_scenario(p)
