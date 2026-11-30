package opsagent.change_test

import rego.v1

import data.opsagent.change

schema := "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#"

avm_module := {
	"type": "Microsoft.Resources/deployments",
	"name": "kv",
	"properties": {"template": {
		"$schema": schema,
		"resources": [
			{"type": "Microsoft.Resources/deployments", "name": "[format('46d3xbcp.res.keyvault-vault.{0}', '0.15.0')]"},
			{"type": "Microsoft.KeyVault/vaults", "name": "kv1"},
			{
				"type": "Microsoft.Resources/deployments",
				"name": "child",
				"properties": {"template": {"$schema": schema, "resources": [{"type": "Microsoft.KeyVault/vaults/secrets", "name": "s"}]}},
			},
		],
	}},
}

local_wrapper(inner) := {
	"type": "Microsoft.Resources/deployments",
	"name": "wrapper",
	"properties": {"template": {"$schema": schema, "resources": inner}},
}

test_avm_module_is_allowed if {
	count(change.deny) == 0 with input as {"$schema": schema, "resources": [avm_module]}
}

test_avm_inside_local_module_is_allowed if {
	count(change.deny) == 0 with input as {"$schema": schema, "resources": [local_wrapper([avm_module])]}
}

test_raw_resource_is_denied if {
	msgs := change.deny with input as {"$schema": schema, "resources": [{"type": "Microsoft.Storage/storageAccounts", "name": "x"}]}
	msgs == {"raw resource Microsoft.Storage/storageAccounts is not from an AVM module and has no exception"}
}

test_raw_resource_in_local_module_is_denied if {
	count(change.deny) == 1 with input as {"$schema": schema, "resources": [local_wrapper([{"type": "Microsoft.Web/sites", "name": "x"}])]}
}

test_symbolic_name_templates_and_existing_are_handled if {
	count(change.deny) == 0 with input as {"$schema": schema, "languageVersion": "2.0", "resources": {
		"kv": {"type": "Microsoft.KeyVault/vaults", "existing": true, "name": "x"},
		"mod": avm_module,
	}}
}

test_avm_marker_in_variable_is_recognised if {
	mod := {
		"type": "Microsoft.Resources/deployments",
		"name": "kv",
		"properties": {"template": {
			"$schema": schema,
			"variables": {"telemetryIdPrefix": "46d3xbcp.res.keyvault-vault"},
			"resources": {"vault": {"type": "Microsoft.KeyVault/vaults", "name": "kv1"}},
		}},
	}
	count(change.deny) == 0 with input as {"$schema": schema, "resources": [mod]}
}

test_exception_allows_raw_resource if {
	count(change.deny) == 0 with input as {"$schema": schema, "resources": [{"type": "Microsoft.Storage/storageAccounts", "name": "x"}]}
		with data.opsagent_exceptions.raw_resources as [{"type": "microsoft.storage/storageaccounts", "reason": "test"}]
}
