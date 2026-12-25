package opsagent.design_test

import rego.v1

import data.opsagent.design

good := {
	"schema_version": 1,
	"workload": "shop",
	"title": "Order API",
	"location": "canadacentral",
	"reference_architecture": {
		"name": "Basic web application",
		"url": "https://learn.microsoft.com/azure/architecture/web-apps/app-service/architectures/basic-web-app",
	},
	"requirements": {"availability_target": 99.9, "rto_hours": 24, "rpo_hours": 24},
	"environments": [
		{"name": "dev", "budget": 3},
		{"name": "test", "budget": 2},
		{"name": "prd", "budget": 2},
	],
	"components": [
		{
			"name": "api",
			"type": "Microsoft.App/containerApps",
			"module": "br/public:avm/res/app/container-app",
			"sku": {"dev": "consumption", "test": "consumption", "prd": "consumption"},
			"auth": "entra",
			"public": true,
			"diagnostics": true,
			"alerts": ["HTTP 5xx above 5 in 5 minutes"],
			"depends_on": ["kv"],
			"monthly_cost": {"dev": 0.55, "test": 0.55, "prd": 1.1},
			"pricing": {
				"dev": {"unit_price": 0.000024, "unit": "consumption", "usage": 0},
				"test": {"unit_price": 0.000024, "unit": "consumption", "usage": 0},
				"prd": {"unit_price": 0.000024, "unit": "consumption", "usage": 20000},
			},
		},
		{
			"name": "kv",
			"type": "microsoft.keyvault/vaults",
			"module": "br/public:avm/res/key-vault/vault",
			"sku": {"dev": "standard", "test": "standard", "prd": "standard"},
			"auth": "managed-identity",
			"public": true,
			"diagnostics": true,
			"alerts": ["availability below 99.9%"],
			"monthly_cost": {"dev": 0.65, "test": 0.65, "prd": 0.65},
			"pricing": {
				"dev": {"unit_price": 0.1, "unit": "month"},
				"test": {"unit_price": 0.1, "unit": "month"},
				"prd": {"unit_price": 0.1, "unit": "month"},
			},
		},
	],
	"app_roles": ["Key Vault Secrets User"],
	"waf": {
		"reliability": [{"decision": "zone redundancy off", "tradeoff": "cost"}],
		"security": [{"decision": "Entra ID only"}],
		"cost_optimization": [{"decision": "scale to zero"}],
		"operational_excellence": [{"decision": "alerts per component"}],
		"performance_efficiency": [{"decision": "autoscale on HTTP"}],
	},
}

path := "workloads/shop/design/design.yaml"

lzs := {"pilot": {"workloadName": "pilot", "environments": [{"name": "dev", "budget": 20}, {"name": "test", "budget": 3}, {"name": "prd", "budget": 3}]}}

warns(d) := x if {
	x := design.warn with input as {"path": path, "design": d} with data.opsagent_landing_zones as lzs
}

denies(d) := x if {
	x := design.deny with input as {"path": path, "design": d} with data.opsagent_landing_zones as lzs
}

test_good_design_passes if {
	count(denies(good)) == 0
}

test_estimate_per_environment if {
	e := design.estimate with input as {"path": path, "design": good}
	round(e.dev * 100) == 120
	round(e.prd * 100) == 175
}

test_wrong_path if {
	some msg in design.deny with input as {"path": "workloads/other/design/design.yaml", "design": good}
	contains(msg, "belongs in workloads/shop/design/design.yaml")
}

test_reserved_name if {
	some msg in denies(object.union(good, {"workload": "vend"})) with input.path as "workloads/vend/design/design.yaml"
	contains(msg, "reserved")
}

test_region if {
	some msg in denies(object.union(good, {"location": "eastus"}))
	contains(msg, "not an allowed region")
}

test_reference_architecture_must_be_learn if {
	some msg in denies(object.union(good, {"reference_architecture": {"url": "https://example.com/x"}}))
	contains(msg, "Microsoft Learn")
}

test_all_waf_pillars if {
	d := json.remove(good, ["waf/security"])
	some msg in denies(d)
	contains(msg, "waf.security")
}

test_budget_envelope if {
	# pilot uses 26 of 40; 3 x 5 = 15 more is over.
	d := object.union(good, {"environments": [{"name": "dev", "budget": 5}, {"name": "test", "budget": 5}, {"name": "prd", "budget": 5}]})
	some msg in denies(d)
	contains(msg, "over the envelope of 40")
}

