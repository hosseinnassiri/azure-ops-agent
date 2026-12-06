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

test_pull_requests_run_without_approval if {
	every env in ["dev", "test", "prod"] {
		d := authz.decision with input as call("open_pull_request", env)
		d.allow
		not d.requires_approval
	}
}

test_promotion_to_dev_and_test_is_automatic if {
	every env in ["dev", "test"] {
		d := authz.decision with input as call("promote", env)
		d.allow
		not d.requires_approval
	}
}

test_promotion_to_prod_needs_approval if {
	d := authz.decision with input as call("promote", "prod")
	d.allow
	d.requires_approval
	inp := json.patch(call("promote", "prod"), [{"op": "replace", "path": "/context/approved", "value": true}])
	not authz.decision.requires_approval with input as inp
}

test_promotion_to_unknown_environment_denied if {
	d := authz.decision with input as call("promote", "staging")
	not d.allow
	d.reasons == ["environment 'staging' has no promotion gate in config"]
}

test_deletes_always_need_approval if {
	every env in ["sandbox", "dev"] {
		d := authz.decision with input as call("delete_stack", env)
		d.allow
		d.requires_approval
	}
}

test_token_budget_enforced if {
	inp := json.patch(call("graph_query", "dev"), [{"op": "replace", "path": "/context", "value": {"tokens_used": 300000, "token_budget": 300000}}])
	d := authz.decision with input as inp
	not d.allow
	d.reasons == ["token budget for this run is spent"]
}

test_null_token_budget_means_no_budget if {
	inp := json.patch(call("graph_query", "dev"), [{"op": "replace", "path": "/context", "value": {"tokens_used": 0, "token_budget": null}}])
	d := authz.decision with input as inp
	d.allow
}
