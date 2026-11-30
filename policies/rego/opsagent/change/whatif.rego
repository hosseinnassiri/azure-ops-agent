# Rule set
# title: What-if checks
# description: >
#   Rules on the after-state of an `az deployment ... what-if --no-pretty-print` result:
#   required tags, allowed regions, no public network access, no unlabelled deletes.
# custom:
#   principle: Check the effect of a change, not only its source.
package opsagent.change

import rego.v1

cfg := data.opsagent_config

is_whatif if input.changes

changed contains c if {
	is_whatif
	some c in input.changes
	c.changeType in {"Create", "Modify", "Deploy"}
	c.after
}

rtype(c) := lower(c.after.type)

deny contains msg if {
	some c in changed
	not rtype(c) in {t | some t in cfg.untaggable_types}
	some tag in cfg.required_tags
	not c.after.tags[tag]
	msg := sprintf("%s is missing required tag '%s'", [c.resourceId, tag])
}

deny contains msg if {
	some c in changed
	loc := lower(c.after.location)
	not loc in {lower(l) | some l in cfg.allowed_locations}
	msg := sprintf("%s is in '%s', which is not an allowed region", [c.resourceId, loc])
}

deny contains msg if {
	some c in changed
	rtype(c) in {t | some t in cfg.private_only_types}
	public_access(c.after) != "disabled"
	msg := sprintf("%s must set publicNetworkAccess to Disabled", [c.resourceId])
}

public_access(after) := lower(after.properties.publicNetworkAccess)

public_access(after) := "missing" if not after.properties.publicNetworkAccess

# Deletes need the change to be explicitly labelled allow-delete (passed as data by CI).
deny contains msg if {
	is_whatif
	some c in input.changes
	c.changeType == "Delete"
	not data.opsagent_change_labels["allow-delete"]
	msg := sprintf("%s would be deleted; add the allow-delete label to proceed", [c.resourceId])
}
