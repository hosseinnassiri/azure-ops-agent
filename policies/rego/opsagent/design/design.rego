# Rule set
# title: Workload designs
# description: >
#   Rules on a workload design, workloads/<name>/design/design.yaml (M6): what the solution
#   architect proposes before any Bicep is written. Region, environments and budgets inside
#   the vending limits (across every landing zone in the repo), the cost estimate inside each
#   environment's budget, AVM modules, no resource types the cost guard denies, Entra ID or
#   managed identity auth, diagnostics and alerts on every component, a WAF review on all five
#   pillars, and public endpoints on data services only where exceptions.yaml already allows
#   them. Input: {"path", "design"}; data.opsagent_landing_zones as in opsagent.vending.
# custom:
#   principle: >
#     A design is approved once by a human; the policy makes sure what they approve can be
#     built and run inside the limits, so the approval is about the architecture, not the
#     guardrails.
package opsagent.design

import rego.v1

cfg := data.opsagent_config

vend := cfg.vending

d := input.design

name := object.get(d, "workload", "")

envs := object.get(d, "environments", [])

env_names := [e.name | some e in envs]

components := object.get(d, "components", [])

pillars := ["reliability", "security", "cost_optimization", "operational_excellence", "performance_efficiency"]

auth_values := {"entra", "managed-identity", "none"}

default landing_zones := {}

landing_zones := data.opsagent_landing_zones

# A key with a value that is not null or an empty string.
has_value(obj, key) if {
	v := obj[key]
	v != null
	v != ""
}

# ---------- Identity of the design ----------

deny contains "schema_version must be 1" if object.get(d, "schema_version", 0) != 1

deny contains msg if {
	not regex.match(`^[a-z][a-z0-9]{1,7}$`, name)
	msg := sprintf("workload '%v' must be 2 to 8 lower-case letters or digits, starting with a letter", [name])
}

deny contains msg if {
	name in {n | some n in vend.reserved_names}
	msg := sprintf("workload '%s' is reserved for the platform", [name])
}

deny contains msg if {
	input.path
	want := sprintf("workloads/%s/design/design.yaml", [name])
	trim_prefix(input.path, "./") != want
	msg := sprintf("the design for '%s' belongs in %s, not %s", [name, want, input.path])
}

deny contains msg if {
	not lower(object.get(d, "location", "")) in {lower(l) | some l in cfg.allowed_locations}
	msg := sprintf("location '%v' is not an allowed region", [object.get(d, "location", "")])
}

# CAF and WAF: every design starts from a reference architecture in the Architecture Center
# (or another Microsoft Learn page), so the reviewer can see what it departs from.
deny contains "reference_architecture.url must be a Microsoft Learn page (https://learn.microsoft.com/...)" if {
	url := object.get(object.get(d, "reference_architecture", {}), "url", "")
	not startswith(url, "https://learn.microsoft.com/")
}

deny contains msg if {
	some p in pillars
	count(object.get(object.get(d, "waf", {}), p, [])) == 0
	msg := sprintf("waf.%s needs at least one decision (all five pillars are reviewed)", [p])
}

# ---------- Environments and budgets (same limits as vending) ----------

deny contains "a design needs at least one environment" if count(envs) == 0

deny contains msg if {
	some e in envs
	not e.name in {x | some x in vend.environments}
	msg := sprintf("environment '%v' is not one of %v", [e.name, vend.environments])
}

deny contains msg if {
	some i, j
	i < j
	envs[i].name == envs[j].name
	msg := sprintf("environment '%s' is listed twice", [envs[i].name])
}

deny contains msg if {
	some e in envs
	not valid_budget(object.get(e, "budget", null))
	msg := sprintf("%s budget %v must be between 1 and %v a month", [e.name, object.get(e, "budget", null), vend.max_environment_budget])
}

valid_budget(b) if {
	is_number(b)
	b >= 1
	b <= vend.max_environment_budget
}

design_budget := sum([b | some e in envs; b := object.get(e, "budget", 0); is_number(b)])

lz_budget(p) := sum([b | some e in object.get(p, "environments", []); b := object.get(e, "budget", 0)])

# Every other landing zone in the repo; this workload's own (if it exists) is replaced.
total_budget := design_budget + sum([lz_budget(p) | some n, p in landing_zones; n != name])

deny contains msg if {
	total_budget > vend.budget_envelope
	msg := sprintf(
		"landing zone budgets would total %v a month, over the envelope of %v (this design: %v)",
		[total_budget, vend.budget_envelope, design_budget],
	)
}

deny contains msg if {
	some r in object.get(d, "app_roles", [])
	not r in {x | some x in vend.app_roles}
	msg := sprintf("app role '%v' is not on the vending list %v", [r, vend.app_roles])
}

# ---------- Components ----------

deny contains "a design needs at least one component" if count(components) == 0

