"""Run budgets: metering, the stop before the next model call, the monthly ledger."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from opsagent_agent.budget import (
    STOP_PREFIX,
    BudgetExceededError,
    RunBudget,
    TokenBudgetMiddleware,
    TokenMeter,
    UsageLedger,
    open_meter,
    price_for,
)
from opsagent_agent.testing import ScriptedChatModel
from opsagent_core.settings import BudgetSettings

PRICES = {"gpt-5.4": (3.45, 0.35, 20.70), "gpt-5.4-mini": (1.04, 0.10, 6.21)}


def usage(inp: int, out: int, cached: int = 0) -> dict[str, Any]:
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": inp + out,
        "input_token_details": {"cache_read": cached},
    }


def meter(tokens: int = 1_000_000, cost: float = 100.0, **kw: Any) -> TokenMeter:
    return TokenMeter(budget=RunBudget("change", tokens, cost), prices=PRICES, **kw)


def test_price_for_picks_the_longest_deployment_prefix() -> None:
    assert price_for("gpt-5.4", PRICES) == PRICES["gpt-5.4"]
    assert price_for("gpt-5.4-2026-03-05", PRICES) == PRICES["gpt-5.4"]
    assert price_for("gpt-5.4-mini-2026-03-17", PRICES) == PRICES["gpt-5.4-mini"]
    # Unknown: the highest price of each kind, never free.
    assert price_for("gpt-9", PRICES) == (3.45, 0.35, 20.70)


def test_meter_prices_cached_input_separately() -> None:
    m = meter()
    m.add("gpt-5.4", usage(1_000_000, 100_000, cached=800_000))
    u = m.by_model["gpt-5.4"]
    assert (u.input, u.cached, u.output, u.calls) == (200_000, 800_000, 100_000, 1)
    assert m.tokens == 1_100_000
    assert m.cost == pytest.approx(0.2 * 3.45 + 0.8 * 0.35 + 0.1 * 20.70)


def test_exhausted_by_tokens_cost_or_month() -> None:
    assert meter().exhausted() is None
    m = meter(tokens=1000)
    m.add("gpt-5.4", usage(900, 100))
    assert "tokens" in (m.exhausted() or "")
    m = meter(cost=1.0)
    m.add("gpt-5.4", usage(0, 50_000))  # 1.035
    assert "cost" in (m.exhausted() or "")
    m = meter(month_spent=14.5, monthly_cap=15.0)
    m.add("gpt-5.4", usage(0, 30_000))  # 0.62
    assert "monthly cap" in (m.exhausted() or "")


def test_start_turn_gives_each_question_its_budget_but_not_the_month() -> None:
    m = meter(tokens=1000, month_spent=0.0, monthly_cap=15.0)
    m.add("gpt-5.4", usage(900, 100))
    assert m.exhausted() is not None
    m.start_turn()
    assert m.exhausted() is None
    assert m.tokens == 1000


def _agent(m: TokenMeter, replies: list[AIMessage]) -> Any:
    @tool
    def look(what: str) -> str:
        """Look something up."""
        return f"found {what}"

    model = ScriptedChatModel(script=replies)
    return create_agent(model, tools=[look], middleware=[TokenBudgetMiddleware(m)])


def _call(n: int) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "look", "args": {"what": str(n)}, "id": f"c{n}"}],
        usage_metadata=usage(600, 100),  # pyright: ignore[reportArgumentType]
        response_metadata={"model_name": "gpt-5.4-2026-03-05"},
    )


def test_middleware_stops_the_run_before_the_next_model_call() -> None:
    m = meter(tokens=1000)
    agent = _agent(m, [_call(1), _call(2), _call(3), AIMessage(content="done")])
    state = agent.invoke({"messages": [{"role": "user", "content": "go"}]})
    last = state["messages"][-1]
    assert str(last.content).startswith(STOP_PREFIX)
    assert "tokens" in str(last.content)
    # Two calls ran (700 then 1400 tokens); the third was answered by the middleware.
    assert m.by_model["gpt-5.4-2026-03-05"].calls == 2
    assert m.tokens == 1400


def test_middleware_lets_a_run_within_budget_finish() -> None:
    m = meter()
    agent = _agent(m, [_call(1), AIMessage(content="done", usage_metadata=usage(10, 5))])  # pyright: ignore[reportArgumentType]
    state = agent.invoke({"messages": [{"role": "user", "content": "go"}]})
    assert state["messages"][-1].content == "done"
    assert m.tokens == 715


def test_ledger_sums_the_month_and_open_meter_refuses_at_the_cap(tmp_path: Path) -> None:
    budgets = BudgetSettings(monthly_model_cost=2.0, usage_dir="usage")
    m, ledger = open_meter(budgets, "design", tmp_path)
    assert m.budget == RunBudget("design", budgets.design_run_tokens, budgets.design_run_cost)
    m.run_id, m.trigger = "r1", "chat"
    m.add("gpt-5.4", usage(0, 100_000))  # 2.07
    ledger.record(m)
    month = datetime.now(UTC).strftime("%Y-%m")
    row = json.loads((tmp_path / "usage" / f"{month}.jsonl").read_text().splitlines()[0])
    assert row["run_id"] == "r1"
    assert row["kind"] == "design"
    assert row["models"]["gpt-5.4"]["output"] == 100_000
    assert UsageLedger(tmp_path / "usage").month_cost() == pytest.approx(2.07)
    with pytest.raises(BudgetExceededError, match=r"cap of 2\.00"):
        open_meter(budgets, "qa", tmp_path)
    # 0 turns the monthly cap off.
    open_meter(BudgetSettings(monthly_model_cost=0, usage_dir="usage"), "qa", tmp_path)


def test_ledger_skips_runs_that_made_no_model_call(tmp_path: Path) -> None:
    ledger = UsageLedger(tmp_path)
    ledger.record(meter())
    assert not list(tmp_path.iterdir())
