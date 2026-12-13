"""Token and cost budgets for agent runs (NFR: cost, LLM).

Foundry tokens are the largest variable cost of the POC (50 a month subscription credit),
so every run is metered and capped:

- ``TokenMeter`` adds up the usage the model reports on each call (orchestrator and
  subagents share one meter) and prices it with ``BudgetSettings.model_prices``.
- ``TokenBudgetMiddleware`` runs on the orchestrator and on every subagent. Once the run
  is over its token or cost budget, or the month is over its cap, it answers the next model
  call itself with a stop message (no tool calls), so the agent ends instead of calling the
  model again. The call that crosses the line still completes: a budget is a ceiling
  within one model call, not an exact limit.
- ``UsageLedger`` keeps one line per run in ``.opsagent/usage/<yyyy-mm>.jsonl``; a run does
  not start once the month's runs reached ``monthly_model_cost``.

Costs are estimates from list prices in the billing currency. The Azure budget on
rg-opsagent (infra/governance) is the billed figure; this is the one that acts in time.
"""

import json
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, BaseMessage

from opsagent_core.settings import BudgetSettings

STOP_PREFIX = "budget stop"

Prices = Mapping[str, tuple[float, float, float]]


class BudgetExceededError(RuntimeError):
    """The month's model spend reached its cap; no new run starts."""


@dataclass(frozen=True)
class RunBudget:
    kind: str
    tokens: int
    cost: float


def run_budget(budgets: BudgetSettings, kind: str) -> RunBudget:
    """Budget for a run kind: ``qa`` (read-only), ``change`` (change and fix runs) or
    ``design``."""
    tokens = cast(int, getattr(budgets, f"{kind}_run_tokens"))
    cost = cast(float, getattr(budgets, f"{kind}_run_cost"))
    return RunBudget(kind=kind, tokens=tokens, cost=cost)


def price_for(model: str, prices: Prices) -> tuple[float, float, float]:
    """Prices of the longest deployment name ``model`` starts with (``gpt-5.4-2026-03-05``
    is gpt-5.4, ``gpt-5.4-mini-...`` is gpt-5.4-mini); unknown models get the highest price
    of each kind, so an unpriced model is never free."""
    matches = [k for k in prices if model == k or model.startswith(k + "-")]
    if matches:
        return prices[max(matches, key=len)]
    if not prices:
        return (0.0, 0.0, 0.0)
    vals = list(prices.values())
    return (max(v[0] for v in vals), max(v[1] for v in vals), max(v[2] for v in vals))


@dataclass
class ModelUsage:
    input: int = 0
    """Input tokens not served from the prompt cache."""
    cached: int = 0
    output: int = 0
    calls: int = 0

    @property
    def tokens(self) -> int:
        return self.input + self.cached + self.output

    def cost(self, price: tuple[float, float, float]) -> float:
        return (self.input * price[0] + self.cached * price[1] + self.output * price[2]) / 1e6


@dataclass
class TokenMeter:
    """Usage of one run (or one chat session), shared by every agent in it."""

    budget: RunBudget
    prices: Prices
    month_spent: float = 0.0
    """Estimated spend of the month's earlier runs (from the ledger)."""
    monthly_cap: float = 0.0
    """0 = no monthly cap."""
    by_model: dict[str, ModelUsage] = field(default_factory=dict[str, ModelUsage])
    run_id: str | None = None
    trigger: str | None = None
    _turn_tokens: int = 0
    _turn_cost: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def tokens(self) -> int:
        return sum(u.tokens for u in self.by_model.values())

    @property
    def cost(self) -> float:
        return sum(u.cost(price_for(m, self.prices)) for m, u in self.by_model.items())

    def add(self, model: str, usage: Mapping[str, Any]) -> None:
        details = cast(Mapping[str, Any], usage.get("input_token_details") or {})
        total_in = int(usage.get("input_tokens") or 0)
        cached = min(int(details.get("cache_read") or 0), total_in)
        with self._lock:
            u = self.by_model.setdefault(model, ModelUsage())
            u.input += total_in - cached
            u.cached += cached
            u.output += int(usage.get("output_tokens") or 0)
            u.calls += 1

    def start_turn(self) -> None:
        """Read-only chats: each question gets the qa budget again (the month cap still
        counts everything)."""
        with self._lock:
            self._turn_tokens = self.tokens
            self._turn_cost = self.cost

    def exhausted(self) -> str | None:
        """Why the run must stop, or None while it is within budget."""
        tokens, cost = self.tokens, self.cost
        b = self.budget
        if tokens - self._turn_tokens >= b.tokens:
            return (
                f"the {b.kind} run used {tokens - self._turn_tokens:,} tokens (budget {b.tokens:,})"
            )
        if cost - self._turn_cost >= b.cost:
            return f"the {b.kind} run cost about {cost - self._turn_cost:.2f} (budget {b.cost:.2f})"
        if self.monthly_cap and self.month_spent + cost >= self.monthly_cap:
            return (
                f"model spend this month is about {self.month_spent + cost:.2f} "
                f"(monthly cap {self.monthly_cap:.2f})"
            )
        return None

    def summary(self) -> str:
        cost = self.cost
        return f"{self.tokens:,} tokens, about {cost:.2f} (month {self.month_spent + cost:.2f})"


