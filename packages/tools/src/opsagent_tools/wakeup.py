"""``schedule_wakeup`` (M10 slice 2): the agent asks to be woken later on its own thread.

The tool takes only a delay and a reason. The thread is the run's own (read from the run
config), so a run can schedule follow-ups for itself and for nothing else. Storing the
wakeup, sending the scheduled queue message and the limits on how many may be pending live
behind ``schedule`` (opsagent_agent.wakeups); the allowed delay is a policy rule
(``opsagent.authz``, ``wakeups.max_delay_minutes`` in policies/data/config.yaml).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool


@dataclass(frozen=True)
class WakeupRequest:
    thread_key: str
    delay_minutes: int
    reason: str
    run_id: str
    requester: str


Schedule = Callable[[WakeupRequest], str]
"""Stores and sends the wakeup; returns a sentence for the model, raises ValueError with a
reason it can act on (a limit reached)."""


def make_wakeup_tool(schedule: Schedule) -> BaseTool:
    def schedule_wakeup(delay_minutes: int, reason: str, config: RunnableConfig) -> str:
        """Ask to be woken up on this conversation after delay_minutes (1 minute to 7
        days), to check something that only shows later: a deployment that was just
        started, an alert that should clear, a person's reply. Say in reason what to check
        and what to do about each outcome; it is all you will have, because the next run
        starts from this conversation's history, not from this moment. The wakeup is a
        read-only run: it can look and report, not change anything. At most 3 wakeups may
        be pending per conversation and 20 in all."""
        configurable = cast(Mapping[str, Any], config.get("configurable") or {})
        meta = cast(Mapping[str, Any], config.get("metadata") or {})
        thread = str(configurable.get("thread_id") or "")
        if not thread:
            return "error: this run has no conversation to wake up"
        request = WakeupRequest(
            thread_key=thread,
            delay_minutes=int(delay_minutes),
            reason=" ".join(str(reason).split()),
            run_id=str(meta.get("run_id") or thread),
            requester=str(meta.get("requester") or "agent"),
        )
        try:
            return schedule(request)
        except ValueError as exc:
            return f"error: {exc}"

    return StructuredTool.from_function(schedule_wakeup, name="schedule_wakeup")