deny contains msg if {
	some i, j
	i < j
	components[i].name == components[j].name
	msg := sprintf("component '%s' is listed twice", [components[i].name])
}

component_names := {c.name | some c in components}

deny contains msg if {
	some c in components
	some dep in object.get(c, "depends_on", [])
	not dep in component_names
	msg := sprintf("component '%s' depends on '%s', which is not a component", [c.name, dep])
}

ctype(c) := lower(object.get(c, "type", ""))

# The environments a component runs in: all of the design's, unless it lists fewer (for
# example a database in dev only, to save credit).
comp_envs(c) := c.environments if is_array(c.environments)

else := env_names

deny contains msg if {
	some c in components
	some e in object.get(c, "environments", [])
	not e in env_names
	msg := sprintf("component '%s' lists environment '%v', which the design does not have", [c.name, e])
}

deny contains msg if {
	some c in components
	not regex.match(`^microsoft\.[a-z0-9]+/[a-z0-9/]+$`, ctype(c))
	msg := sprintf("component '%s' type '%v' must be an Azure resource type (microsoft.<provider>/<type>)", [c.name, object.get(c, "type", "")])
}

# The landing zone's cost guard would deny these at deploy time anyway.
deny contains msg if {
	some c in components
	ctype(c) in {lower(t) | some t in vend.denied_types_baseline}
	some e in comp_envs(c)
	not cost_guard_allowed(ctype(c), sprintf("rg-%s-%s", [name, e]))
	msg := sprintf("component '%s' uses %s, which the landing zone cost guard denies", [c.name, ctype(c)])
}

raw_allowed(t) if {
	some r in data.opsagent_exceptions.raw_resources
	lower(r.type) == t
}

deny contains msg if {
	some c in components
	not startswith(object.get(c, "module", ""), "br/public:avm/")
	not raw_allowed(ctype(c))
	msg := sprintf("component '%s' needs an Azure Verified Module (br/public:avm/...), got '%v'", [c.name, object.get(c, "module", "")])
}

deny contains msg if {
	some c in components
	some e in comp_envs(c)
	not has_value(object.get(c, "sku", {}), e)
	msg := sprintf("component '%s' has no sku for %s", [c.name, e])
}

# ---------- Cost estimate ----------

cost(c, e) := object.get(object.get(c, "monthly_cost", {}), e, null)

deny contains msg if {
	some c in components
	some e in comp_envs(c)
	v := cost(c, e)
	not is_number(v)
	msg := sprintf("component '%s' has no monthly_cost for %s (use 0 when it is free or scales to zero)", [c.name, e])
}

deny contains msg if {
	some c in components
	some e in env_names
	v := cost(c, e)
	is_number(v)
	v < 0
	msg := sprintf("component '%s' monthly_cost for %s is negative", [c.name, e])
}

estimate[e] := total if {
	some e in env_names
	total := sum([v | some c in components; e in comp_envs(c); v := cost(c, e); is_number(v)])
}

deny contains msg if {
	some e in envs
	est := estimate[e.name]
	is_number(e.budget)
	est > e.budget
	msg := sprintf("%s estimate %v a month is over its budget of %v", [e.name, est, e.budget])
}

# The estimate must follow from the retail price the architect looked up (pricing.<env>):
# unit "hour" (monthly = unit_price x hours, 730 unless the component runs fewer, x quantity),
# "month" (unit_price x quantity) or "consumption" (unit_price x usage, the billed units a
# month after any free grant, so a 0 says "within the free grant" in numbers). The design
# evals showed costs the judge could not trace to a price and a usage; this makes them
# arithmetic the policy checks. The first live run put a 0.0185 an hour database at 0.5 a
# month; this catches that kind of slip.
pricing_units := {"hour", "month", "consumption"}

price(c, e) := object.get(object.get(c, "pricing", {}), e, null)

deny contains msg if {
	some c in components
	some e in comp_envs(c)
	p := price(c, e)
	not valid_price(p)
	msg := sprintf("component '%s' needs pricing.%s: {unit_price: <retail>, unit: hour|month|consumption} from azure_retail_prices (consumption also needs usage: billed units a month after the free grant)", [c.name, e])
}

valid_price(p) if {
	is_object(p)
	p.unit in pricing_units
	is_number(p.unit_price)
	p.unit_price >= 0
	valid_usage(p)
}

valid_usage(p) if p.unit != "consumption"

valid_usage(p) if {
	p.unit == "consumption"
	is_number(p.usage)
	p.usage >= 0
}

expected_cost(p) := (p.unit_price * object.get(p, "hours", 730)) * object.get(p, "quantity", 1) if p.unit == "hour"

expected_cost(p) := p.unit_price * object.get(p, "quantity", 1) if p.unit == "month"

expected_cost(p) := p.unit_price * p.usage if p.unit == "consumption"

