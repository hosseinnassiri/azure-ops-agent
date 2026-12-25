package opsagent.vending_test

import rego.v1

import data.opsagent.vending

baseline := data.opsagent_config.vending.denied_types_baseline

lz(overrides) := object.union(
	{
		"workloadName": "shop",
		"location": "canadacentral",
		"environments": [{"name": "dev", "budget": 3}, {"name": "test", "budget": 2}],
		"appRoles": ["Key Vault Secrets User"],
		"deniedResourceTypes": baseline,
	},
	overrides,
)

req(overrides) := {"path": "workloads/shop/landing-zone.bicepparam", "parameters": lz(overrides)}

pilot := {"workloadName": "pilot", "environments": [
	{"name": "dev", "budget": 20, "addressPrefix": "10.100.0.0/24"},
	{"name": "test", "budget": 3},
]}

denies(overrides) := msgs if {
	msgs := vending.deny with input as req(overrides)
		with data.opsagent_landing_zones as {"pilot": pilot}
}

has(msgs, text) if {
	some m in msgs
	contains(m, text)
}

test_good_request_passes if {
	count(denies({})) == 0
}

test_good_request_with_vnet_passes if {
	count(denies({"environments": [{"name": "dev", "budget": 3, "addressPrefix": "10.100.1.0/24"}]})) == 0
}

test_bad_name if has(denies({"workloadName": "Shop_App"}), "lower-case")

test_reserved_name if {
	msgs := vending.deny with input as {"path": "workloads/sandbox/landing-zone.bicepparam", "parameters": lz({"workloadName": "sandbox"})}
	has(msgs, "reserved")
}

test_wrong_folder if {
	msgs := vending.deny with input as {"path": "workloads/other/landing-zone.bicepparam", "parameters": lz({})}
	has(msgs, "belongs in workloads/shop/landing-zone.bicepparam")
}

test_unknown_environment if has(denies({"environments": [{"name": "qa", "budget": 1}]}), "'qa' is not one of")

test_duplicate_environment if has(denies({"environments": [{"name": "dev", "budget": 1}, {"name": "dev", "budget": 1}]}), "listed twice")

test_no_environments if has(denies({"environments": []}), "at least one environment")

test_region if has(denies({"location": "eastus"}), "not an allowed region")

test_budget_over_cap if has(denies({"environments": [{"name": "dev", "budget": 30}]}), "between 1 and 25")

test_budget_envelope if {
	# pilot already takes 23 of 40.
	msgs := denies({"environments": [{"name": "dev", "budget": 10}, {"name": "test", "budget": 8}]})
	has(msgs, "total 41 a month, over the envelope of 40")
}

test_own_old_budget_not_counted_twice if {
	# Changing pilot itself replaces its entry instead of adding to it.
	msgs := vending.deny with input as {"path": "workloads/pilot/landing-zone.bicepparam", "parameters": lz({"workloadName": "pilot", "environments": [{"name": "dev", "budget": 25}, {"name": "test", "budget": 15}]})}
		with data.opsagent_landing_zones as {"pilot": pilot}
	count(msgs) == 0
}

test_prefix_outside_pool if has(denies({"environments": [{"name": "dev", "budget": 1, "addressPrefix": "10.1.0.0/24"}]}), "inside 10.100.0.0/16")

test_prefix_wrong_size if has(denies({"environments": [{"name": "dev", "budget": 1, "addressPrefix": "10.100.4.0/22"}]}), "must be a /24")

test_prefix_not_network_address if has(denies({"environments": [{"name": "dev", "budget": 1, "addressPrefix": "10.100.4.7/24"}]}), "must be a /24")

test_prefix_overlap_inside if {
	msgs := denies({"environments": [
		{"name": "dev", "budget": 1, "addressPrefix": "10.100.5.0/24"},
		{"name": "test", "budget": 1, "addressPrefix": "10.100.5.0/24"},
	]})
	has(msgs, "dev and test address ranges overlap")
}

test_prefix_overlap_other_lz if has(denies({"environments": [{"name": "dev", "budget": 1, "addressPrefix": "10.100.0.0/24"}]}), "overlaps pilot dev")

test_role_not_allowed if has(denies({"appRoles": ["Owner"]}), "'Owner' is not on the vending list")

test_cost_guard_baseline if has(denies({"deniedResourceTypes": ["microsoft.compute/virtualmachines"]}), "cost guard baseline")

without_aks := [t | some t in baseline; t != "microsoft.containerservice/managedclusters"]

test_cost_guard_exception_covers_lab if {
	msgs := vending.deny with input as {"path": "workloads/lab/landing-zone.bicepparam", "parameters": lz({
		"workloadName": "lab",
		"environments": [{"name": "dev", "budget": 10}],
		"deniedResourceTypes": without_aks,
	})}
		with data.opsagent_landing_zones as {}
	not has(msgs, "cost guard baseline")
}

test_cost_guard_exception_not_for_other_workload if {
	has(denies({"deniedResourceTypes": without_aks}), "managedclusters")
}

test_cost_guard_exception_needs_every_environment if {
	msgs := vending.deny with input as {"path": "workloads/lab/landing-zone.bicepparam", "parameters": lz({
		"workloadName": "lab",
		"environments": [{"name": "dev", "budget": 3}, {"name": "test", "budget": 2}],
		"deniedResourceTypes": without_aks,
	})}
		with data.opsagent_landing_zones as {}
	has(msgs, "managedclusters")
}
