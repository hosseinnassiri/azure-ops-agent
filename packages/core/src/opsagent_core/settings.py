"""Runtime settings, loaded from environment variables prefixed ``OPSAGENT_``.

Values that are still open decisions in the POC plan are explicit settings with ``None``
defaults so nothing silently assumes an answer.

Locally, values come from the environment and from ``local/.env`` (written by
``scripts/local-env.sh``), so the agent and the Docker Compose stack share one file.
"""

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Read by every settings class. Later files win; real environment variables win over both.
ENV_FILES = ("local/.env", ".env")


class ModelRole(StrEnum):
    """Model tiers by role. The concrete model per role is configuration, not code."""

    ORCHESTRATOR = "orchestrator"
    STRONG = "strong"
    SUBAGENT_DEFAULT = "subagent_default"
    CHEAP = "cheap"


class ModelSettings(BaseSettings):
    """Model identifiers per role, in ``provider:deployment`` form.

    Defaults match the Foundry deployments in ``infra/agent-lz/main.bicepparam`` (Global
    Standard, Canada Central). Which model serves which role is still an open decision.
    """

    model_config = SettingsConfigDict(
        env_prefix="OPSAGENT_MODEL_", env_file=ENV_FILES, extra="ignore"
    )

    orchestrator: str = "azure_openai:gpt-5.4"
    strong: str = "azure_openai:gpt-5.4"
    subagent_default: str = "azure_openai:gpt-5.4-mini"
    cheap: str = "azure_openai:gpt-5.4-mini"
    embedding: str = "azure_openai:text-embedding-3-small"

    def for_role(self, role: ModelRole) -> str:
        return str(getattr(self, role.value))


class BudgetSettings(BaseSettings):
    """Token budgets per run kind (NFR: cost, LLM)."""

    model_config = SettingsConfigDict(
        env_prefix="OPSAGENT_BUDGET_", env_file=ENV_FILES, extra="ignore"
    )

    # Lower than the target design: Foundry tokens are the largest variable cost on the
    # 50 a month credit. Enforced by opsagent_agent.budget.TokenBudgetMiddleware: a run
    # stops at whichever comes first, its tokens or its estimated cost (billing currency).
    change_run_tokens: int = Field(default=1_000_000, gt=0)
    qa_run_tokens: int = Field(default=200_000, gt=0)
    design_run_tokens: int = Field(default=2_000_000, gt=0)
    change_run_cost: float = Field(default=4.0, gt=0)
    qa_run_cost: float = Field(default=0.75, gt=0)
    design_run_cost: float = Field(default=6.0, gt=0)
    # All agent runs of a calendar month (UTC) together, from the usage ledger
    # (.opsagent/usage/<yyyy-mm>.jsonl). A run does not start once the month reached it,
    # and stops when it reaches it. 0 turns the monthly cap off.
    monthly_model_cost: float = Field(default=15.0, ge=0)
    usage_dir: str = ".opsagent/usage"
    # Estimated price per 1M tokens in the billing currency (CAD), by Foundry deployment:
    # [input, cached input, output]. Global Standard list prices in USD x 1.38, checked
    # 2026-12-13 (gpt-5.4 2.50/0.25/15.00, gpt-5.4-mini 0.75/0.075/4.50, embeddings 0.02).
    # A deployment not listed is priced like the most expensive one.
    model_prices: dict[str, tuple[float, float, float]] = Field(
        default_factory=lambda: {
            "gpt-5.4": (3.45, 0.35, 20.70),
            "gpt-5.4-mini": (1.04, 0.10, 6.21),
            "text-embedding-3-small": (0.03, 0.03, 0.0),
        }
    )


