"""Builds the orchestrator deep agent (FR-1).

Config, models, human-in-the-loop settings and middleware (the OPA authorization middleware
from M2) come in as arguments; ``opsagent_agent.runtime`` wires the real ones. The same
middleware list runs on the orchestrator and on every subagent, followed by
``ToolErrorMiddleware`` so a failing tool reports its error to the model instead of ending
the run.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from deepagents import SubAgent, create_deep_agent  # pyright: ignore[reportUnknownVariableType]
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from opsagent_agent.config import AgentConfig
from opsagent_agent.errors import ToolErrorMiddleware
from opsagent_core import ModelRole, Settings

log = logging.getLogger(__name__)

ModelFactory = Callable[[ModelRole], BaseChatModel | str]
"""Returns a chat model (or a ``provider:model`` string) for a role."""

# Human approvals come only from the OPA authorization middleware (``requires_approval``):
# deletes always, prd promotion by target environment. There is no static ``interrupt_on``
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
    skills: Sequence[str] | None = None,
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
        spec = SubAgent(
            name=sub.name,
            description=sub.description,
            system_prompt=sub.system_prompt,
            tools=tools,
            model=model_for(sub.model_role),
            middleware=[*middleware, ToolErrorMiddleware()],
        )
        if skills is not None:
            spec["skills"] = list(skills)
        out.append(spec)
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
    backend: Any = None,
    skills: Sequence[str] | None = None,
) -> Any:
    """Create the orchestrator graph. Returns a compiled LangGraph graph.

    ``backend`` is the deepagents filesystem backend: None keeps files in the run state
    (read-only runs); a change run passes its Docker sandbox, so file tools and ``execute``
    act on the run's worktree (FR-2). ``skills`` are skill folders in that backend (FR-5).
    """
    model_for = model_for or default_model_factory(settings)
    registry = tool_registry or {}
    chain: list[Any] = [TodoListMiddleware(), *middleware, ToolErrorMiddleware()]
    return create_deep_agent(  # pyright: ignore[reportUnknownVariableType]
        model=model_for(ModelRole.ORCHESTRATOR),
        tools=list(tools),
        system_prompt=config.orchestrator_prompt,
        subagents=build_subagents(config, model_for, registry, middleware, skills),
        # deepagents 0.7 no longer adds the planning tool; the orchestrator prompt plans
        # with write_todos, so add it here (orchestrator only, subagents do focused work).
        middleware=chain,
        checkpointer=checkpointer,
        store=store,
        backend=backend,
        skills=list(skills) if skills is not None else None,
        name="ops-agent",
    )
