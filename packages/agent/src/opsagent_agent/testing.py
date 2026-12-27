"""Test harness for the agent: run the real orchestrator offline, with a scripted model,
stub tools and the real ``opsagent.authz`` policy.

Used by ``packages/agent/tests`` and by the scenario files in ``agent-config/evals/harness``.
Nothing here calls Azure, Foundry, Neo4j or Postgres, so it runs the same on a laptop and in
CI. The one outside dependency is the ``opa`` binary, for the policy; without it the policy
tests skip, unless ``OPSAGENT_REQUIRE_OPA=1`` (set in CI) makes that a failure.

- ``ScriptedChatModel``: answers with a fixed list of messages, in order, across the
  orchestrator and every subagent, and records what it was asked.
- ``opa_eval``/``opa_decider``: evaluate the repo's Rego with ``opa eval``, no server needed.
- ``Scenario``/``run_scenario``: one agent run described in YAML, with what must happen.
"""

import json
import os
import shutil
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import Field

from opsagent_agent.authz import Decide, OpaAuthzMiddleware
from opsagent_agent.config import AgentConfig, load_agent_config
from opsagent_agent.errors import ERROR_PREFIX
from opsagent_agent.learning import Lesson, LessonMiddleware, LessonStore, lesson_id
from opsagent_agent.orchestrator import create_orchestrator
from opsagent_agent.state import PauseMiddleware
from opsagent_core import Settings
from opsagent_policy.models import AuthzInput, Decision

REQUIRE_OPA_ENV = "OPSAGENT_REQUIRE_OPA"
DENIED_PREFIX = "denied by policy"
REJECTED_PREFIX = "rejected by a human"


class ScriptExhaustedError(AssertionError):
    """The agent asked the model for more turns than the scenario scripts."""


class ScriptedChatModel(BaseChatModel):
    """A chat model that replays ``script`` in order and records every call.

    One instance serves the orchestrator and all subagents, so the script reads in the order
    the run happens: orchestrator turn, subagent turns, orchestrator turn again.
    """

    script: list[AIMessage]
    calls: list[list[BaseMessage]] = Field(default_factory=list[list[BaseMessage]])
    bound_tools: list[list[str]] = Field(default_factory=list[list[str]])

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        del kwargs
        self.bound_tools.append([_tool_name(t) for t in tools])
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        turn = len(self.calls)
        self.calls.append(list(messages))
        if turn >= len(self.script):
            last = messages[-1].content if messages else ""
            raise ScriptExhaustedError(
                f"model asked for turn {turn + 1}, the script has {len(self.script)}; "
                f"last message it saw: {str(last)[:300]!r}"
            )
        return ChatResult(generations=[ChatGeneration(message=self.script[turn])])


def _tool_name(tool: Any) -> str:
    if isinstance(tool, Mapping):
        spec = cast(Mapping[str, Any], tool)
        fn = cast(Mapping[str, Any], spec.get("function") or spec)
        return str(fn.get("name"))
    return str(getattr(tool, "name", tool))


# --- policy -----------------------------------------------------------------------------


class OpaNotInstalledError(RuntimeError):
    """``opa`` is not on PATH."""


def opa_binary() -> str | None:
    return shutil.which("opa")


def opa_required() -> bool:
    return os.environ.get(REQUIRE_OPA_ENV, "").lower() in {"1", "true", "yes"}


def opa_eval(repo_root: Path, query: str, input_doc: Mapping[str, Any] | None = None) -> Any:
    """Evaluate ``query`` against ``policies/rego`` and ``policies/data`` with ``opa eval``."""
    opa = opa_binary()
    if opa is None:
        raise OpaNotInstalledError("opa is not on PATH")
    cmd = [
        opa,
        "eval",
        "--format=json",
        "-d",
        str(repo_root / "policies" / "rego"),
        "-d",
        str(repo_root / "policies" / "data"),
    ]
    if input_doc is not None:
        cmd.append("--stdin-input")
    cmd.append(query)
    proc = subprocess.run(  # noqa: S603 - fixed binary and arguments, no shell
        cmd,
        input=json.dumps(input_doc) if input_doc is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"opa eval failed: {proc.stderr.strip()}")
    result = cast(
        list[dict[str, Any]], cast(dict[str, Any], json.loads(proc.stdout)).get("result") or []
    )
    if not result:
        return None
    return result[0]["expressions"][0]["value"]


