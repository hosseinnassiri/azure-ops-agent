package opsagent.authz_test

import rego.v1

import data.opsagent.authz

call(tool, env) := {
	"run": {"id": "r1", "trigger": "chat", "requester": "u@example.com"},
	"tool": {"name": tool, "args": {}},
	"target": {"scope": "/subscriptions/s", "environment": env},
	"context": {"approved": false, "tokens_used": 0},
}

test_read_tool_allowed_everywhere if {
	every env in ["sandbox", "dev", "test", "prod"] {
		authz.decision.allow with input as call("graph_query", env)
	}
}

test_unknown_tool_denied if {
	d := authz.decision with input as call("az_cli_anything", "dev")
	not d.allow
	d.reasons == ["tool 'az_cli_anything' is not on the allow list"]
}

test_sandbox_deploy_only_in_sandbox if {
	authz.decision.allow with input as call("sandbox_deploy", "sandbox")
	d := authz.decision with input as call("sandbox_deploy", "dev")
	not d.allow
}

test_pr_to_dev_needs_approval if {
	d := authz.decision with input as call("open_pull_request", "dev")
	d.allow
	d.requires_approval
}

test_approved_pr_runs if {
	inp := json.patch(call("open_pull_request", "dev"), [{"op": "replace", "path": "/context/approved", "value": true}])
	d := authz.decision with input as inp
	d.allow
	not d.requires_approval
}

test_pr_to_test_and_prod_blocked_in_poc if {
	every env in ["test", "prod"] {
		not authz.decision.allow with input as call("open_pull_request", env)
	}
}

test_token_budget_enforced if {
	inp := json.patch(call("graph_query", "dev"), [{"op": "replace", "path": "/context", "value": {"tokens_used": 300000, "token_budget": 300000}}])
	d := authz.decision with input as inp
	not d.allow
	d.reasons == ["token budget for this run is spent"]
}
