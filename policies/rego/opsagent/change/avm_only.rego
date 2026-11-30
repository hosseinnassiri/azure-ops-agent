# Rule set
# title: AVM modules only
# description: >
#   Every resource must come from an Azure Verified Module. A raw resource is allowed only
#   with an entry in data/exceptions.yaml. Input is the ARM JSON from `bicep build`.
# custom:
#   principle: Use tested, versioned building blocks so reviews focus on intent, not syntax.
package opsagent.change

import rego.v1

# AVM modules embed a telemetry deployment named "46d3xbcp.<res|ptn|utl>.<module>...",
# either inline or through a variable.
avm_marker := "46d3xbcp."

is_template(t) if {
	is_object(t)
	t["$schema"]
	t.resources
}

is_avm_template(t) if {
	some r in t.resources
	r.type == "Microsoft.Resources/deployments"
	contains(r.name, avm_marker)
}

# Some modules keep the telemetry prefix in a variable (e.g. telemetryIdPrefix).
is_avm_template(t) if {
	some v in t.variables
	is_string(v)
	startswith(v, avm_marker)
}

# Paths (in the input document) of every template, including nested module templates.
template_paths contains path if {
	walk(input, [path, value])
	is_template(value)
}

avm_paths contains path if {
	some path in template_paths
	is_avm_template(object.get(input, path, {}))
}

# A template is "inside AVM" when it, or any template above it, is an AVM module.
inside_avm(path) if {
	some a in avm_paths
	count(a) <= count(path)
	array.slice(path, 0, count(a)) == a
}

raw_resources contains r if {
	some path in template_paths
	not inside_avm(path)
	t := object.get(input, path, {})
	some r in t.resources
	r.type != "Microsoft.Resources/deployments"
	not r.existing
}

excepted(r) if {
	some e in data.opsagent_exceptions.raw_resources
	lower(e.type) == lower(r.type)
}

deny contains msg if {
	is_template(input)
	some r in raw_resources
	not excepted(r)
	msg := sprintf("raw resource %s is not from an AVM module and has no exception", [r.type])
}
