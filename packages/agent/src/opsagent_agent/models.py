"""Chat models and embeddings per role, from settings.

``azure_openai:<deployment>`` resolves to a Foundry (AI Services) deployment on
``OPSAGENT_FOUNDRY_ENDPOINT``, signed in with Entra ID (local auth is disabled on the
account): locally that is sp-opsagent-local's certificate or ``az login``. Any other
``provider:model`` string goes to LangChain's ``init_chat_model`` unchanged.
"""

from collections.abc import Callable
from functools import lru_cache

from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings

from opsagent_core import ModelRole, Settings

COGNITIVE_SCOPE = "https://cognitiveservices.azure.com/.default"
FOUNDRY_PREFIX = "azure_openai:"


class ModelConfigError(ValueError):
    """A model setting cannot be resolved (e.g. no Foundry endpoint configured)."""


@lru_cache(maxsize=1)
def _token_provider() -> Callable[[], str]:
    cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    return get_bearer_token_provider(cred, COGNITIVE_SCOPE)


def _endpoint(settings: Settings) -> str:
    if settings.foundry_endpoint is None:
        raise ModelConfigError(
            "OPSAGENT_FOUNDRY_ENDPOINT is not set: deploy infra/agent-lz, then run "
            "scripts/local-env.sh"
        )
    return str(settings.foundry_endpoint)


def chat_model(spec: str, settings: Settings) -> BaseChatModel:
    if spec.startswith(FOUNDRY_PREFIX):
        return AzureChatOpenAI(
            azure_endpoint=_endpoint(settings),
            azure_deployment=spec.removeprefix(FOUNDRY_PREFIX),
            api_version=settings.foundry_api_version,
            azure_ad_token_provider=_token_provider(),
            max_retries=settings.model_max_retries,
        )
    return init_chat_model(spec)


def foundry_model_factory(settings: Settings) -> Callable[[ModelRole], BaseChatModel]:
    """Model per role. Instances are cached so subagents on the same tier share one."""
    cache: dict[str, BaseChatModel] = {}

    def factory(role: ModelRole) -> BaseChatModel:
        spec = settings.models.for_role(role)
        if spec not in cache:
            cache[spec] = chat_model(spec, settings)
        return cache[spec]

    return factory


class FoundryEmbedder:
    """``opsagent_core.interfaces.Embedder`` on a Foundry embeddings deployment."""

    def __init__(self, settings: Settings) -> None:
        spec = settings.models.embedding
        if not spec.startswith(FOUNDRY_PREFIX):
            raise ModelConfigError(f"embedding model must be {FOUNDRY_PREFIX}<deployment>")
        self._client = AzureOpenAIEmbeddings(
            azure_endpoint=_endpoint(settings),
            azure_deployment=spec.removeprefix(FOUNDRY_PREFIX),
            api_version=settings.foundry_api_version,
            azure_ad_token_provider=_token_provider(),
            max_retries=settings.model_max_retries,
        )

    def embed(self, text: str) -> list[float]:
        return self._client.embed_query(text)
