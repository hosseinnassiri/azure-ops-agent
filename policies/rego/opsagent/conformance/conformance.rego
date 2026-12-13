# Rule set
# title: Design conformance
# description: >
#   Checks that what is built follows the approved design, workloads/<name>/design/design.yaml
#   (M6 slice 2). The landing zone request has the design's environments, budgets and app
#   roles; every environment in the design has a parameter file; and each environment's
#   deployment snapshot (bicep snapshot) has exactly the resource types the design lists for
#   it, with the same SKUs, and the autoStop tag on components with auto_stop. Each
#   environment also has the workload's Azure Monitor health model (M7). Supporting
#   resources (diagnostic settings, alert rules, role assignments, locks, child resources) are
#   not components. Input: {"workload", "design", "landing_zone", "template",
#   "param_envs", "builds": {"<env>": {"resources": [...], "unexpanded": [...], "error"}}}.
# custom:
#   principle: >
#     A human approves the design once; after that the build has to match it. A change that
#     departs from the design updates the design in the same pull request, so the design
#     stays the truth about the workload.
package opsagent.conformance

import rego.v1

d := object.get(input, "design", {})

name := object.get(input, "workload", "")

design_envs := {e.name | some e in object.get(d, "environments", [])}

budget_of(envs, n) := b if {
	some e in envs
	e.name == n
	b := object.get(e, "budget", null)
}

components := object.get(d, "components", [])

ctype(c) := lower(object.get(c, "type", ""))

comp_envs(c) := {e | some e in c.environments} if is_array(c.environments)

else := design_envs

# Types that support a component rather than being one: they come with the AVM modules'
# diagnosticSettings, roleAssignments and lock parameters, or are the alerts the design
# lists in words.
supporting_types := {
	"microsoft.insights/diagnosticsettings",
	"microsoft.insights/metricalerts",
	"microsoft.insights/scheduledqueryrules",
	"microsoft.insights/activitylogalerts",
	"microsoft.insights/actiongroups",
	"microsoft.authorization/roleassignments",
	"microsoft.authorization/locks",
	"microsoft.resources/deployments",
	# The workload's health model (M7) watches the components; it is not one of them.
	"microsoft.cloudhealth/healthmodels",
}

# A top-level type (microsoft.<provider>/<type>), not a child such as .../firewallrules.
component_type(t) if {
	count(split(t, "/")) == 2
	not t in supporting_types
}

# ---------- Landing zone ----------

lz := input.landing_zone

lz_envs := object.get(lz, "environments", [])

lz_env_names := {e.name | some e in lz_envs}

deny contains msg if {
	lz
	some e in design_envs
	not e in lz_env_names
	msg := sprintf("the design has environment '%s', the landing zone request does not", [e])
}

deny contains msg if {
	lz
	some e in lz_env_names
	not e in design_envs
	msg := sprintf("the landing zone request has environment '%s', the design does not", [e])
}

deny contains msg if {
	lz
	some e in design_envs
	e in lz_env_names
	want := budget_of(object.get(d, "environments", []), e)
	got := budget_of(lz_envs, e)
	want != got
	msg := sprintf("%s budget is %v in the landing zone request, %v in the design", [e, got, want])
}

deny contains msg if {
	lz
	want := {r | some r in object.get(d, "app_roles", [])}
	got := {r | some r in object.get(lz, "appRoles", [])}
	want != got
	msg := sprintf("landing zone app roles %v differ from the design's %v", [sort(got), sort(want)])
}

# ---------- Parameter files ----------

param_envs := {e | some e in object.get(input, "param_envs", [])}

deny contains msg if {
	input.template
	some e in design_envs
	not e in param_envs
	msg := sprintf("the design has environment '%s', but workloads/%s/%s.bicepparam does not exist", [e, name, e])
}

deny contains msg if {
	input.template
	some e in param_envs
	not e in design_envs
	msg := sprintf("workloads/%s/%s.bicepparam is for an environment the design does not have", [name, e])
}

# ---------- Resources per environment ----------

builds := object.get(input, "builds", {})

deny contains msg if {
	some e, b in builds
	b.error
	msg := sprintf("%s: the deployment snapshot failed: %v", [e, b.error])
}

unexpanded(e) := {t | some x in object.get(builds[e], "unexpanded", []); t := lower(x); component_type(t)}

built_types(e) := {lower(r.type) | some r in builds[e].resources; component_type(lower(r.type))} | unexpanded(e)

designed_types(e) := {ctype(c) | some c in components; e in comp_envs(c)}

