from typing import Any

import pytest

SUB = "00000000-0000-0000-0000-000000000001"
RG = f"/subscriptions/{SUB}/resourcegroups/rg-refapi-dev"


def rid(provider_path: str) -> str:
    return f"{RG}/providers/{provider_path}".lower()


TAGS = {"workload": "refapi", "environment": "dev", "owner": "me"}


def row(provider_path: str, type_: str, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": rid(provider_path),
        "name": provider_path.rsplit("/", 1)[-1],
        "type": type_,
        "location": "canadacentral",
        "resourceGroup": "rg-refapi-dev",
        "subscriptionId": SUB,
        "tags": TAGS,
        "sku": None,
        "kind": "",
        "identity": None,
        "managedBy": "",
        "properties": {},
    }
    base.update(extra)
    return base


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def __iter__(self):  # type: ignore[no-untyped-def]
        for r in self._rows:
            yield FakeRecord(r)


class FakeRecord:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def data(self) -> dict[str, Any]:
        return dict(self._data)


class FakeDriver:
    """Records execute_query calls; read sessions return canned rows."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.rows = rows or []
        self.access_modes: list[str] = []

    def execute_query(self, query: str, params: dict[str, Any] | None = None, **kw: Any) -> Any:
        merged = dict(params or {})
        merged.update({k: v for k, v in kw.items() if not k.endswith("_")})
        self.calls.append((query, merged))
        return ([FakeRecord(r) for r in self.rows if "SchemaMigration" in query], None, None)

    def session(self, **kw: Any) -> "FakeSession":
        self.access_modes.append(kw.get("default_access_mode", ""))
        return FakeSession(self)


class FakeSession:
    def __init__(self, driver: FakeDriver) -> None:
        self._driver = driver

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute_read(self, fn: Any) -> Any:
        return fn(self)

    def run(self, query: str, params: dict[str, Any]) -> FakeResult:
        self._driver.calls.append((query, params))
        return FakeResult(self._driver.rows)


@pytest.fixture
def fake_driver() -> FakeDriver:
    return FakeDriver()


@pytest.fixture
def make_driver() -> type[FakeDriver]:
    return FakeDriver


class Ids:
    SUB = SUB
    RG = RG
    TAGS = TAGS
    rid = staticmethod(rid)


@pytest.fixture
def ids() -> type[Ids]:
    return Ids


def estate_rows() -> list[dict[str, Any]]:
    vnet = "Microsoft.Network/virtualNetworks/vnet-refapi-dev"
    return [
        row(vnet, "microsoft.network/virtualnetworks"),
        row("Microsoft.KeyVault/vaults/kv1", "microsoft.keyvault/vaults", sku={"name": "standard"}),
        row(
            "Microsoft.Network/privateEndpoints/pe-kv",
            "microsoft.network/privateendpoints",
            properties={
                "subnet": {
                    "id": f"/subscriptions/{SUB}/resourceGroups/rg-refapi-dev/providers/{vnet}/subnets/snet-pe"
                },
                "privateLinkServiceConnections": [
                    {
                        "properties": {
                            "privateLinkServiceId": rid("Microsoft.KeyVault/vaults/kv1").upper()
                        }
                    }
                ],
                "provisioningState": "Succeeded",
            },
        ),
        row(
            "Microsoft.ManagedIdentity/userAssignedIdentities/id-refapi-dev",
            "microsoft.managedidentity/userassignedidentities",
        ),
        row("Microsoft.App/managedEnvironments/cae", "microsoft.app/managedenvironments"),
        row(
            "Microsoft.App/containerApps/ca-refapi-api",
            "microsoft.app/containerapps",
            identity={
                "type": "UserAssigned",
                "userAssignedIdentities": {
                    rid("Microsoft.ManagedIdentity/userAssignedIdentities/id-refapi-dev"): {}
                },
            },
            properties={
                "managedEnvironmentId": rid("Microsoft.App/managedEnvironments/cae"),
                "outputs": {"self": rid("Microsoft.App/containerApps/ca-refapi-api")},
            },
        ),
        row("Microsoft.Sql/servers/sql1", "microsoft.sql/servers"),
        row("Microsoft.Sql/servers/sql1/databases/app", "microsoft.sql/servers/databases"),
        row(
            "Microsoft.Web/sites/outside",
            "microsoft.web/sites",
            properties={
                "serverFarmId": "/subscriptions/other/resourceGroups/x/providers/Microsoft.Web/serverfarms/p"
            },
        ),
    ]


@pytest.fixture
def estate() -> list[dict[str, Any]]:
    return estate_rows()