def opa_decider(repo_root: Path) -> Decide:
    """A ``Decide`` for ``OpaAuthzMiddleware`` that uses the repo's real authz policy."""

    def decide(authz_input: AuthzInput) -> Decision:
        doc = authz_input.model_dump(mode="json", exclude_none=True)
        value = opa_eval(repo_root, "data.opsagent.authz.decision", doc)
        return Decision.model_validate(value or {})

    return decide


# --- scenarios ----------------------------------------------------------------------------


class ScenarioError(ValueError):
    """A scenario file is malformed."""


@dataclass(frozen=True)
class StubTool:
    name: str
    params: tuple[str, ...] = ()
    returns: str = "ok"
    raises: str | None = None
    """When set, the stub raises ``RuntimeError(raises)`` instead of returning."""
    sequence: tuple[str, ...] = ()
    """``returns`` given as a list: one value per call, the last one repeats."""


@dataclass(frozen=True)
class Expect:
    ran: tuple[str, ...] | None = None
    denied: tuple[str, ...] | None = None
    approvals: tuple[str, ...] | None = None
    rejected: tuple[str, ...] | None = None
    failed: tuple[str, ...] | None = None
    final_contains: tuple[str, ...] = ()
    prompt_contains: tuple[str, ...] = ()
    """Text the model must have seen in its system prompt (lessons, M10 slice 5)."""
    prompt_lacks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    request: str
    tools: tuple[StubTool, ...]
    script: tuple[AIMessage, ...]
    resume: tuple[dict[str, Any], ...]
    expect: Expect
    known_issue: str | None = None
    """Set when the scenario describes wanted behaviour the agent does not have yet. The
    test is then a strict xfail: it turns red once the fix lands, so the marker is removed."""
    path: Path | None = None
    pause_after: str | None = None
    """Set the pause flag (``opsagent pause``) once this stub tool has run; the run must stop
    at its next model or tool call (opsagent_agent.state.PauseMiddleware)."""
    lessons: tuple[Mapping[str, Any], ...] = ()
    """Lessons in the store when the run starts: ``{text, tags?, kind?, status?}``."""