checked(e) if {
	builds[e]
	not builds[e].error
	e in design_envs
}

deny contains msg if {
	some e, _ in builds
	checked(e)
	some t in designed_types(e)
	not t in built_types(e)
	msg := sprintf("%s: the design lists %s, the Bicep does not deploy one", [e, t])
}

deny contains msg if {
	some e, _ in builds
	checked(e)
	some t in built_types(e)
	not t in designed_types(e)
	msg := sprintf("%s: the Bicep deploys %s, which the design does not list (update the design in the same pull request)", [e, t])
}

design_skus(e, t) := {lower(s) |
	some c in components
	ctype(c) == t
	e in comp_envs(c)
	s := object.get(object.get(c, "sku", {}), e, "")
}

# Only where the snapshot shows a SKU name (sku.name or properties.sku.name); Container Apps,
# for example, have none.
deny contains msg if {
	some e, _ in builds
	checked(e)
	some r in builds[e].resources
	t := lower(r.type)
	component_type(t)
	t in designed_types(e)
	s := object.get(r, "sku", null)
	is_string(s)
	not lower(s) in design_skus(e, t)
	msg := sprintf("%s: %s '%s' has SKU %s, the design says %v", [e, t, r.name, s, sort(design_skus(e, t))])
}

auto_stop(c, e) if {
	object.get(c, "auto_stop", false) == true
	e == "dev"
	e in comp_envs(c)
}

deny contains msg if {
	some e, _ in builds
	checked(e)
	some c in components
	auto_stop(c, e)
	some r in builds[e].resources
	lower(r.type) == ctype(c)
	object.get(object.get(r, "tags", {}), "autoStop", "") != "true"
	msg := sprintf("%s: %s '%s' needs the tag autoStop: 'true' (component '%s' has auto_stop, db-schedule stops it at night)", [e, ctype(c), r.name, c.name])
}

warn contains msg if {
	some e, _ in builds
	checked(e)
	some t in unexpanded(e)
	msg := sprintf("%s: %s is in a module the snapshot could not expand (a loop over a value known only at deploy time); its type is checked, its SKU and tags are not", [e, lower(t)])
}

warn contains msg if {
	some e, _ in builds
	not e in design_envs
	msg := sprintf("%s: not checked, the design has no such environment", [e])
}

# Every built environment has a health model (M7): the agent reads one state per workload
# instead of single alerts. A parameter file that turns it off (healthModelEnabled = false,
# for example until vending has created id-<workload>-<env>-health) makes it a warning.
has_health_model(e) if {
	some r in builds[e].resources
	lower(r.type) == "microsoft.cloudhealth/healthmodels"
}

has_health_model(e) if "microsoft.cloudhealth/healthmodels" in {lower(t) | some t in object.get(builds[e], "unexpanded", [])}

deny contains msg if {
	some e, _ in builds
	checked(e)
	not has_health_model(e)
	not object.get(builds[e], "health_model_off", false)
	msg := sprintf("%s: no health model; add infra/modules/health-model.bicep (hm-%s-%s, one entity per component, the component alerts as metric signals; see build-from-design)", [e, name, e])
}

warn contains msg if {
	some e, _ in builds
	checked(e)
	not has_health_model(e)
	object.get(builds[e], "health_model_off", false)
	msg := sprintf("%s: the health model is turned off (healthModelEnabled = false in %s.bicepparam)", [e, e])
}

# Health model signal budget (M7): metric signals are billed per month (Resource Health
# signals are free), log and Prometheus signals cost more and are not used in the POC.
max_metric_signals := object.get(data.opsagent_config, "health_model_max_metric_signals", 4)

metric_signals(e) := sum([n |
	some r in builds[e].resources
	lower(r.type) == "microsoft.cloudhealth/healthmodels/entities"
	n := object.get(object.get(r, "signals", {}), "metric", 0)
])

deny contains msg if {
	some e, _ in builds
	checked(e)
	metric_signals(e) > max_metric_signals
	msg := sprintf("%s: the health model has %d metric signals, more than the %d allowed (health_model_max_metric_signals); keep Resource Health and the few metrics that change a decision", [e, metric_signals(e), max_metric_signals])
}

deny contains msg if {
	some e, _ in builds
	checked(e)
	some r in builds[e].resources
	lower(r.type) == "microsoft.cloudhealth/healthmodels/entities"
	some g in object.get(object.get(r, "signals", {}), "other", [])
	msg := sprintf("%s: health model entity %s uses %s signals; only Resource Health and metric signals are allowed in the POC", [e, r.name, g])
}
