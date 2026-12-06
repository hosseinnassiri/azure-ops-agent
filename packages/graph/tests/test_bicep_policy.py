from pathlib import Path
from typing import Any

from opsagent_graph.sync.bicep import scan_repo, stack_template, stacks_batch
from opsagent_graph.sync.policy import build_batch as policy_batch

REPO = Path(__file__).resolve().parents[3]


def test_stack_template_convention() -> None:
    assert stack_template("stk-opsagent") == "infra/agent-lz/main.bicep"
    assert stack_template("stk-governance") == "infra/governance/main.bicep"
    assert stack_template("stk-refapi-dev") == "workloads/refapi/main.bicep"
    assert stack_template("stk-sbx-123") is None
    assert stack_template("something-else") is None


def test_scan_repo_finds_avm_modules_in_this_repo() -> None:
    b = scan_repo(REPO, commit="abc")
    files = {k for (label, k) in b.nodes if label == "BicepFile"}
    assert {"infra/agent-lz/main.bicep", "workloads/refapi/main.bicep"} <= files
    assert b.nodes[("BicepFile", "workloads/refapi/main.bicep")].props["commit"] == "abc"
    uses = {(e.from_key, e.to_key) for e in b.edges_of("USES_MODULE")}
    assert any(
        f == "workloads/refapi/main.bicep"
        and m.startswith("avm/res/db-for-postgre-sql/flexible-server@")
        for f, m in uses
    )


def test_scan_repo_parses_module_versions(tmp_path: Path) -> None:
    (tmp_path / "workloads" / "w").mkdir(parents=True)
    (tmp_path / "workloads" / "w" / "main.bicep").write_text(
        "module a 'br/public:avm/res/key-vault/vault:0.15.0' = {}\n"
        'module b "br/public:avm/ptn/x/y:1.2.3" = {}\n'
        "module c './local.bicep' = {}\n"
    )
    b = scan_repo(tmp_path)
    assert {k for (label, k) in b.nodes if label == "BicepModule"} == {
        "avm/res/key-vault/vault@0.15.0",
        "avm/ptn/x/y@1.2.3",
    }


def test_stacks_link_resources_and_files() -> None:
    stack: dict[str, Any] = {
        "id": "/subscriptions/S/resourceGroups/rg-refapi-dev/providers/Microsoft.Resources/deploymentStacks/stk-refapi-dev",
        "name": "stk-refapi-dev",
        "properties": {
            "denySettings": {"mode": "none"},
            "resources": [
                {
                    "id": "/subscriptions/S/resourceGroups/rg-refapi-dev/providers/Microsoft.KeyVault/vaults/KV1",
                    "status": "managed",
                },
                {"id": "/subscriptions/S/x/detached", "status": "detached"},
            ],
        },
    }
    b = stacks_batch([stack], {"workloads/refapi/main.bicep"})
    sid = stack["id"].lower()
    assert b.nodes[("DeploymentStack", sid)].props["denySettings"] == "none"
    assert ("DEFINED_IN", sid, "workloads/refapi/main.bicep") in b.edges
    defined = [e for e in b.edges_of("DEFINED_IN") if e.from_label == "Resource"]
    assert [e.from_key for e in defined] == [
        "/subscriptions/s/resourcegroups/rg-refapi-dev/providers/microsoft.keyvault/vaults/kv1"
    ]


def test_policy_states_become_non_compliant_edges() -> None:
    b = policy_batch(
        [
            {
                "resourceId": "/X/R1",
                "assignmentId": "/A/1",
                "assignmentName": "tags",
                "definitionAction": "deny",
                "timestamp": "t",
            }
        ],
        [{"id": "/A/1", "name": "tags", "displayName": "Tags", "enforcementMode": "DoNotEnforce"}],
    )
    assert b.nodes[("PolicyAssignment", "/a/1")].props["displayName"] == "Tags"
    (edge,) = b.edges_of("NON_COMPLIANT_WITH")
    assert (edge.from_key, edge.to_key, edge.props["effect"]) == ("/x/r1", "/a/1", "deny")


def test_policy_assignment_created_from_state_alone() -> None:
    b = policy_batch([{"resourceId": "/x", "assignmentId": "/a/2", "assignmentName": "loc"}])
    assert b.nodes[("PolicyAssignment", "/a/2")].props["name"] == "loc"