class Settings(BaseSettings):
    """Top-level settings for every Ops Agent process."""

    model_config = SettingsConfigDict(
        env_prefix="OPSAGENT_", env_nested_delimiter="__", env_file=ENV_FILES, extra="ignore"
    )

    # Open decisions: leave unset until decided (see docs/open-decisions.md).
    region: str | None = None
    pilot_workload: str | None = None

    # Azure: one subscription; resource groups stand in for landing zones.
    subscription_id: str | None = Field(default=None, validation_alias="AZURE_SUBSCRIPTION_ID")
    sandbox_resource_group: str = "rg-sandbox"
    sandbox_ttl_minutes: int = Field(default=60, gt=0)
    # Change runs (M3): code sandbox image (local/sandbox) and whether agent PRs auto-merge.
    sandbox_image: str = "opsagent-sandbox:local"
    # Where change runs execute: "docker" (one container per run, on a PC) or "local" (the
    # agent's own container, M8: the agent image in a Container Apps job).
    sandbox_backend: str = Field(default="docker", pattern="^(docker|local)$")
    change_auto_merge: bool = True
    # Branch a change run starts from (origin/<branch>); PRs always target main.
    change_base: str = "main"
    # Bicep MCP server in the sandbox (best practices, AVM catalog, schemas, snapshot).
    # Off only to run with an image built before it was added.
    bicep_mcp: bool = True
    # Design runs (M6): Azure MCP Server in the sandbox (WAF guides, Cloud Architect, retail
    # prices) and the remote Microsoft Learn MCP server (Architecture Center). Empty URL = off.
    azure_mcp: bool = True
    learn_mcp_url: str = "https://learn.microsoft.com/api/mcp"
    foundry_endpoint: HttpUrl | None = None
    foundry_api_version: str = "2025-04-01-preview"
    model_max_retries: int = 8
    """Retries per model call on 429 and 5xx (the client backs off and honors retry-after).
    The design evals hit gpt-5.4's tokens-per-minute limit in every case; the default 2
    retries let one 429 end a 25-minute run."""
    github_webhook_secret: SecretStr | None = None
    """Secret of the GitHub App webhook (opsagent_api.github_hooks checks the signature)."""
    servicebus_namespace: str | None = None
    servicebus_queue: str = "agent-triggers"
    keyvault_uri: HttpUrl | None = None
    log_analytics_workspace_id: str | None = None

    agent_config_dir: str = "agent-config"
    scratch_dir: str = ".scratch"
    large_output_tokens: int = Field(default=20_000, gt=0)

    # Local stack (local/docker-compose.yml).
    opa_url: HttpUrl = HttpUrl("http://127.0.0.1:8181")
    postgres_uri: SecretStr | None = None
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr | None = None
    langfuse_host: HttpUrl | None = None
    tracing_backend: str = Field(default="none", pattern="^(none|langfuse|langsmith)$")

    # Durable run state (M10 slice 1, opsagent_agent.state).
    state_backend: str = Field(default="auto", pattern="^(auto|memory|postgres|cosmos)$")
    """Checkpoints and store. auto: postgres when OPSAGENT_POSTGRES_URI is set, else memory.
    cosmos: the agent's Cosmos DB account (the jobs in Azure)."""
    cosmos_endpoint: HttpUrl | None = None
    """When set, the thread registry, run records and pause flag live in Cosmos DB (also on
    the PC, so `opsagent pause` reaches the jobs in Azure); otherwise in files."""
    cosmos_database: str = "opsagent"
    state_dir: str = ".opsagent/state"
    transcript_dir: str = ".opsagent/transcripts"
    transcript_days: int = Field(default=30, gt=0)
    wakeup_max_per_thread: int = Field(default=3, gt=0)
    """Pending wakeups (schedule_wakeup) one conversation may hold."""
    wakeup_max_total: int = Field(default=20, gt=0)
    """Pending wakeups in all."""
    wakeup_overdue_minutes: int = Field(default=10, gt=0)
    """The heartbeat starts a wakeup that is this late (its queue message was lost, or the
    agent was paused when it came)."""
    wakeup_max_per_heartbeat: int = Field(default=3, gt=0)
    """Wakeups one heartbeat starts, so a backlog after a pause cannot spend the month."""
    stale_approval_hours: int = Field(default=24, gt=0)
    """The heartbeat reports a run that has waited this long for an approval."""
    park_approvals: bool = False
    """Jobs leave an approval waiting (and free the container) instead of rejecting it, so
    ``/approve`` on the issue can resume the run later. Set in Azure with durable state."""
    thread_lease_minutes: int = Field(default=240, gt=0)
    """How long a run holds its thread; a crashed run's lease runs out after this. Longer
    than the longest job timeout in agent-config/jobs.yaml (180 minutes)."""

    hitl_on_dev: bool = True
    # Who runs the agent locally; goes into OPA input and traces.
    requester: str = "local"

    models: ModelSettings = Field(default_factory=ModelSettings)
    budgets: BudgetSettings = Field(default_factory=BudgetSettings)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests should build ``Settings`` directly instead."""
    return Settings()
