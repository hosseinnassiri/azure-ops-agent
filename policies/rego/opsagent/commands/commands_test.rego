package opsagent.commands_test

import rego.v1

import data.opsagent.commands

people := {"people": {
	"Boss": {"roles": ["owner"]},
	"dev": {"roles": ["requester"]},
	"reader": {"roles": ["viewer"]},
}}

test_owner_may_pause if {
	commands.allow with input as {"actor": "boss", "command": "pause"} with data.opsagent_people as people
}

test_login_case_does_not_matter if {
	commands.allow with input as {"actor": "BOSS", "command": "fix"} with data.opsagent_people as people
}

test_requester_may_fix_but_not_pause if {
	commands.allow with input as {"actor": "dev", "command": "fix"} with data.opsagent_people as people
	not commands.allow with input as {"actor": "dev", "command": "pause"} with data.opsagent_people as people
}

test_viewer_may_only_explain if {
	commands.allow with input as {"actor": "reader", "command": "explain"} with data.opsagent_people as people
	not commands.allow with input as {"actor": "reader", "command": "fix"} with data.opsagent_people as people
}

test_unknown_login_is_refused_with_a_reason if {
	d := commands.decision with input as {"actor": "stranger", "command": "fix"} with data.opsagent_people as people
	d.allow == false
	d.reasons == ["stranger has no role in people.yaml"]
}

test_unknown_command_is_refused_for_everyone if {
	not commands.allow with input as {"actor": "boss", "command": "format-disk"} with data.opsagent_people as people
}

test_role_without_commands_grants_nothing if {
	not commands.allow with input as {"actor": "x", "command": "explain"} with data.opsagent_people as {"people": {"x": {"roles": ["intern"]}}}
}

approvers := {"people": {
	"boss": {"roles": ["owner"]},
	"lead": {"roles": ["requester"], "approves": ["test"]},
	"dev": {"roles": ["requester"]},
}}

test_owner_approves_every_environment if {
	commands.allow with input as {"actor": "boss", "command": "approve", "environment": "prd"} with data.opsagent_people as approvers
	commands.allow with input as {"actor": "boss", "command": "reject", "environment": "dev"} with data.opsagent_people as approvers
}

test_approver_only_for_the_listed_environment if {
	commands.allow with input as {"actor": "lead", "command": "approve", "environment": "test"} with data.opsagent_people as approvers
	not commands.allow with input as {"actor": "lead", "command": "approve", "environment": "prd"} with data.opsagent_people as approvers
}

test_requester_without_approves_cannot_approve if {
	not commands.allow with input as {"actor": "dev", "command": "approve", "environment": "dev"} with data.opsagent_people as approvers
}

test_approval_without_a_known_environment_is_refused if {
	not commands.allow with input as {"actor": "boss", "command": "approve"} with data.opsagent_people as approvers
	not commands.allow with input as {"actor": "boss", "command": "approve", "environment": null} with data.opsagent_people as approvers
}

test_refused_approval_says_which_environment if {
	d := commands.decision with input as {"actor": "lead", "command": "approve", "environment": "prd"} with data.opsagent_people as approvers
	d.allow == false
	count(d.reasons) == 1
	contains(d.reasons[0], "prd")
}
