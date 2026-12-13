package opsagent.conformance_test

import rego.v1

import data.opsagent.conformance

design := {
	"workload": "shop",
	"environments": [{"name": "dev", "budget": 10}, {"name": "prd", "budget": 2}],
	"app_roles": ["Key Vault Secrets User"],
	"components": [
		{"name": "log", "type": "microsoft.operationalinsights/workspaces", "sku": {"dev": "PerGB2018", "prd": "PerGB2018"}},
		{"name": "api", "type": "microsoft.app/containerapps", "sku": {"dev": "consumption", "prd": "consumption"}},
		{
			"name": "db", "type": "microsoft.dbforpostgresql/flexibleservers", "environments": ["dev"],
			"auto_stop": true, "sku": {"dev": "Standard_B1ms"},
		},
	],
}

lz := {"environments": [{"name": "dev", "budget": 10}, {"name": "prd", "budget": 2}], "appRoles": ["Key Vault Secrets User"]}

res(t, n, sku, tags) := {"type": t, "name": n, "sku": sku, "tags": tags}

dev_build := {"resources": [
	res("Microsoft.OperationalInsights/workspaces", "log-shop-dev", "PerGB2018", {}),
	res("Microsoft.App/containerApps", "ca-shop-api", null, {}),
	res("Microsoft.App/containerApps/authConfigs", "current", null, null),
	res("Microsoft.Insights/diagnosticSettings", "diag", null, null),
	res("Microsoft.Insights/metricAlerts", "alert", null, {}),
	res("Microsoft.DBforPostgreSQL/flexibleServers", "psql-shop-dev", "Standard_B1ms", {"autoStop": "true"}),
	res("Microsoft.CloudHealth/healthmodels", "hm-shop-dev", null, {}),
]}

prd_build := {"resources": [
	res("Microsoft.OperationalInsights/workspaces", "log-shop-prd", "PerGB2018", {}),
	res("Microsoft.App/containerApps", "ca-shop-api", null, {}),
	res("Microsoft.CloudHealth/healthmodels", "hm-shop-prd", null, {}),
]}

good := {
	"workload": "shop",
	"design": design,
	"landing_zone": lz,
	"template": true,
	"param_envs": ["dev", "prd"],
	"builds": {"dev": dev_build, "prd": prd_build},
}

denies(x) := r if {
	r := conformance.deny with input as x
}

test_good_passes if {
	count(denies(good)) == 0
}

test_landing_zone_only_before_the_bicep if {
	count(denies({"workload": "shop", "design": design, "landing_zone": lz, "template": false})) == 0
}

test_landing_zone_budget_must_match if {
	x := json.patch(good, [{"op": "replace", "path": "/landing_zone/environments/0/budget", "value": 12}])
	"dev budget is 12 in the landing zone request, 10 in the design" in denies(x)
}

test_landing_zone_environments_must_match if {
	x := json.patch(good, [{"op": "add", "path": "/landing_zone/environments/-", "value": {"name": "test", "budget": 2}}])
	"the landing zone request has environment 'test', the design does not" in denies(x)
}

test_landing_zone_app_roles_must_match if {
	x := json.patch(good, [{"op": "replace", "path": "/landing_zone/appRoles", "value": ["AcrPull"]}])
	some m in denies(x)
	startswith(m, "landing zone app roles")
}

test_every_environment_needs_a_parameter_file if {
	x := json.patch(good, [{"op": "replace", "path": "/param_envs", "value": ["dev"]}])
	"the design has environment 'prd', but workloads/shop/prd.bicepparam does not exist" in denies(x)
}

test_missing_component if {
	x := json.patch(good, [{"op": "remove", "path": "/builds/dev/resources/5"}])
	"dev: the design lists microsoft.dbforpostgresql/flexibleservers, the Bicep does not deploy one" in denies(x)
}

test_extra_component if {
	x := json.patch(good, [{"op": "add", "path": "/builds/prd/resources/-", "value": res("Microsoft.Storage/storageAccounts", "st", "Standard_LRS", {})}])
	"prd: the Bicep deploys microsoft.storage/storageaccounts, which the design does not list (update the design in the same pull request)" in denies(x)
}

test_dev_only_database_in_prd_is_extra if {
	x := json.patch(good, [{"op": "add", "path": "/builds/prd/resources/-", "value": res("Microsoft.DBforPostgreSQL/flexibleServers", "psql", "Standard_B1ms", {})}])
	some m in denies(x)
	startswith(m, "prd: the Bicep deploys microsoft.dbforpostgresql/flexibleservers")
}

test_sku_must_match if {
	x := json.patch(good, [{"op": "replace", "path": "/builds/dev/resources/5/sku", "value": "Standard_D2ds_v5"}])
	some m in denies(x)
	startswith(m, "dev: microsoft.dbforpostgresql/flexibleservers 'psql-shop-dev' has SKU Standard_D2ds_v5")
}

test_auto_stop_needs_the_tag if {
	x := json.patch(good, [{"op": "replace", "path": "/builds/dev/resources/5/tags", "value": {}}])
	some m in denies(x)
	contains(m, "needs the tag autoStop: 'true'")
}

test_unexpanded_module_counts_as_built if {
	x := json.patch(good, [
		{"op": "remove", "path": "/builds/dev/resources/5"},
		{"op": "add", "path": "/builds/dev/unexpanded", "value": ["Microsoft.DBforPostgreSQL/flexibleServers"]},
	])
	count(denies(x)) == 0
	w := conformance.warn with input as x
	count(w) == 1
}

test_snapshot_error_denies if {
	x := json.patch(good, [{"op": "replace", "path": "/builds/prd", "value": {"error": "boom"}}])
	"prd: the deployment snapshot failed: boom" in denies(x)
}

# Health models (M7): a supporting type, with a cap on billed metric signals.
entity(n, metric, other) := {"type": "Microsoft.CloudHealth/healthmodels/entities", "name": n, "sku": null, "tags": null, "signals": {"metric": metric, "other": other}}

with_health(entities) := object.union(good, {"builds": {
	"dev": {"resources": array.concat(dev_build.resources, array.concat(
		[res("Microsoft.CloudHealth/healthmodels", "hm-shop-dev", null, {})],
		entities,
	))},
	"prd": prd_build,
}})

test_health_model_is_not_a_component if {
	count(denies(with_health([entity("api", 2, []), entity("db", 1, [])]))) == 0
}

test_too_many_metric_signals_denied if {
	some m in denies(with_health([entity("api", 3, []), entity("db", 2, [])]))
	contains(m, "5 metric signals")
}

test_log_signals_denied if {
	some m in denies(with_health([entity("api", 1, ["azureLogAnalytics"])]))
	contains(m, "azureLogAnalytics")
}

test_every_environment_needs_a_health_model if {
	x := json.patch(good, [{"op": "remove", "path": "/builds/prd/resources/2"}])
	some m in denies(x)
	startswith(m, "prd: no health model")
}

test_health_model_turned_off_is_a_warning if {
	x := json.patch(good, [
		{"op": "remove", "path": "/builds/prd/resources/2"},
		{"op": "add", "path": "/builds/prd/health_model_off", "value": true},
	])
	count(denies(x)) == 0
	w := conformance.warn with input as x
	"prd: the health model is turned off (healthModelEnabled = false in prd.bicepparam)" in w
}

test_health_model_in_an_unexpanded_module_counts if {
	x := json.patch(good, [
		{"op": "remove", "path": "/builds/prd/resources/2"},
		{"op": "add", "path": "/builds/prd/unexpanded", "value": ["Microsoft.CloudHealth/healthmodels"]},
	])
	count(denies(x)) == 0
}