deny contains msg if {
	some c in components
	some e in comp_envs(c)
	p := price(c, e)
	valid_price(p)
	want := expected_cost(p)
	v := cost(c, e)
	is_number(v)
	v < want * 0.9
	msg := sprintf(
		"component '%s' %s monthly_cost %v is below its retail price: %v a %s gives %v a month",
		[c.name, e, v, p.unit_price, p.unit, round(want * 100) / 100],
	)
}

# Every metric alert is billed too: the first live build (refdata, 2026-12-19 cost check)
# priced its alerts at 0, and two alerts per environment cost about 1.07 CAD a month
# ("Alerts/Health Metric Monitored"). monthly_cost must cover the component's own price plus
# design.alert_monthly_cost for each alert it lists (alerts are deployed in every environment).
# A warning for now, not a deny: docjobs (6 alerts, budgets 3/2/2) would go over its budget,
# and the budget envelope has no room to raise it. Make it a deny once that is settled.
alert_cost := object.get(object.get(cfg, "design", {}), "alert_monthly_cost", 0)

warn contains msg if {
	alert_cost > 0
	some c in components
	n := count(object.get(c, "alerts", []))
	n > 0
	some e in comp_envs(c)
	p := price(c, e)
	valid_price(p)
	base := expected_cost(p)
	v := cost(c, e)
	is_number(v)
	v >= base * 0.9
	want := base + (n * alert_cost)
	v < want * 0.9
	msg := sprintf(
		"component '%s' %s monthly_cost %v leaves out its %d alert(s) at %v a month each: at least %v",
		[c.name, e, v, n, alert_cost, round(want * 100) / 100],
	)
}

# Fewer than 730 hours a month only for a server that db-schedule really stops: PostgreSQL
# Flexible Server, in dev, with auto_stop (the build tags it autoStop=true). Decided
# 2026-12-10: new workloads keep PostgreSQL in dev only, stopped at night.
stoppable_types := {"microsoft.dbforpostgresql/flexibleservers"}

deny contains msg if {
	some c in components
	some e in comp_envs(c)
	p := price(c, e)
	valid_price(p)
	object.get(p, "hours", 730) < 730
	not stopped_by_schedule(c, e)
	msg := sprintf(
		"component '%s' %s is priced for %v hours, but only a PostgreSQL server in dev with auto_stop: true is stopped (db-schedule)",
		[c.name, e, p.hours],
	)
}

stopped_by_schedule(c, e) if {
	ctype(c) in stoppable_types
	e == "dev"
	object.get(c, "auto_stop", false) == true
}

# ---------- Security and operations ----------

private_only := {lower(t) | some t in cfg.private_only_types}

deny contains msg if {
	some c in components
	not object.get(c, "auth", "") in auth_values
	msg := sprintf("component '%s' auth must be one of %v (no keys or connection strings)", [c.name, auth_values])
}

deny contains msg if {
	some c in components
	ctype(c) in private_only
	object.get(c, "auth", "") == "none"
	msg := sprintf("component '%s' is a data service: auth must be entra or managed-identity", [c.name])
}

# A public data endpoint is fine only where a human already allowed it for every
# environment's resource group (exceptions.yaml public_endpoints); otherwise the design must
# change, or a person adds the exception first.
deny contains msg if {
	some c in components
	ctype(c) in private_only
	object.get(c, "public", false) == true
	some e in comp_envs(c)
	rg := sprintf("rg-%s-%s", [name, e])
	not public_allowed(ctype(c), rg)
	msg := sprintf("component '%s' is a public %s in %s, which exceptions.yaml does not allow", [c.name, ctype(c), rg])
}

public_allowed(t, rg) if {
	some x in data.opsagent_exceptions.public_endpoints
	lower(x.type) == t
	some pattern in x.resource_groups
	glob.match(lower(pattern), [], rg)
}

deny contains msg if {
	some c in components
	object.get(c, "diagnostics", false) != true
	not has_value(c, "no_diagnostics_reason")
	msg := sprintf("component '%s' must send diagnostics to Log Analytics (or give no_diagnostics_reason)", [c.name])
}

deny contains msg if {
	some c in components
	count(object.get(c, "alerts", [])) == 0
	not has_value(c, "no_alerts_reason")
	msg := sprintf("component '%s' needs at least one alert (or give no_alerts_reason)", [c.name])
}

# ---------- Warnings (shown on the design PR, do not block) ----------

warn contains msg if {
	some q in object.get(d, "open_questions", [])
	msg := sprintf("open question: %v", [q])
}

warn contains msg if {
	"prd" in env_names
	not has_value(object.get(d, "requirements", {}), "availability_target")
	msg := "requirements.availability_target is not set for a design with prd"
}

# data/exceptions.yaml: cost_guard lifts a baseline type for named resource groups.
cost_guard_allowed(t, rg) if {
	some x in data.opsagent_exceptions.cost_guard
	lower(x.type) == t
	some pattern in x.resource_groups
	glob.match(lower(pattern), [], rg)
}
