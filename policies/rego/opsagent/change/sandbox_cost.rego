# Rule set
# title: Sandbox cost limits
# description: >
#   Rules on the what-if of a verification run in the sandbox resource group: no expensive
#   resource types, the smallest database and cache sizes, no always-on container replicas and
#   only the Consumption profile. Changes in any other resource group are not affected.
# custom:
#   principle: Verification proves a change works; it should cost cents, not the month's credit.
package opsagent.change

import rego.v1

sbx := cfg.sandbox

in_sandbox(c) if resource_group(c) == lower(sbx.resource_group)

sandbox_changes contains c if {
	some c in changed
	in_sandbox(c)
}

deny contains msg if {
	some c in sandbox_changes
	rtype(c) in {lower(t) | some t in sbx.denied_types}
	msg := sprintf("%s: %s is not allowed in the sandbox (cost)", [c.resourceId, c.after.type])
}

deny contains msg if {
	some c in sandbox_changes
	rtype(c) == "microsoft.dbforpostgresql/flexibleservers"
	sku := lower(object.get(c.after, ["sku", "name"], "missing"))
	not sku in {lower(s) | some s in sbx.postgres_skus}
	msg := sprintf("%s: PostgreSQL SKU %s is too large for the sandbox (allowed: %s)", [c.resourceId, sku, concat(", ", sbx.postgres_skus)])
}

deny contains msg if {
	some c in sandbox_changes
	rtype(c) == "microsoft.cache/redis"
	sku := lower(object.get(c.after, ["properties", "sku", "name"], "missing"))
	not sku in {lower(s) | some s in sbx.redis_skus}
	msg := sprintf("%s: Redis SKU %s is not allowed in the sandbox (allowed: %s)", [c.resourceId, sku, concat(", ", sbx.redis_skus)])
}

deny contains msg if {
	some c in sandbox_changes
	rtype(c) == "microsoft.cache/redis"
	cap := object.get(c.after, ["properties", "sku", "capacity"], 0)
	cap > sbx.redis_max_capacity
	msg := sprintf("%s: Redis capacity %v is over the sandbox limit of %v", [c.resourceId, cap, sbx.redis_max_capacity])
}

deny contains msg if {
	some c in sandbox_changes
	rtype(c) == "microsoft.app/containerapps"
	n := object.get(c.after, ["properties", "template", "scale", "minReplicas"], 0)
	n > sbx.container_app_max_min_replicas
	msg := sprintf("%s: minReplicas %v keeps a replica running; the sandbox allows %v", [c.resourceId, n, sbx.container_app_max_min_replicas])
}

deny contains msg if {
	some c in sandbox_changes
	rtype(c) == "microsoft.app/managedenvironments"
	some p in object.get(c.after, ["properties", "workloadProfiles"], [])
	kind := lower(object.get(p, "workloadProfileType", "missing"))
	not kind in {lower(k) | some k in sbx.container_env_profiles}
	msg := sprintf("%s: workload profile %s is not allowed in the sandbox (use Consumption)", [c.resourceId, p.workloadProfileType])
}