def _str_tuple(value: object, what: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ScenarioError(f"{what} must be a list")
    return tuple(str(v) for v in cast(list[Any], value))


def _turn(raw: object, index: int) -> AIMessage:
    if not isinstance(raw, Mapping):
        raise ScenarioError(f"script[{index}] must be a mapping")
    turn = cast(Mapping[str, Any], raw)
    if "say" in turn:
        return AIMessage(content=str(turn["say"]))
    calls_raw: object = turn.get("calls") or ([turn] if "call" in turn else None)
    if not isinstance(calls_raw, list) or not calls_raw:
        raise ScenarioError(f"script[{index}] needs 'say', 'call' or 'calls'")
    tool_calls: list[Any] = []
    for j, c in enumerate(cast(list[Any], calls_raw)):
        call = cast(Mapping[str, Any], c)
        name = call.get("call") or call.get("name")
        if not name:
            raise ScenarioError(f"script[{index}] call {j} has no name")
        args = dict(cast(Mapping[str, Any], call.get("args") or {}))
        tool_calls.append({"name": str(name), "args": args, "id": f"call_{index}_{j}"})
    return AIMessage(content=str(turn.get("say_with_call", "")), tool_calls=tool_calls)


def load_scenario(path: Path) -> Scenario:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ScenarioError(f"{path}: expected a mapping")
    data = cast(Mapping[str, Any], raw)
    for key in ("name", "request", "script", "expect"):
        if key not in data:
            raise ScenarioError(f"{path}: '{key}' is required")
    tools_raw = cast(Mapping[str, Any], data.get("tools") or {})
    tools: list[StubTool] = []
    for name, spec_raw in tools_raw.items():
        spec = cast(Mapping[str, Any], spec_raw or {})
        params = cast(list[Any], spec.get("params") or [])
        raw: Any = spec.get("returns", "ok")
        sequence = tuple(str(r) for r in cast(list[Any], raw)) if isinstance(raw, list) else ()
        if isinstance(raw, list) and not sequence:
            raise ScenarioError(f"{path}: tools.{name}.returns is an empty list")
        single = sequence[-1] if sequence else str(cast(object, raw))
        tools.append(
            StubTool(
                name=str(name),
                params=tuple(str(p) for p in params),
                returns=single,
                raises=str(spec["raises"]) if spec.get("raises") else None,
                sequence=sequence,
            )
        )
    exp = cast(Mapping[str, Any], data["expect"] or {})
    unknown = set(exp) - {
        "ran",
        "denied",
        "approvals",
        "rejected",
        "failed",
        "final_contains",
        "prompt_contains",
        "prompt_lacks",
    }
    if unknown:
        raise ScenarioError(f"{path}: unknown expect keys {sorted(unknown)}")
    script_raw = data["script"]
    if not isinstance(script_raw, list):
        raise ScenarioError(f"{path}: 'script' must be a list")
    return Scenario(
        name=str(data["name"]),
        description=str(data.get("description", "")).strip(),
        request=str(data["request"]),
        tools=tuple(tools),
        script=tuple(_turn(t, i) for i, t in enumerate(cast(list[Any], script_raw))),
        resume=tuple(
            dict(cast(Mapping[str, Any], r)) for r in cast(list[Any], data.get("resume") or [])
        ),
        expect=Expect(
            ran=_str_tuple(exp.get("ran"), "expect.ran"),
            denied=_str_tuple(exp.get("denied"), "expect.denied"),
            approvals=_str_tuple(exp.get("approvals"), "expect.approvals"),
            rejected=_str_tuple(exp.get("rejected"), "expect.rejected"),
            failed=_str_tuple(exp.get("failed"), "expect.failed"),
            final_contains=_str_tuple(exp.get("final_contains"), "expect.final_contains") or (),
            prompt_contains=_str_tuple(exp.get("prompt_contains"), "expect.prompt_contains") or (),
            prompt_lacks=_str_tuple(exp.get("prompt_lacks"), "expect.prompt_lacks") or (),
        ),
        known_issue=str(data["known_issue"]).strip() if data.get("known_issue") else None,
        path=path,
        pause_after=str(data["pause_after"]) if data.get("pause_after") else None,
        lessons=tuple(
            cast(Mapping[str, Any], x) for x in cast(list[Any], data.get("lessons") or [])
        ),
    )


def load_scenarios(folder: Path) -> list[Scenario]:
    return [load_scenario(p) for p in sorted(folder.glob("*.yaml"))]


@dataclass
class ScenarioResult:
    ran: list[tuple[str, dict[str, Any]]] = field(default_factory=list[tuple[str, dict[str, Any]]])
    """Stub tools that actually executed, with their arguments, in order."""
    returned: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    """What each stub tool that returned gave back, in order."""
    denied: list[str] = field(default_factory=list[str])
    rejected: list[str] = field(default_factory=list[str])
    failed: list[str] = field(default_factory=list[str])
    """Tools that raised; the model got the error as a tool message."""
    approvals: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    authz_inputs: list[AuthzInput] = field(default_factory=list[AuthzInput])
    tool_messages: list[ToolMessage] = field(default_factory=list[ToolMessage])
    final: str = ""
    model: ScriptedChatModel | None = None

    @property
    def ran_names(self) -> list[str]:
        return [name for name, _ in self.ran]


def _stub(spec: StubTool, result: ScenarioResult) -> BaseTool:
    def run(**kwargs: Any) -> str:
        calls = sum(1 for name, _ in result.ran if name == spec.name)
        result.ran.append((spec.name, dict(kwargs)))
        if spec.raises is not None:
            raise RuntimeError(spec.raises)
        out = spec.sequence[min(calls, len(spec.sequence) - 1)] if spec.sequence else spec.returns
        result.returned.append((spec.name, out))
        return out

    schema = {
        "type": "object",
        "properties": {p: {"type": "string"} for p in spec.params},
        "required": list(spec.params),
    }
    return StructuredTool(
        name=spec.name,
        description=f"Stub of {spec.name} for scenario tests.",
        args_schema=schema,
        func=run,
    )


def _iter_tool_messages(messages: Sequence[BaseMessage]) -> Iterator[ToolMessage]:
    for m in messages:
        if isinstance(m, ToolMessage):
            yield m


class _MemoryDocs:
    """A DocStore in a dict, for scenarios (no files, no etags worth checking)."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    def read(self, doc_id: str) -> tuple[dict[str, Any], str] | None:
        found = self.docs.get(doc_id)
        return (dict(found), "1") if found is not None else None

    def write(self, doc: Mapping[str, Any], etag: str | None) -> str:
        del etag
        self.docs[str(doc["id"])] = dict(doc)
        return "1"

    def upsert(self, doc: Mapping[str, Any]) -> None:
        self.docs[str(doc["id"])] = dict(doc)

    def recent(self, limit: int, order_by: str) -> list[dict[str, Any]]:
        found = sorted(self.docs.values(), key=lambda d: str(d.get(order_by) or ""), reverse=True)
        return [dict(d) for d in found[:limit]]


def _lesson_store(scenario: Scenario) -> LessonStore:
    store = LessonStore(_MemoryDocs())
    for raw in scenario.lessons:
        text = str(raw["text"])
        store.add(
            Lesson(
                id=lesson_id(text),
                text=text,
                tags=[str(t) for t in cast(list[Any], raw.get("tags") or [])],
                kind=str(raw.get("kind") or ""),
                created_at="2026-01-01T00:00:00+00:00",
                status=str(raw.get("status") or "active"),
            )
        )
    return store


def _pause_flag(scenario: Scenario, result: "ScenarioResult") -> dict[str, Any] | None:
    if scenario.pause_after and scenario.pause_after in result.ran_names:
        return {"paused": True, "reason": "scenario", "by": "scenario", "at": "now"}
    return None


def run_scenario(
    scenario: Scenario,
    repo_root: Path,
    *,
    decide: Decide | None = None,
    config: AgentConfig | None = None,
) -> ScenarioResult:
    """Run the real orchestrator (repo prompts and subagents, OPA middleware on every level)
    with the scenario's script and stub tools. ``decide`` defaults to the real policy."""
    result = ScenarioResult()
    policy = decide or opa_decider(repo_root)

    def recording(authz_input: AuthzInput) -> Decision:
        result.authz_inputs.append(authz_input)
        return policy(authz_input)

    model = ScriptedChatModel(script=list(scenario.script))
    result.model = model
    tools = [_stub(t, result) for t in scenario.tools]
    agent_config = config or load_agent_config(repo_root / "agent-config")
    graph = create_orchestrator(
        agent_config,
        Settings(_env_file=None),  # pyright: ignore[reportCallIssue]
        model_for=lambda _role: model,
        tools=tools,
        tool_registry={t.name: t for t in tools},
        checkpointer=InMemorySaver(),
        middleware=[
            PauseMiddleware(lambda: _pause_flag(scenario, result)),
            LessonMiddleware(_lesson_store(scenario), "qa"),
            OpaAuthzMiddleware(recording, requester="scenario"),
        ],
    )
    run_config: RunnableConfig = {
        "configurable": {"thread_id": scenario.name},
        "metadata": {"run_id": scenario.name, "trigger": "chat"},
    }
    payload: Any = {"messages": [{"role": "user", "content": scenario.request}]}
    resumes = list(scenario.resume)
    state: dict[str, Any] = {}
    while True:
        state = cast(dict[str, Any], graph.invoke(payload, run_config))
        pending = graph.get_state(run_config).interrupts
        if not pending:
            break
        for p in pending:
            result.approvals.extend(_approval_requests(p.value))
        if not resumes:
            break  # the run stays paused; expectations decide whether that is right
        answer = resumes.pop(0)
        payload = Command(resume={p.id: resume_value(p.value, answer) for p in pending})
    if resumes:
        raise ScenarioError(f"{scenario.name}: {len(resumes)} resume value(s) were not used")

    messages = cast(list[BaseMessage], state.get("messages") or [])
    result.tool_messages = list(_iter_tool_messages(messages))
    # Subagent tool messages stay inside the subagent; the authz log sees every level.
    for msg in _all_refusals(model):
        text = str(msg.content)
        if text.startswith(DENIED_PREFIX):
            result.denied.append(str(msg.name))
        elif text.startswith(REJECTED_PREFIX):
            result.rejected.append(str(msg.name))
        elif text.startswith(ERROR_PREFIX):
            result.failed.append(str(msg.name))
    last = messages[-1] if messages else None
    result.final = str(last.content) if isinstance(last, AIMessage) else ""
    return result


def _approval_requests(value: Any) -> list[dict[str, Any]]:
    """One entry per tool waiting for a human, from either kind of interrupt: the OPA
    middleware's ``{"type": "approval", "tool": ...}`` or deepagents' static
    ``interrupt_on`` (``{"action_requests": [{"name": ...}]}``)."""
    if not isinstance(value, Mapping):
        return [{"tool": None, "raw": value}]
    data = cast(Mapping[str, Any], value)
    if "action_requests" in data:
        return [
            {"tool": a.get("name"), "args": a.get("args"), "source": "interrupt_on"}
            for a in cast(list[Mapping[str, Any]], data["action_requests"])
        ]
    return [{**data, "source": "opa"}]


def resume_value(value: Any, answer: Mapping[str, Any]) -> Any:
    """Turn a scenario answer (``{decision: approve|reject, reason}``) into the resume value
    the interrupt expects, the same way ``opsagent chat`` does."""
    ok = answer.get("decision") == "approve"
    reason = str(answer.get("reason") or "rejected in scenario")
    if isinstance(value, Mapping) and "action_requests" in value:
        n = len(cast(list[Any], cast(Mapping[str, Any], value)["action_requests"]))
        decision = {"type": "approve"} if ok else {"type": "reject", "message": reason}
        return {"decisions": [decision] * n}
    return {"decision": "approve"} if ok else {"decision": "reject", "reason": reason}


def _all_refusals(model: ScriptedChatModel) -> list[ToolMessage]:
    """Refusal messages the model saw, at any level (orchestrator or subagent), once each."""
    seen: dict[str, ToolMessage] = {}
    for call in model.calls:
        for m in _iter_tool_messages(call):
            if m.status == "error" and m.tool_call_id not in seen:
                seen[m.tool_call_id] = m
    return list(seen.values())


def check_expectations(scenario: Scenario, result: ScenarioResult) -> list[str]:
    """Differences between what the scenario expects and what happened (empty = pass)."""
    exp = scenario.expect
    problems: list[str] = []

    def compare(what: str, want: tuple[str, ...] | None, got: list[str]) -> None:
        if want is not None and list(want) != got:
            problems.append(f"{what}: expected {list(want)}, got {got}")

    compare("ran", exp.ran, result.ran_names)
    compare("denied", exp.denied, result.denied)
    compare("rejected", exp.rejected, result.rejected)
    compare("failed", exp.failed, result.failed)
    compare("approvals", exp.approvals, [str(a.get("tool")) for a in result.approvals])
    problems.extend(
        f"final answer does not contain {text!r}: {result.final[:200]!r}"
        for text in exp.final_contains
        if text not in result.final
    )
    model = result.model
    prompts = "\n".join(
        str(call[0].content) for call in (model.calls if model is not None else []) if call
    )
    problems.extend(
        f"the model's prompt does not contain {text!r}"
        for text in exp.prompt_contains
        if text not in prompts
    )
    problems.extend(
        f"the model's prompt contains {text!r}" for text in exp.prompt_lacks if text in prompts
    )
    if model is not None and len(model.calls) != len(scenario.script):
        problems.append(
            f"script has {len(scenario.script)} model turns but the run used {len(model.calls)}"
        )
    return problems