test_own_landing_zone_not_counted_twice if {
	own := object.union(lzs, {"shop": {"workloadName": "shop", "environments": [{"name": "dev", "budget": 14}]}})
	count(design.deny) == 0 with input as {"path": path, "design": good} with data.opsagent_landing_zones as own
}

test_estimate_over_budget if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/monthly_cost/dev", "value": 5}])
	some msg in denies(d)
	contains(msg, "dev estimate 5.65 a month is over its budget of 3")
}

test_missing_cost if {
	d := json.remove(good, ["components/0/monthly_cost/test"])
	some msg in denies(d)
	contains(msg, "no monthly_cost for test")
}

test_missing_sku if {
	d := json.remove(good, ["components/1/sku/prd"])
	some msg in denies(d)
	contains(msg, "'kv' has no sku for prd")
}

test_denied_type if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/type", "value": "Microsoft.Compute/virtualMachines"}])
	some msg in denies(d)
	contains(msg, "cost guard denies")
}

test_avm_required if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/module", "value": "raw"}])
	some msg in denies(d)
	contains(msg, "Azure Verified Module")
}

test_raw_allowed_by_exception if {
	d := json.patch(good, [
		{"op": "replace", "path": "/components/0/type", "value": "microsoft.authorization/roledefinitions"},
		{"op": "replace", "path": "/components/0/module", "value": "raw"},
	])
	every msg in denies(d) {
		not contains(msg, "Azure Verified Module")
	}
}

test_data_service_needs_identity_auth if {
	d := json.patch(good, [{"op": "replace", "path": "/components/1/auth", "value": "none"}])
	some msg in denies(d)
	contains(msg, "data service")
}

test_keys_not_allowed if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/auth", "value": "keys"}])
	some msg in denies(d)
	contains(msg, "no keys")
}

test_public_data_endpoint_needs_exception if {
	d := json.patch(good, [{"op": "replace", "path": "/components/1/type", "value": "microsoft.storage/storageaccounts"}])
	some msg in denies(d)
	contains(msg, "public microsoft.storage/storageaccounts in rg-shop-dev")
}

test_public_key_vault_is_excepted_in_poc if {
	every msg in denies(good) {
		not contains(msg, "exceptions.yaml")
	}
}

# A Service Bus Basic queue (no private endpoints) is excepted in every landing zone.
test_public_service_bus_is_excepted_in_landing_zones if {
	d := json.patch(good, [{"op": "replace", "path": "/components/1/type", "value": "microsoft.servicebus/namespaces"}])
	every msg in denies(d) {
		not contains(msg, "exceptions.yaml")
	}
}

test_diagnostics_required if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/diagnostics", "value": false}])
	some msg in denies(d)
	contains(msg, "diagnostics")
}

test_alerts_required_unless_reason if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/alerts", "value": []}])
	some msg in denies(d)
	contains(msg, "at least one alert")
	d2 := json.patch(d, [{"op": "add", "path": "/components/0/no_alerts_reason", "value": "covered by the app's own probe"}])
	every m in denies(d2) {
		not contains(m, "at least one alert")
	}
}

test_unknown_dependency if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/depends_on", "value": ["db"]}])
	some msg in denies(d)
	contains(msg, "depends on 'db'")
}

test_app_roles if {
	some msg in denies(object.union(good, {"app_roles": ["Owner"]}))
	contains(msg, "not on the vending list")
}

test_open_questions_warn if {
	w := design.warn with input as {"path": path, "design": object.union(good, {"open_questions": ["Is a CDN needed?"]})}
	w == {"open question: Is a CDN needed?"}
}

test_component_in_some_environments_only if {
	db := {
		"name": "db", "type": "microsoft.dbforpostgresql/flexibleservers",
		"module": "br/public:avm/res/db-for-postgre-sql/flexible-server",
		"environments": ["dev"], "sku": {"dev": "Standard_B1ms"}, "auth": "entra",
		"public": true, "diagnostics": true, "alerts": ["cpu above 80%"],
		"monthly_cost": {"dev": 2.4, "prd": 99},
		"pricing": {"dev": {"unit_price": 0.0185, "unit": "hour", "hours": 100}},
		"auto_stop": true,
	}
	d := json.patch(good, [
		{"op": "add", "path": "/components/-", "value": db},
		{"op": "replace", "path": "/environments/0/budget", "value": 5},
	])
	count(denies(d)) == 0
	e := design.estimate with input as {"path": path, "design": d}
	round(e.dev * 100) == 360
	e.prd == 1.75
}

