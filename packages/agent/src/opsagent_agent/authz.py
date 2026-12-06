"""OPA authorization middleware (FR-21): every tool call is checked against
``opsagent.authz`` before it runs.

- deny: the tool does not run; the model gets the reasons as an error tool message.
- requires_approval: the run pauses with a LangGraph interrupt that carries the call and
  OPA's reasons. Resume with ``{"decision": "approve"}`` to run it, or
  ``{"decision": "reject", "reason": "..."}`` to return the reason to the model.
- OPA unreachable: deny (fail closed).

Every decision is logged as JSON (run, tool, target, outcome). OPA's own decision log
(console in the local stack) has the full input.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command, interrupt

from opsagent_core import Environment, Trigger
from opsagent_policy import OpaClient
from opsagent_policy.models import AuthzContext, AuthzInput, Decision, RunInfo, Target, ToolCall

log = logging.getLogger("opsagent.authz")

Decide = Callable[[AuthzInput], Decision]

_ENV_ARGS = ("environment", "env", "target_environment")
_SCOPE_ARGS = ("resource_id", "scope", "resource_group")


def _target(args: Mapping[str, Any]) -> Target:
    env: Environment | None = None
    for key in _ENV_ARGS:
        value = args.get(key)
        if isinstance(value, str) and value.lower() in {e.value for e in Environment}:
            env = Environment(value.lower())
            break
    scope = next((str(args[k]) for k in _SCOPE_ARGS if args.get(k)), None)
    return Target(scope=scope, environment=env)


def _run_info(request: ToolCallRequest, default_requester: str) -> RunInfo:
    runtime = cast(Any, request.runtime)
    config = cast(Mapping[str, Any], getattr(runtime, "config", None) or {})
    meta = cast(Mapping[str, Any], config.get("metadata") or {})
    configurable = cast(Mapping[str, Any], config.get("configurable") or {})
    trigger = str(meta.get("trigger", Trigger.CHAT.value))
    return RunInfo(
        id=str(meta.get("run_id") or configurable.get("thread_id") or "unknown"),
        trigger=Trigger(trigger) if trigger in {t.value for t in Trigger} else Trigger.CHAT,
        requester=str(meta.get("requester") or default_requester),
    )


class OpaAuthzMiddleware(AgentMiddleware):  # pyright: ignore[reportMissingTypeArgument]
    """Checks each tool call with OPA. Use one instance for the orchestrator and all
    subagents so the same rules apply at every level."""

    def __init__(self, decide: Decide, *, requester: str = "local") -> None:
        super().__init__()
        self._decide = decide
        self._requester = requester

    @classmethod
    def from_url(cls, opa_url: str, *, requester: str = "local") -> "OpaAuthzMiddleware":
        return cls(OpaClient(opa_url).decide, requester=requester)

    def check(self, request: ToolCallRequest, *, approved: bool = False) -> AuthzInput:
        call = request.tool_call
        args = cast(Mapping[str, Any], call.get("args") or {})
        return AuthzInput(
            run=_run_info(request, self._requester),
            tool=ToolCall(name=call["name"], args=dict(args)),
            target=_target(args),
            context=AuthzContext(approved=approved),
        )

    def gate(self, request: ToolCallRequest) -> ToolMessage | None:
        """None when the call may run, else the error message to return to the model.
        Pauses the run (LangGraph interrupt) when OPA requires a human approval."""
        authz_input = self.check(request)
        decision = self._decide(authz_input)
        self._log(authz_input, decision)
        if not decision.allow:
            return self._refuse(request, "denied by policy: " + "; ".join(decision.reasons))
        if not decision.requires_approval:
            return None
        answer = interrupt(
            {
                "type": "approval",
                "tool": authz_input.tool.name,
                "args": authz_input.tool.args,
                # Plain str, not the Environment enum: the interrupt is checkpointed and
                # LangGraph will refuse to load unregistered types on resume.
                "environment": env.value if (env := authz_input.target.environment) else None,
                "reasons": decision.reasons,
            }
        )
        reply = cast(Mapping[str, Any], answer if isinstance(answer, Mapping) else {})
        if reply.get("decision") != "approve":
            reason = str(reply.get("reason") or "no reason given")
            log.info("approval rejected", extra={"run_id": authz_input.run.id})
            return self._refuse(request, f"rejected by a human: {reason}")
        approved = self.check(request, approved=True)
        final = self._decide(approved)
        self._log(approved, final)
        if not final.allow or final.requires_approval:
            return self._refuse(request, "denied by policy after approval")
        return None

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        refusal = self.gate(request)
        return refusal if refusal is not None else handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        # OPA answers in milliseconds on localhost, so the sync check is fine here.
        refusal = self.gate(request)
        return refusal if refusal is not None else await handler(request)

    @staticmethod
    def _refuse(request: ToolCallRequest, text: str) -> ToolMessage:
        return ToolMessage(
            content=text,
            tool_call_id=str(request.tool_call.get("id") or ""),
            name=request.tool_call["name"],
            status="error",
        )

    @staticmethod
    def _log(authz_input: AuthzInput, decision: Decision) -> None:
        log.info(
            "authz %s %s",
            authz_input.tool.name,
            "allow" if decision.allow else "deny",
            extra={
                "run_id": authz_input.run.id,
                "tool": authz_input.tool.name,
                "environment": authz_input.target.environment,
                "allow": decision.allow,
                "requires_approval": decision.requires_approval,
                "reasons": decision.reasons,
            },
        )
