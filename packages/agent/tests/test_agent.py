from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from opsagent_agent import INTERRUPT_ON, build_subagents, create_orchestrator, load_agent_config
from opsagent_agent.config import AgentConfigError
from opsagent_core import ModelRole, Settings

REPO = Path(__file__).resolve().parents[3]
AGENT_CONFIG = REPO / "agent-config"
POC_SUBAGENTS = {
    "estate_analyst",
    "bicep_author",
    "verifier",
    "drift_compliance",
    "incident_triage",
}


def test_repo_agent_config_has_the_five_poc_subagents() -> None:
    cfg = load_agent_config(AGENT_CONFIG)
    assert {s.name for s in cfg.subagents} == POC_SUBAGENTS
    assert "Ops Agent" in cfg.orchestrator_prompt
    for s in cfg.subagents:
        assert s.system_prompt.strip(), s.name
        assert s.description, s.name


def test_missing_folder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(AgentConfigError, match="not found"):
        load_agent_config(tmp_path / "nope")


def _write_minimal(root: Path, sub_yaml: str) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / "subagents").mkdir()
    (root / "prompts" / "orchestrator.md").write_text("You are Ops Agent.")
    (root / "prompts" / "a.md").write_text("A prompt")
    (root / "subagents" / "a.yaml").write_text(sub_yaml)


def test_unknown_model_role_is_rejected(tmp_path: Path) -> None:
    _write_minimal(tmp_path, "name: a\ndescription: d\nmodel_role: giant\nprompt: prompts/a.md\n")
    with pytest.raises(AgentConfigError, match="model_role"):
        load_agent_config(tmp_path)


def test_required_keys(tmp_path: Path) -> None:
    _write_minimal(tmp_path, "name: a\nmodel_role: cheap\nprompt: prompts/a.md\n")
    with pytest.raises(AgentConfigError, match="description"):
        load_agent_config(tmp_path)


def test_build_subagents_skips_unregistered_tools(tmp_path: Path) -> None:
    _write_minimal(
        tmp_path,
        "name: a\ndescription: d\nmodel_role: cheap\nprompt: prompts/a.md\n"
        "tools: [graph_query, later_tool]\n",
    )
    cfg = load_agent_config(tmp_path)

    def graph_query(cypher: str) -> str:
        """Run a read-only query."""
        return cypher

    subs = build_subagents(cfg, lambda r: f"m:{r.value}", {"graph_query": graph_query})
    assert subs[0].get("tools") == [graph_query]
    assert subs[0].get("model") == "m:cheap"


def _fake(_role: ModelRole) -> GenericFakeChatModel:
    return GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))


def test_create_orchestrator_compiles_with_repo_config() -> None:
    cfg = load_agent_config(AGENT_CONFIG)
    graph = create_orchestrator(cfg, Settings(), model_for=_fake)
    assert graph is not None
    assert INTERRUPT_ON == {"delete_resource": True, "delete_stack": True}
