"""Loads prompts and subagent definitions from the ``agent-config`` folder.

Prompts and subagents are data so they can change by reviewed PR without code changes,
and so the weekly self-improvement job can propose edits to them.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml

from opsagent_core import ModelRole


class AgentConfigError(ValueError):
    """The agent-config folder is missing a file or has an invalid definition."""


@dataclass(frozen=True)
class SubagentDef:
    name: str
    description: str
    model_role: ModelRole
    system_prompt: str
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentConfig:
    orchestrator_prompt: str
    subagents: tuple[SubagentDef, ...] = field(default=())
    skills_dir: Path | None = None

    def subagent(self, name: str) -> SubagentDef:
        for s in self.subagents:
            if s.name == name:
                return s
        raise KeyError(name)


def _read(path: Path) -> str:
    if not path.is_file():
        raise AgentConfigError(f"missing file: {path}")
    return path.read_text(encoding="utf-8")


def _load_subagent(root: Path, path: Path) -> SubagentDef:
    raw = yaml.safe_load(_read(path))
    if not isinstance(raw, dict):
        raise AgentConfigError(f"{path}: expected a mapping")
    data = cast(dict[str, Any], raw)
    for key in ("name", "description", "model_role", "prompt"):
        if not data.get(key):
            raise AgentConfigError(f"{path}: '{key}' is required")
    try:
        role = ModelRole(str(data["model_role"]))
    except ValueError as exc:
        raise AgentConfigError(f"{path}: unknown model_role {data['model_role']!r}") from exc
    tools_raw: object = data.get("tools") or []
    if not isinstance(tools_raw, list):
        raise AgentConfigError(f"{path}: 'tools' must be a list")
    return SubagentDef(
        name=str(data["name"]),
        description=str(data["description"]).strip(),
        model_role=role,
        system_prompt=_read(root / str(data["prompt"])),
        tools=tuple(str(t) for t in cast(list[Any], tools_raw)),
    )


def load_agent_config(root: Path) -> AgentConfig:
    """Read ``prompts/orchestrator.md`` and every ``subagents/*.yaml`` under ``root``."""
    if not root.is_dir():
        raise AgentConfigError(f"agent-config folder not found: {root}")
    subagents = tuple(_load_subagent(root, p) for p in sorted((root / "subagents").glob("*.yaml")))
    names = [s.name for s in subagents]
    if len(names) != len(set(names)):
        raise AgentConfigError(f"duplicate subagent names: {names}")
    skills = root / "skills"
    return AgentConfig(
        orchestrator_prompt=_read(root / "prompts" / "orchestrator.md"),
        subagents=subagents,
        skills_dir=skills if skills.is_dir() else None,
    )
