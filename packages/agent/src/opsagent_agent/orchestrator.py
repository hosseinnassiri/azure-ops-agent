"""Builds the orchestrator deep agent (FR-1).

Config, models, human-in-the-loop settings and middleware (the OPA authorization middleware
from M2) come in as arguments; ``opsagent_agent.runtime`` wires the real ones. The same
middleware list runs on the orchestrator and on every subagent.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from deepagents import SubAgent, create_deep_agent  # pyright: ignore[reportUnknownVariableType]
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from opsagent_agent.config import AgentConfig
from opsagent_core import ModelRole, Settings

log = logging.getLogger(__name__)

ModelFactory = Callable[[ModelRole], BaseChatModel | str]
"""Returns a chat model (or a ``provider:model`` string) for a role."""

# Human approvals come only from the OPA authorization middleware (``requires_approval``):
# deletes always, prod promotion by target environment. There is no static ``interrupt_on``
# list, so a call is never asked about twice; ``approval_tools`` in opsagent.authz is the one
# place that says which tools pause.


def default_model_factory(settings: Settings) -> ModelFactory:
    def factory(role: ModelRole) -> str:
        return settings.models.for_role(role)

    return factory


def build_subagents(
    config: AgentConfig,
    model_for: ModelFactory,
    tool_registry: Mapping[str, Any],
    middleware: Sequence[Any] = (),
) -> list[SubAgent]:
    """Turn subagent definitions into deepagents ``SubAgent`` specs.

    Tools named in config that are not registered yet are skipped and logged, so the agent
    can grow tool by tool across milestones.
    """
    out: list[SubAgent] = []
    for sub in config.subagents:
        tools = [tool_registry[t] for t in sub.tools if t in tool_registry]
        missing = [t for t in sub.tools if t not in tool_registry]
        if missing:
            log.info("subagent %s: tools not registered yet: %s", sub.name, ", ".join(missing))
        out.append(
            SubAgent(
                name=sub.name,
                description=sub.description,
                system_prompt=sub.system_prompt,
                tools=tools,
                model=model_for(sub.model_role),
                middleware=list(middleware),
            )
        )
    return out


def create_orchestrator(
    config: AgentConfig,
    settings: Settings,
    *,
    model_for: ModelFactory | None = None,
    tools: Sequence[Any] = (),
    tool_registry: Mapping[str, Any] | None = None,
    checkpointer: Any = None,
    store: Any = None,
    middleware: Sequence[Any] = (),
) -> Any:
    """Create the orchestrator graph. Returns a compiled LangGraph graph."""
    model_for = model_for or default_model_factory(settings)
    registry = tool_registry or {}
    return create_deep_agent(  # pyright: ignore[reportUnknownVariableType]
        model=model_for(ModelRole.ORCHESTRATOR),
        tools=list(tools),
        system_prompt=config.orchestrator_prompt,
        subagents=build_subagents(config, model_for, registry, middleware),
        # deepagents 0.7 no longer adds the planning tool; the orchestrator prompt plans
        # with write_todos, so add it here (orchestrator only, subagents do focused work).
        middleware=[TodoListMiddleware(), *middleware],
        checkpointer=checkpointer,
        store=store,
        name="ops-agent",
    )
