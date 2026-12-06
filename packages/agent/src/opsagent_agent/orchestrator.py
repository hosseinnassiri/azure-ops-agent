"""Builds the orchestrator deep agent (FR-1).

Config, models, human-in-the-loop settings and middleware (the OPA authorization middleware
from M2) come in as arguments; ``opsagent_agent.runtime`` wires the real ones. The same
middleware list runs on the orchestrator and on every subagent.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from deepagents import SubAgent, create_deep_agent  # pyright: ignore[reportUnknownVariableType]
from langchain_core.language_models.chat_models import BaseChatModel

from opsagent_agent.config import AgentConfig
from opsagent_core import ModelRole, Settings

log = logging.getLogger(__name__)

ModelFactory = Callable[[ModelRole], BaseChatModel | str]
"""Returns a chat model (or a ``provider:model`` string) for a role."""

# Tools that always pause for a human (architecture "Guardrails in the harness"). Pull
# requests and dev/test promotion run on their own once checks pass (decided 2026-12-05);
# the prod gate depends on the target environment, so the OPA authorization middleware (M2)
# raises that interrupt from ``requires_approval`` instead of this static list.
INTERRUPT_ON: dict[str, bool] = {
    "delete_resource": True,
    "delete_stack": True,
}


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
            middleware=list(middleware),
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
    return create_deep_agent(  # pyright: ignore[reportUnknownVariableType]
        model=model_for(ModelRole.ORCHESTRATOR),
        tools=list(tools),
        system_prompt=config.orchestrator_prompt,
        subagents=build_subagents(config, model_for, registry, middleware, skills),
        middleware=list(middleware),
        interrupt_on=dict(INTERRUPT_ON),
        checkpointer=checkpointer,
        store=store,
        backend=backend,
        skills=list(skills) if skills is not None else None,
        name="ops-agent",
    )
