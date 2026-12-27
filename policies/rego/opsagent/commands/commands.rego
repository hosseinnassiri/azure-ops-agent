# Rule set
# title: Commands from people
# description: >
#   Decides whether a person may give the agent a command in an issue or PR comment
#   (M10 slice 3). Input: actor (GitHub login), command (without the slash) and, for approve
#   and reject, the environment of the pending approval. Roles come from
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

# /approve and /reject answer a parked approval. They are not in role_commands: they need
# approval rights for the environment the approval is for (`approves` in people.yaml; an owner
# may approve every environment), and the environment has to be known.
approval_commands := {"approve", "reject"}

approver_envs contains env if {
	"owner" in actor_roles
	some env in {"dev", "test", "prd"}
}

approver_envs contains env if {
	some login, person in data.opsagent_people.people
	lower(login) == lower(input.actor)
	some env in person.approves
}

default allow := false

allow if {
	some role in actor_roles
	input.command in role_commands[role]
}

allow if {
	input.command in approval_commands
	input.environment in approver_envs
}

reasons contains msg if {
	not allow
	not input.command in approval_commands
	count(actor_roles) == 0
	msg := sprintf("%s has no role in people.yaml", [input.actor])
}

reasons contains msg if {
	not allow
	input.command in approval_commands
	msg := sprintf("%s may not /%s an approval for %v (approves: %s)", [input.actor, input.command, object.get(input, "environment", "an unknown environment"), concat(", ", sort([e | some e in approver_envs]))])
}

reasons contains msg if {
	not allow
	not input.command in approval_commands
	count(actor_roles) > 0
	msg := sprintf("%s may not use /%s (roles: %s)", [input.actor, input.command, concat(", ", sort([r | some r in actor_roles]))])
}

decision := {"allow": allow, "reasons": sort([r | some r in reasons])}
