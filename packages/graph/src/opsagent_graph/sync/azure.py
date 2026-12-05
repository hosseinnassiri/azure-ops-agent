"""Thin Azure clients for the sync jobs. The agent identity locally is sp-opsagent-local
(certificate, via AZURE_CLIENT_ID / AZURE_TENANT_ID / AZURE_CLIENT_CERTIFICATE_PATH), so
``DefaultAzureCredential`` picks it up from the environment; ``az login`` also works."""

from typing import Any, cast

from azure.core.credentials import TokenCredential
from azure.identity import DefaultAzureCredential
from azure.mgmt.resource.deploymentstacks import DeploymentStacksClient
from azure.mgmt.resourcegraph import ResourceGraphClient
from azure.mgmt.resourcegraph.models import QueryRequest, QueryRequestOptions

PAGE = 1000


def credential() -> TokenCredential:
    return DefaultAzureCredential(exclude_interactive_browser_credential=True)


class ResourceGraph:
    """Runs KQL against Resource Graph for one subscription, following skip tokens."""

    def __init__(self, cred: TokenCredential, subscription_id: str) -> None:
        self._client = ResourceGraphClient(cred)
        self._sub = subscription_id

    def query(self, kql: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        skip: str | None = None
        while True:
            options = QueryRequestOptions(top=PAGE, skip_token=skip, result_format="objectArray")
            resp = self._client.resources(
                QueryRequest(subscriptions=[self._sub], query=kql, options=options)
            )
            rows.extend(cast(list[dict[str, Any]], resp.data or []))
            skip = resp.skip_token
            if not skip:
                return rows


class Stacks:
    """Lists resource-group and subscription Deployment Stacks as plain dicts."""

    def __init__(self, cred: TokenCredential, subscription_id: str) -> None:
        self._client = DeploymentStacksClient(cred, subscription_id)

    def list_all(self) -> list[dict[str, Any]]:
        ops = self._client.deployment_stacks
        out = [s.as_dict() for s in ops.list_at_subscription()]
        return out

    def list_in(self, resource_group: str) -> list[dict[str, Any]]:
        return [
            s.as_dict()
            for s in self._client.deployment_stacks.list_at_resource_group(resource_group)
        ]
