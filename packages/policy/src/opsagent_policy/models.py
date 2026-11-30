"""The ``opsagent.authz`` input and decision shapes, as written in the POC spec."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from opsagent_core import Environment, Trigger


class RunInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    trigger: Trigger
    requester: str


class ToolCall(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    args: dict[str, Any] = Field(default_factory=dict[str, Any])


class Target(BaseModel):
    model_config = ConfigDict(frozen=True)

    scope: str | None = None
    environment: Environment | None = None


class AuthzContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    approved: bool = False
    tokens_used: int = 0
    token_budget: int | None = None


class AuthzInput(BaseModel):
    """Input document for ``data.opsagent.authz.decision``."""

    model_config = ConfigDict(frozen=True)

    run: RunInfo
    tool: ToolCall
    target: Target = Field(default_factory=Target)
    context: AuthzContext = Field(default_factory=AuthzContext)


class Decision(BaseModel):
    """OPA's answer. ``allow`` is false unless OPA said otherwise (fail closed)."""

    model_config = ConfigDict(frozen=True)

    allow: bool = False
    reasons: list[str] = Field(default_factory=list[str])
    requires_approval: bool = False
