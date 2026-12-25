# Rule set
# title: Landing zone requests
# description: >
#   Rules on a workload landing zone request, workloads/<name>/landing-zone.bicepparam
#   compiled with `bicep build-params` (M4, infra/vending): name, environments, budgets
#   inside the subscription envelope, VNet ranges from the pool without overlaps, app roles
#   from the allowed list, and the cost guard baseline. Input: {"path", "parameters"} with
#   parameter values; data.opsagent_landing_zones holds every landing zone in the repo by
#   workload name, so budgets and address ranges are checked across all of them.
# custom:
#   principle: Vending is self-service inside fixed limits; widening a limit is a human change.
package opsagent.vending

import rego.v1

cfg := data.opsagent_config.vending

lz := input.parameters

name := lz.workloadName

envs := object.get(lz, "environments", [])

# Every other landing zone in the repo (this one is replaced by the request).
default landing_zones := {}

landing_zones := data.opsagent_landing_zones

others[n] := p if {
	some n, p in landing_zones
	n != name
}

deny contains msg if {
	not regex.match(`^[a-z][a-z0-9]{1,7}$`, name)
	msg := sprintf("workloadName '%v' must be 2 to 8 lower-case letters or digits, starting with a letter", [name])
}

deny contains msg if {
	name in {n | some n in cfg.reserved_names}
	msg := sprintf("workloadName '%s' is reserved for the platform", [name])
}

# The file must sit in the workload's own folder: workloads/<workloadName>/landing-zone.bicepparam.
deny contains msg if {
	input.path
	want := sprintf("workloads/%s/landing-zone.bicepparam", [name])
	trim_prefix(input.path, "./") != want
	msg := sprintf("a landing zone for '%s' belongs in %s, not %s", [name, want, input.path])
}

deny contains "a landing zone needs at least one environment" if count(envs) == 0

deny contains msg if {
	some e in envs
	not e.name in {x | some x in cfg.environments}
	msg := sprintf("environment '%v' is not one of %v", [e.name, cfg.environments])
}

deny contains msg if {
	some i, j
	i < j
	envs[i].name == envs[j].name
	msg := sprintf("environment '%s' is listed twice", [envs[i].name])
}

deny contains msg if {
	not lower(lz.location) in {lower(l) | some l in data.opsagent_config.allowed_locations}
	msg := sprintf("location '%v' is not an allowed region", [lz.location])
}

# ---------- Budgets ----------

deny contains msg if {
	some e in envs
	not valid_budget(e.budget)
	msg := sprintf("%s budget %v must be between 1 and %v a month", [e.name, e.budget, cfg.max_environment_budget])
}

valid_budget(b) if {
	is_number(b)
	b >= 1
	b <= cfg.max_environment_budget
}

lz_budget(p) := sum([b | some e in object.get(p, "environments", []); b := object.get(e, "budget", 0)])

total_budget := lz_budget(lz) + sum([lz_budget(p) | some p in others])

deny contains msg if {
	total_budget > cfg.budget_envelope
	msg := sprintf(
		"landing zone budgets would total %v a month, over the envelope of %v (this request: %v)",
		[total_budget, cfg.budget_envelope, lz_budget(lz)],
	)
}

# ---------- Network ----------

prefix(e) := e.addressPrefix if {
	e.addressPrefix
	e.addressPrefix != ""
}

deny contains msg if {
	some e in envs
	p := prefix(e)
	not valid_cidr(p)
	msg := sprintf("%s addressPrefix '%s' must be a /%v inside %s", [e.name, p, cfg.address_prefix_length, cfg.address_pool])
}

valid_cidr(p) if {
	parts := split(p, "/")
	count(parts) == 2
	to_number(parts[1]) == cfg.address_prefix_length
	net.cidr_contains(cfg.address_pool, p)

	# The network address itself, not a host inside it (10.100.1.5/24).
	p in net.cidr_merge([p])
}

deny contains msg if {
	some i, j
	i < j
	a := prefix(envs[i])
	b := prefix(envs[j])
	net.cidr_intersects(a, b)
	msg := sprintf("%s and %s address ranges overlap (%s, %s)", [envs[i].name, envs[j].name, a, b])
}

deny contains msg if {
	some e in envs
	a := prefix(e)
	some other, p in others
	some oe in object.get(p, "environments", [])
	b := prefix(oe)
	net.cidr_intersects(a, b)
	msg := sprintf("%s addressPrefix %s overlaps %s %s (%s)", [e.name, a, other, oe.name, b])
}

# ---------- Roles and cost guard ----------

deny contains msg if {
	some r in object.get(lz, "appRoles", [])
	not r in {x | some x in cfg.app_roles}
	msg := sprintf("app role '%v' is not on the vending list %v", [r, cfg.app_roles])
}

deny contains msg if {
	denied := {lower(t) | some t in object.get(lz, "deniedResourceTypes", [])}
	some t in cfg.denied_types_baseline
	not lower(t) in denied
	not cost_guard_excepted(lower(t))
	msg := sprintf("deniedResourceTypes must keep the cost guard baseline: '%s' is missing", [t])
}

# data/exceptions.yaml: cost_guard. The type may leave deniedResourceTypes only when every
# environment's resource group of this landing zone is covered by one entry.
cost_guard_excepted(t) if {
	count(envs) > 0
	every e in envs {
		cost_guard_allowed(t, sprintf("rg-%s-%s", [name, e.name]))
	}
}

cost_guard_allowed(t, rg) if {
	some x in data.opsagent_exceptions.cost_guard
	lower(x.type) == t
	some pattern in x.resource_groups
	glob.match(lower(pattern), [], rg)
}
