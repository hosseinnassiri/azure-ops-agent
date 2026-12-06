package opsagent.change_test

import rego.v1

import data.opsagent.change

good_tags := {"workload": "pilot", "environment": "dev", "owner": "team", "costCenter": "cc", "managedBy": "opsagent"}

kv_change(props, tags, loc) := {
	"changeType": "Create",
	"resourceId": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kv",
	"after": {"type": "Microsoft.KeyVault/vaults", "location": loc, "tags": tags, "properties": props},
}

test_compliant_change_passes if {
	count(change.deny) == 0 with input as {"changes": [kv_change({"publicNetworkAccess": "Disabled"}, good_tags, "canadacentral")]}
}

test_missing_tag_is_denied if {
	msgs := change.deny with input as {"changes": [kv_change({"publicNetworkAccess": "Disabled"}, object.remove(good_tags, ["owner"]), "canadacentral")]}
	some m in msgs
	contains(m, "missing required tag 'owner'")
}

test_disallowed_region_is_denied if {
	msgs := change.deny with input as {"changes": [kv_change({"publicNetworkAccess": "Disabled"}, good_tags, "eastus")]}
	some m in msgs
	contains(m, "not an allowed region")
}

test_public_access_is_denied if {
	msgs := change.deny with input as {"changes": [kv_change({"publicNetworkAccess": "Enabled"}, good_tags, "canadacentral")]}
	some m in msgs
	contains(m, "publicNetworkAccess")
}

test_public_access_excepted_by_type_and_group if {
	exc := {"public_endpoints": [{"type": "microsoft.keyvault/vaults", "resource_groups": ["rg"]}]}
	count(change.deny) == 0 with input as {"changes": [kv_change({"publicNetworkAccess": "Enabled"}, good_tags, "canadacentral")]}
		with data.opsagent_exceptions as exc
}

test_public_access_exception_is_scoped_to_its_groups if {
	exc := {"public_endpoints": [{"type": "microsoft.keyvault/vaults", "resource_groups": ["rg-other"]}]}
	msgs := change.deny with input as {"changes": [kv_change({"publicNetworkAccess": "Enabled"}, good_tags, "canadacentral")]}
		with data.opsagent_exceptions as exc
	some m in msgs
	contains(m, "publicNetworkAccess")
}

test_missing_public_access_is_denied if {
	msgs := change.deny with input as {"changes": [kv_change({}, good_tags, "canadacentral")]}
	some m in msgs
	contains(m, "publicNetworkAccess")
}

test_role_assignments_need_no_tags if {
	count(change.deny) == 0 with input as {"changes": [{
		"changeType": "Create",
		"resourceId": "/x/providers/Microsoft.Authorization/roleAssignments/1",
		"after": {"type": "Microsoft.Authorization/roleAssignments", "location": "global", "properties": {}},
	}]}
}

test_delete_needs_label if {
	msgs := change.deny with input as {"changes": [{"changeType": "Delete", "resourceId": "/x"}]}
	msgs == {"/x would be deleted; add the allow-delete label to proceed"}
	count(change.deny) == 0 with input as {"changes": [{"changeType": "Delete", "resourceId": "/x"}]}
		with data.opsagent_change_labels as {"allow-delete": true}
}

test_unchanged_resources_are_ignored if {
	count(change.deny) == 0 with input as {"changes": [{"changeType": "NoChange", "resourceId": "/x", "after": {"type": "Microsoft.KeyVault/vaults", "location": "eastus"}}]}
}

test_child_resources_need_no_tags if {
	child := {
		"changeType": "Create",
		"resourceId": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/a/deployments/gpt",
		"after": {"type": "Microsoft.CognitiveServices/accounts/deployments", "properties": {}},
	}
	count(change.deny) == 0 with input as {"changes": [child]}
}

test_public_exception_glob_covers_vended_groups if {
	kv := object.union(kv_change({"publicNetworkAccess": "Enabled"}, good_tags, "canadacentral"), {"resourceId": "/subscriptions/s/resourceGroups/rg-shop-dev/providers/Microsoft.KeyVault/vaults/kv"})
	count(change.deny) == 0 with input as {"changes": [kv]}
}

test_public_exception_glob_does_not_cover_other_groups if {
	kv := object.union(kv_change({"publicNetworkAccess": "Enabled"}, good_tags, "canadacentral"), {"resourceId": "/subscriptions/s/resourceGroups/rg-shop-staging/providers/Microsoft.KeyVault/vaults/kv"})
	msgs := change.deny with input as {"changes": [kv]}
	some m in msgs
	contains(m, "must set publicNetworkAccess to Disabled")
}
