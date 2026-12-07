# Rule set
# title: Feedback loop findings
# description: >
#   Turns one environment's nightly scan into findings (FR-17, FR-18): what-if changes
#   against the environment's stack (drift) and Azure Policy states that are not compliant.
#   Filters what-if noise and decides which findings the agent may fix on its own.
#   Input: workload, environment, changes (what-if changes with their effective property
#   paths, flattened by opsagent_tools.feedback), policy_states.
# custom:
#   principle: Which findings the agent fixes without asking is policy, not prompt.
package opsagent.feedback

import rego.v1

cfg := data.opsagent_config.feedback_loop

env := input.environment

# ---------- drift: what-if of main against the environment ----------

# Changes that say nothing about drift: no change, and resources the template does not
# manage (what-if shows them as Ignore in incremental mode).
quiet_change_types := {"NoChange", "Ignore"}

drift contains f if {
	some c in input.changes
	c.changeType == "Modify"
	paths := [p | some p in c.properties; not noise(c, p)]
	count(paths) > 0
	f := object.union(
		finding("drift", "modified", c.resourceId, rtype(c), sort(paths)),
		{"security": security_drift(c, paths)},
	)
}

# A resource the template declares is gone (deleted by hand, or a failed deploy).
drift contains f if {
	some c in input.changes
	c.changeType == "Create"
	f := finding("drift", "missing", c.resourceId, rtype(c), [])
}

# what-if cannot tell (Unsupported: unevaluated expressions, limits) or would redeploy
# without a diff (Deploy): a person looks.
drift contains f if {
	some c in input.changes
	c.changeType in {"Unsupported", "Deploy", "Delete"}
	f := finding("drift", "unknown", c.resourceId, rtype(c), [])
}

rtype(c) := lower(c.resourceType) if c.resourceType

rtype(c) := lower(concat("/", [parts[6], parts[7]])) if {
	not c.resourceType
	parts := split(c.resourceId, "/")
	count(parts) > 7
}

rtype(c) := "unknown" if {
	not c.resourceType
	count(split(c.resourceId, "/")) <= 7
}

# Property paths what-if reports that are not drift: values the platform sets or echoes
# back differently. Tune the list in data/config.yaml from real scans. The type is "*" or an
# exact lower-case type; the path is a glob with "." between segments.
noise(c, p) if {
	some n in cfg.noise_properties
	type_matches(lower(n.type), rtype(c))
	glob.match(n.path, ["."], p)
}

type_matches("*", _)

# Drift that weakens security (WAF Security pillar): a property on the security list in
# data/config.yaml changed outside the pipeline. The fix run must restore main for these;
# keeping the live value takes a person's own pull request (and an exception if needed).
security_drift(c, paths) if {
	some p in paths
	some s in cfg.security_properties
	type_matches(lower(s.type), rtype(c))
	glob.match(s.path, ["."], p)
}

default security_drift(_, _) := false

type_matches(t, t) if t != "*"

# ---------- compliance: Azure Policy states ----------

compliance contains f if {
	some s in input.policy_states
	lower(s.complianceState) == "noncompliant"
	not lower(s.policyDefinitionName) in {lower(d) | some d in cfg.ignored_policy_definitions}
	f := object.union(
		finding("compliance", "noncompliant", s.resourceId, lower(s.resourceType), []),
		{"policy": {
			"assignment": s.policyAssignmentName,
			"definition": s.policyDefinitionName,
			"effect": object.get(s, "policyDefinitionAction", ""),
		}},
	)
}

# ---------- output ----------

findings := drift | compliance

finding(kind, class, resource_id, resource_type, properties) := {
	"kind": kind,
	"class": class,
	"workload": input.workload,
	"environment": env,
	"resource_id": resource_id,
	"resource_type": resource_type,
	"properties": properties,
	"auto_fix": auto_fix(kind, class),
}

# The agent starts a fix run on its own only in these environments and for these classes;
# every other finding stays an issue for a person (comment /fix, or `opsagent fix <n>`).
auto_fix(kind, class) if {
	env in {e | some e in cfg.auto_fix_environments}
	class in {c | some c in cfg.auto_fix_classes[kind]}
}

default auto_fix(_, _) := false
