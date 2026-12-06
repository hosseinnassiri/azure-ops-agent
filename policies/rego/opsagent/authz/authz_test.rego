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
		inp := json.patch(call("open_pull_request", env), [{"op": "replace", "path": "/tool/args", "value": {"paths": ["workloads/refapi/dev.bicepparam"]}}])
		d := authz.decision with input as inp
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

pr_call(paths) := json.patch(call("open_pull_request", "dev"), [{"op": "replace", "path": "/tool/args", "value": {"paths": paths}}])

test_pr_on_workload_code_allowed if {
	d := authz.decision with input as pr_call(["workloads/refapi/main.bicep", "workloads/refapi/dev.bicepparam"])
	d.allow
	not d.requires_approval
}

test_pr_may_not_change_policies_or_pipeline if {
	d := authz.decision with input as pr_call(["workloads/refapi/main.bicep", "policies/data/exceptions.yaml", ".github/workflows/deploy-refapi.yml"])
	not d.allow
	d.reasons == [
		"agent pull requests may not change '.github/workflows/deploy-refapi.yml'",
		"agent pull requests may not change 'policies/data/exceptions.yaml'",
	]
}

test_pr_path_traversal_denied if {
	d := authz.decision with input as pr_call(["workloads/../policies/rego/x.rego"])
	not d.allow
}

test_pr_needs_paths if {
	d := authz.decision with input as pr_call([])
	not d.allow
	d.reasons == ["open_pull_request must list the changed paths"]
}

exec_call(cmd) := json.patch(call("execute", "sandbox"), [{"op": "replace", "path": "/tool/args", "value": {"command": cmd}}])

test_execute_allowed_in_sandbox if {
	authz.decision.allow with input as exec_call("bicep build workloads/refapi/main.bicep")
}

test_execute_may_not_read_credentials if {
	every cmd in ["cat /run/secrets/azure.pem", "az account get-access-token", "ls ~/.azure/"] {
		d := authz.decision with input as exec_call(cmd)
		not d.allow
	}
}
