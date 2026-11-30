"""Runtime settings, loaded from environment variables prefixed ``OPSAGENT_``.

Values that are still open decisions in the POC plan (region, pilot workload, budgets)
are explicit settings with ``None`` defaults so nothing silently assumes an answer.
"""

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelRole(StrEnum):
    """Model tiers by role. The concrete model per role is configuration, not code."""

    ORCHESTRATOR = "orchestrator"
    STRONG = "strong"
    SUBAGENT_DEFAULT = "subagent_default"
    CHEAP = "cheap"


class ModelSettings(BaseSettings):
    """Model identifiers per role, in ``provider:model`` form for ``init_chat_model``.

    Defaults are placeholders: pick the Microsoft Foundry deployments once quota is granted.
    """

    model_config = SettingsConfigDict(env_prefix="OPSAGENT_MODEL_", extra="ignore")

    orchestrator: str = "azure_ai:<strong-model>"
    strong: str = "azure_ai:<strong-model>"
    subagent_default: str = "azure_ai:<efficient-model>"
    cheap: str = "azure_ai:<cheap-model>"

    def for_role(self, role: ModelRole) -> str:
        return str(getattr(self, role.value))


class BudgetSettings(BaseSettings):
    """Token budgets per run kind (NFR: cost, LLM)."""

    model_config = SettingsConfigDict(env_prefix="OPSAGENT_BUDGET_", extra="ignore")

    change_run_tokens: int = Field(default=2_000_000, gt=0)
    qa_run_tokens: int = Field(default=300_000, gt=0)


class Settings(BaseSettings):
    """Top-level settings for every Ops Agent process."""

    model_config = SettingsConfigDict(
        env_prefix="OPSAGENT_", env_nested_delimiter="__", extra="ignore"
    )

    # Open decisions: leave unset until decided (see docs/open-decisions.md).
    region: str | None = None
    pilot_workload: str | None = None

    agent_config_dir: str = "agent-config"
    scratch_dir: str = ".scratch"
    large_output_tokens: int = Field(default=20_000, gt=0)

    opa_url: HttpUrl = HttpUrl("http://localhost:8181")
    neo4j_uri: str = "bolt://localhost:7687"
    langfuse_host: HttpUrl | None = None
    tracing_backend: str = Field(default="none", pattern="^(none|langfuse|langsmith)$")

    hitl_on_dev: bool = True

    models: ModelSettings = Field(default_factory=ModelSettings)
    budgets: BudgetSettings = Field(default_factory=BudgetSettings)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests should build ``Settings`` directly instead."""
    return Settings()