def stop_message(reason: str) -> str:
    return (
        f"{STOP_PREFIX}: {reason}. The run stopped before its next model call. Nothing "
        "else was changed after this point; rerun with a narrower request, or raise "
        "OPSAGENT_BUDGET_* if this run needs more."
    )


def _messages(result: Any) -> list[BaseMessage]:
    if isinstance(result, AIMessage):
        return [result]
    inner = getattr(result, "model_response", result)  # ExtendedModelResponse
    return list(cast(list[BaseMessage], getattr(inner, "result", None) or []))


def _deployment(model: Any, msg: BaseMessage) -> str:
    name = getattr(model, "deployment_name", None)
    if isinstance(name, str) and name:
        return name
    meta = cast(Mapping[str, Any], getattr(msg, "response_metadata", None) or {})
    return str(meta.get("model_name") or "unknown")


class TokenBudgetMiddleware(AgentMiddleware):  # pyright: ignore[reportMissingTypeArgument]
    """Meters every model call and stops the run when its budget is spent."""

    def __init__(self, meter: TokenMeter) -> None:
        super().__init__()
        self.meter = meter

    def _stop(self) -> ModelResponse[Any] | None:
        reason = self.meter.exhausted()
        if reason is None:
            return None
        return ModelResponse(result=[AIMessage(content=stop_message(reason))])

    def _count(self, request: ModelRequest[Any], result: Any) -> None:
        for msg in _messages(result):
            usage = cast(Mapping[str, Any] | None, getattr(msg, "usage_metadata", None))
            if usage:
                self.meter.add(_deployment(request.model, msg), usage)

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Any],
    ) -> Any:
        stop = self._stop()
        if stop is not None:
            return stop
        result = handler(request)
        self._count(request, result)
        return result

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[Any]],
    ) -> Any:
        stop = self._stop()
        if stop is not None:
            return stop
        result = await handler(request)
        self._count(request, result)
        return result


class UsageLedger:
    """One JSON line per run in ``<dir>/<yyyy-mm>.jsonl`` (UTC months)."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory

    def _path(self, when: datetime) -> Path:
        return self.dir / f"{when:%Y-%m}.jsonl"

    def month_cost(self, now: datetime | None = None) -> float:
        path = self._path(now or datetime.now(UTC))
        if not path.exists():
            return 0.0
        total = 0.0
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                total += float(json.loads(line).get("cost") or 0)
            except (ValueError, AttributeError):
                continue
        return total

    def record(self, meter: TokenMeter, now: datetime | None = None) -> None:
        if not meter.by_model:
            return
        when = now or datetime.now(UTC)
        row = {
            "time": when.isoformat(timespec="seconds"),
            "run_id": meter.run_id,
            "trigger": meter.trigger,
            "kind": meter.budget.kind,
            "tokens": meter.tokens,
            "cost": round(meter.cost, 4),
            "models": {
                m: {"input": u.input, "cached": u.cached, "output": u.output, "calls": u.calls}
                for m, u in meter.by_model.items()
            },
        }
        self.dir.mkdir(parents=True, exist_ok=True)
        with self._path(when).open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")


def open_meter(budgets: BudgetSettings, kind: str, root: Path) -> tuple[TokenMeter, UsageLedger]:
    """Meter for a new run; raises ``BudgetExceededError`` when the month's cap is reached."""
    ledger = UsageLedger(root / budgets.usage_dir)
    spent = ledger.month_cost()
    cap = budgets.monthly_model_cost
    if cap and spent >= cap:
        raise BudgetExceededError(
            f"model spend this month is about {spent:.2f}, at its cap of {cap:.2f} "
            f"({ledger.dir}). Raise OPSAGENT_BUDGET_MONTHLY_MODEL_COST to run anyway."
        )
    meter = TokenMeter(
        budget=run_budget(budgets, kind),
        prices=dict(budgets.model_prices),
        month_spent=spent,
        monthly_cap=cap,
    )
    return meter, ledger
