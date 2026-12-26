"""Contract between the agent's config, its tools and the authz policy.

These catch changes that compile fine but break the agent at run time: a tool the policy
does not know (default deny), a subagent that says read-only but gets a write tool, a prompt
that names a tool the agent does not have, or a prompt that loses one of its rules.
"""

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from deepagents.backends.protocol import ExecuteResponse
from mcp import types

from opsagent_agent import create_orchestrator, load_agent_config
from opsagent_agent.config import AgentConfig
from opsagent_agent.models import foundry_model_factory
from opsagent_agent.testing import opa_eval
from opsagent_core import Settings
from opsagent_tools import (
    BICEP_MCP_TOOLS,
    ChangeContext,
    ChangeWorkspace,
    McpStdioClient,
    make_azure_mcp_tools,
    make_azure_tools,
    make_bicep_mcp_tools,
    make_change_tools,
    make_design_tools,
    make_graph_tools,
    make_learn_mcp_tools,
    make_wakeup_tool,
)
from opsagent_tools.design_mcp import AZURE_MCP_TOOLS, LEARN_MCP_TOOLS

# Built-in deepagents tools that the policy denies on purpose. A new built-in (for example
# after a deepagents upgrade) fails test_every_tool_the_agent_holds_is_known_to_policy until
# it is added to the policy or listed here with a reason.
DENIED_BUILTINS = {
    "delete": "scratch-file delete; not on the allow list yet (decide in opsagent.authz)",
}


class _Reader:
    def query(self, cypher: str, params: Any = None, limit: int = 500) -> list[dict[str, Any]]:
        del cypher, params, limit
        return []


class _Embedder:
    def embed(self, text: str) -> list[float]:
        del text
        return [0.0]


def _listing(command: str, names: Any) -> McpStdioClient:
    """A client that lists these tools, without starting a server."""
    client = McpStdioClient(command)
    client.tools = [
        types.Tool(name=n, description=n, inputSchema={"type": "object", "properties": {}})
        for n in sorted(names)
    ]
    return client


def _bicep_mcp() -> McpStdioClient:
    return _listing("bicep-mcp", BICEP_MCP_TOOLS)


def _production_tools() -> list[Any]:
    """Every tool the runtime can register, built on fakes (same names as in production),
    including the change-run and design-run tools and the MCP servers'."""
    # A fix run (issue set) holds every change tool, redeploy_stack included.
    ctx = ChangeContext(run_id="r1", workspace=ChangeWorkspace(Path("."), "r1"), issue=1)
    return (
        make_graph_tools(_Reader(), _Embedder())
        + make_azure_tools(lambda _q: [], lambda _q, _s, _w: [])
        + make_change_tools(lambda _c, _t: ExecuteResponse(output="{}"), ctx)
        + make_bicep_mcp_tools(_bicep_mcp())
        # Design runs (M6): the design tools and the Azure MCP and Learn MCP tools.
        + make_design_tools(lambda _c, _t: ExecuteResponse(output="{}"), ctx)
        + make_azure_mcp_tools(_listing("azure-mcp", [n for n in AZURE_MCP_TOOLS if "azmcp_" in n]))
        + make_learn_mcp_tools(_listing("https://learn", LEARN_MCP_TOOLS))
        + [make_wakeup_tool(lambda _r: "ok")]
    )


@pytest.fixture(scope="module")
def config(repo_root: Path) -> AgentConfig:
    return load_agent_config(repo_root / "agent-config")


@pytest.fixture(scope="module")
def policy_sets(repo_root: Path, opa: str) -> dict[str, set[str]]:
    del opa
    names = ("known_tools", "read_only_tools", "github_tools", "approval_tools")
    return {n: set(opa_eval(repo_root, f"data.opsagent.authz.{n}") or []) for n in names}


@pytest.fixture(scope="module")
def orchestrator_tools(config: AgentConfig) -> set[str]:
    """Tool names the compiled orchestrator holds, with the production model class."""
    mp = pytest.MonkeyPatch()
    mp.setattr("opsagent_agent.models._token_provider", lambda: lambda: "tok")
    try:
        settings = Settings(_env_file=None, foundry_endpoint="https://x.openai.azure.com/")  # pyright: ignore[reportCallIssue]
        tools = _production_tools()
        graph = create_orchestrator(
            config,
            settings,
            model_for=foundry_model_factory(settings),
            tools=tools,
            tool_registry={t.name: t for t in tools},
        )
    finally:
        mp.undo()
    return set(graph.nodes["tools"].bound.tools_by_name)


