# Rule set
# title: Commands from people
# description: >
#   Decides whether a person may give the agent a command in an issue or PR comment
#   (M10 slice 3). Input: actor (GitHub login), command (without the slash). Roles come from
#   policies/data/people.yaml. Default deny: an unknown login or command is refused.
# custom:
#   principle: Who may ask for what is policy data, not something the agent decides.
package opsagent.commands

import rego.v1

# Commands each role may give. A role that is not listed here grants nothing.
role_commands := {
	"owner": {"fix", "explain", "stop", "pause", "resume"},
	"requester": {"fix", "explain", "stop"},
	"viewer": {"explain"},
}

actor_roles contains role if {
	some login, person in data.opsagent_people.people
	lower(login) == lower(input.actor)
	some role in person.roles
}

default allow := false

allow if {
	some role in actor_roles
	input.command in role_commands[role]
}

reasons contains msg if {
	not allow
	count(actor_roles) == 0
	msg := sprintf("%s has no role in people.yaml", [input.actor])
}

reasons contains msg if {
	not allow
	count(actor_roles) > 0
	msg := sprintf("%s may not use /%s (roles: %s)", [input.actor, input.command, concat(", ", sort([r | some r in actor_roles]))])
}

decision := {"allow": allow, "reasons": sort([r | some r in reasons])}
