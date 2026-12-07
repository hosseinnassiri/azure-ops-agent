package opsagent.change_test

import rego.v1

import data.opsagent.change

tags := {"workload": "pilot", "environment": "sandbox", "owner": "team", "costCenter": "cc", "managedBy": "opsagent-sandbox"}

res(rg, type, name, extra) := {
	"changeType": "Create",
	"resourceId": sprintf("/subscriptions/s/resourceGroups/%s/providers/%s/%s", [rg, type, name]),
	"after": object.union({"type": type, "location": "canadacentral", "tags": tags}, extra),
}

sandbox_denies := {m | some m in change.deny; contains(m, "the sandbox")}

test_cheap_sandbox_passes if {
	changes := [
		res("rg-sandbox", "Microsoft.DBforPostgreSQL/flexibleServers", "psql", {"sku": {"name": "Standard_B1ms", "tier": "Burstable"}, "properties": {"publicNetworkAccess": "Disabled"}}),
		res("rg-sandbox", "Microsoft.App/containerApps", "ca", {"properties": {"template": {"scale": {"minReplicas": 0, "maxReplicas": 3}}}}),
		res("rg-sandbox", "Microsoft.App/managedEnvironments", "cae", {"properties": {"workloadProfiles": [{"name": "Consumption", "workloadProfileType": "Consumption"}]}}),
		res("rg-sandbox", "Microsoft.Cache/redis", "redis", {"properties": {"sku": {"name": "Basic", "family": "C", "capacity": 0}}}),
	]
	count(sandbox_denies) == 0 with input as {"changes": changes}
}

test_denied_type_in_sandbox if {
	changes := [res("rg-sandbox", "Microsoft.Compute/virtualMachines", "vm", {})]
	msgs := change.deny with input as {"changes": changes}
	some m in msgs
	contains(m, "not allowed in the sandbox")
}

test_large_postgres_in_sandbox if {
	changes := [res("rg-sandbox", "Microsoft.DBforPostgreSQL/flexibleServers", "psql", {"sku": {"name": "Standard_D2ds_v5", "tier": "GeneralPurpose"}})]
	msgs := change.deny with input as {"changes": changes}
	some m in msgs
	contains(m, "too large for the sandbox")
}

test_always_on_replica_in_sandbox if {
	changes := [res("rg-sandbox", "Microsoft.App/containerApps", "ca", {"properties": {"template": {"scale": {"minReplicas": 1}}}})]
	msgs := change.deny with input as {"changes": changes}
	some m in msgs
	contains(m, "minReplicas 1")
}

test_dedicated_profile_in_sandbox if {
	changes := [res("rg-sandbox", "Microsoft.App/managedEnvironments", "cae", {"properties": {"workloadProfiles": [{"name": "d4", "workloadProfileType": "D4"}]}})]
	msgs := change.deny with input as {"changes": changes}
	some m in msgs
	contains(m, "workload profile D4")
}

test_standard_redis_in_sandbox if {
	changes := [res("rg-sandbox", "Microsoft.Cache/redis", "redis", {"properties": {"sku": {"name": "Standard", "capacity": 1}}})]
	msgs := change.deny with input as {"changes": changes}
	some m1 in msgs
	contains(m1, "Redis SKU standard")
	some m2 in msgs
	contains(m2, "Redis capacity 1")
}

test_limits_do_not_apply_outside_sandbox if {
	changes := [
		res("rg-pilot-prd", "Microsoft.DBforPostgreSQL/flexibleServers", "psql", {"sku": {"name": "Standard_D2ds_v5", "tier": "GeneralPurpose"}}),
		res("rg-pilot-prd", "Microsoft.App/containerApps", "ca", {"properties": {"template": {"scale": {"minReplicas": 2}}}}),
	]
	count(sandbox_denies) == 0 with input as {"changes": changes}
}