test_component_environment_must_exist if {
	d := json.patch(good, [{"op": "add", "path": "/components/0/environments", "value": ["qa"]}])
	some msg in denies(d)
	contains(msg, "lists environment 'qa'")
}

test_pricing_required if {
	d := json.remove(good, ["components/0/pricing/test"])
	some msg in denies(d)
	contains(msg, "needs pricing.test")
}

test_hourly_price_must_reach_the_estimate if {
	db := {
		"name": "db", "type": "microsoft.dbforpostgresql/flexibleservers",
		"module": "br/public:avm/res/db-for-postgre-sql/flexible-server",
		"environments": ["dev"], "sku": {"dev": "Standard_B1ms"}, "auth": "entra",
		"public": true, "diagnostics": true, "alerts": ["cpu above 80%"],
		"monthly_cost": {"dev": 0.5},
		"pricing": {"dev": {"unit_price": 0.0185, "unit": "hour"}},
	}
	d := json.patch(good, [{"op": "add", "path": "/components/-", "value": db}])
	some msg in denies(d)
	msg == "component 'db' dev monthly_cost 0.5 is below its retail price: 0.0185 a hour gives 13.51 a month"
}

test_monthly_price_times_quantity if {
	d := json.patch(good, [
		{"op": "replace", "path": "/components/1/pricing/dev", "value": {"unit_price": 0.1, "unit": "month", "quantity": 5}},
		{"op": "replace", "path": "/components/1/monthly_cost/dev", "value": 0.4},
	])
	some msg in denies(d)
	contains(msg, "'kv' dev monthly_cost 0.4 is below")
}

test_fewer_hours_need_the_dev_stop_schedule if {
	d := json.patch(good, [{"op": "replace", "path": "/components/1/pricing/dev", "value": {"unit_price": 0.1, "unit": "hour", "hours": 1}}])
	some msg in denies(d)
	contains(msg, "'kv' dev is priced for 1 hours, but only a PostgreSQL server in dev")
}

test_consumption_needs_usage if {
	d := json.patch(good, [{"op": "remove", "path": "/components/0/pricing/prd/usage"}])
	some m in denies(d)
	startswith(m, "component 'api' needs pricing.prd")
}

test_consumption_cost_follows_price_times_usage if {
	d := json.patch(good, [{"op": "replace", "path": "/components/0/pricing/prd/usage", "value": 100000}])
	"component 'api' prd monthly_cost 1.1 is below its retail price: 2.4e-05 a consumption gives 2.4 a month" in denies(d)
}

test_alerts_are_priced if {
	d := json.patch(good, [{"op": "replace", "path": "/components/1/monthly_cost/dev", "value": 0.1}])
	"component 'kv' dev monthly_cost 0.1 leaves out its 1 alert(s) at 0.55 a month each: at least 0.65" in warns(d)
}

test_no_alerts_no_alert_cost if {
	d := json.patch(good, [
		{"op": "replace", "path": "/components/1/alerts", "value": []},
		{"op": "add", "path": "/components/1/no_alerts_reason", "value": "probe covers it"},
		{"op": "replace", "path": "/components/1/monthly_cost/dev", "value": 0.1},
	])
	count(denies(d)) == 0
	ws := warns(d)
	every m in ws {
		not contains(m, "alert(s) at")
	}
}

test_denied_type_allowed_by_cost_guard_exception if {
	d := json.patch(object.union(good, {"workload": "lab", "environments": [{"name": "dev", "budget": 10}]}), [
		{"op": "replace", "path": "/components/0/type", "value": "Microsoft.ContainerService/managedClusters"},
		{"op": "replace", "path": "/components/0/module", "value": "br/public:avm/res/container-service/managed-cluster"},
	])
	not has_cost_guard_msg(d)
}

has_cost_guard_msg(d) if {
	some msg in denies(d) with input.path as "workloads/lab/design/design.yaml"
	contains(msg, "cost guard denies")
}