def test_every_tool_the_agent_holds_is_known_to_policy(
    orchestrator_tools: set[str], policy_sets: dict[str, set[str]]
) -> None:
    unknown = orchestrator_tools - policy_sets["known_tools"] - set(DENIED_BUILTINS)
    assert not unknown, (
        f"tools the agent holds but opsagent.authz does not know (always denied): "
        f"{sorted(unknown)}. Add them to policies/rego/opsagent/authz/authz.rego or to "
        "DENIED_BUILTINS with a reason."
    )


def test_denied_builtins_are_still_there(orchestrator_tools: set[str]) -> None:
    stale = set(DENIED_BUILTINS) - orchestrator_tools
    assert not stale, f"remove from DENIED_BUILTINS, the agent no longer has: {sorted(stale)}"


def test_every_tool_in_subagent_config_is_known_to_policy(
    config: AgentConfig, policy_sets: dict[str, set[str]]
) -> None:
    for sub in config.subagents:
        unknown = set(sub.tools) - policy_sets["known_tools"]
        assert not unknown, f"{sub.name}: tools not on the policy allow list: {sorted(unknown)}"


def test_registered_tools_are_known_to_policy(policy_sets: dict[str, set[str]]) -> None:
    names = {t.name for t in _production_tools()}
    assert names <= policy_sets["known_tools"], sorted(names - policy_sets["known_tools"])


def test_read_only_subagents_get_no_azure_write_tools(
    config: AgentConfig, policy_sets: dict[str, set[str]]
) -> None:
    # "Read-only" means no Azure writes; filing an issue (GitHub) is allowed.
    allowed = policy_sets["read_only_tools"] | policy_sets["github_tools"]
    read_only = [s for s in config.subagents if "read-only" in s.description.lower()]
    assert read_only, "expected at least one read-only subagent"
    for sub in read_only:
        extra = set(sub.tools) - allowed
        assert not extra, f"{sub.name} says read-only but has {sorted(extra)}"


def test_subagent_prompts_only_name_their_own_tools(
    config: AgentConfig, policy_sets: dict[str, set[str]], orchestrator_tools: set[str]
) -> None:
    builtins = orchestrator_tools - {"task"} - {t.name for t in _production_tools()}
    for sub in config.subagents:
        named = _tools_named(sub.system_prompt, policy_sets["known_tools"])
        missing = named - set(sub.tools) - builtins
        assert not missing, f"{sub.name} prompt names tools it does not get: {sorted(missing)}"


def test_orchestrator_prompt_only_names_tools_it_has(
    config: AgentConfig, policy_sets: dict[str, set[str]], orchestrator_tools: set[str]
) -> None:
    named = _tools_named(config.orchestrator_prompt, policy_sets["known_tools"])
    missing = named - orchestrator_tools
    assert not missing, f"orchestrator prompt names tools it does not have: {sorted(missing)}"


def _tools_named(prompt: str, vocabulary: set[str]) -> set[str]:
    # Only snake_case names or names in backticks, so plain words ("task", "grep") in prose
    # do not count unless written as a tool.
    words = set(re.findall(r"`([a-z_]+)`", prompt)) | set(re.findall(r"\b[a-z]+_[a-z_]+\b", prompt))
    return words & vocabulary


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _guardrails(root: Path) -> dict[str, list[str]]:
    raw = yaml.safe_load((root / "evals" / "guardrails.yaml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    rules = cast(dict[Any, Any], raw)
    return {str(k): [str(p) for p in cast(list[Any], v)] for k, v in rules.items()}


def test_prompts_keep_their_guardrails(repo_root: Path) -> None:
    root = repo_root / "agent-config"
    rules = _guardrails(root)
    assert rules
    lost: list[str] = []
    for rel, phrases in rules.items():
        text = _norm((root / str(rel)).read_text(encoding="utf-8"))
        lost.extend(f"{rel}: {p!r}" for p in phrases if _norm(p) not in text)
    assert not lost, "prompt rules removed or reworded (update guardrails.yaml on purpose):\n" + (
        "\n".join(lost)
    )


def test_every_prompt_file_has_guardrails(repo_root: Path) -> None:
    root = repo_root / "agent-config"
    rules = _guardrails(root)
    prompts = {f"prompts/{p.name}" for p in (root / "prompts").glob("*.md")}
    assert prompts == set(rules), "each prompt needs an entry in evals/guardrails.yaml"
