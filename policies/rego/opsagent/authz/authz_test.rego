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
	every env in ["sandbox", "dev", "test", "prd"] {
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
	every env in ["dev", "test", "prd"] {
		inp := json.patch(call("open_pull_request", env), [{"op": "replace", "path": "/tool/args", "value": {"paths": ["workloads/pilot/dev.bicepparam"]}}])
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

test_promotion_to_prd_needs_approval if {
	d := authz.decision with input as call("promote", "prd")
	d.allow
	d.requires_approval
	inp := json.patch(call("promote", "prd"), [{"op": "replace", "path": "/context/approved", "value": true}])
	not authz.decision.requires_approval with input as inp
}

test_redeploy_follows_the_environment_gate if {
	every env in ["dev", "test"] {
		d := authz.decision with input as call("redeploy_stack", env)
		d.allow
		not d.requires_approval
	}
	d := authz.decision with input as call("redeploy_stack", "prd")
	d.allow
	d.requires_approval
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
	d := authz.decision with input as pr_call(["workloads/pilot/main.bicep", "workloads/pilot/dev.bicepparam"])
	d.allow
	not d.requires_approval
}

test_pr_may_not_change_policies_or_pipeline if {
	d := authz.decision with input as pr_call(["workloads/pilot/main.bicep", "policies/data/exceptions.yaml", ".github/workflows/deploy-pilot.yml"])
	not d.allow
	d.reasons == [
		"agent pull requests may not change '.github/workflows/deploy-pilot.yml'",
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
	authz.decision.allow with input as exec_call("bicep build workloads/pilot/main.bicep")
}

test_execute_may_not_read_credentials if {
	every cmd in ["cat /run/secrets/azure.pem", "az account get-access-token", "ls ~/.azure/"] {
		d := authz.decision with input as exec_call(cmd)
		not d.allow
	}
}

bicep_mcp_call(tool, path) := json.patch(call(tool, "sandbox"), [{"op": "replace", "path": "/tool/args", "value": {"filePath": path}}])

test_bicep_mcp_tools_allowed if {
	authz.decision.allow with input as call("get_bicep_best_practices", "sandbox")
	authz.decision.allow with input as call("list_avm_metadata", null)
	every p in ["/workspace/workloads/pilot/main.bicep", "workloads/pilot/dev.bicepparam"] {
		d := authz.decision with input as bicep_mcp_call("get_deployment_snapshot", p)
		d.allow
		not d.requires_approval
	}
}

test_bicep_mcp_may_not_read_outside_workspace if {
	every p in ["/run/secrets/azure.pem", "/workspace/../run/secrets/azure.pem", "../x.bicep", "/workspaces/x.bicep"] {
		d := authz.decision with input as bicep_mcp_call("get_file_references", p)
		not d.allow
	}
}

test_bicep_mcp_build_and_decompile_not_allowed if {
	every t in ["build_bicep", "format_bicep_file", "decompile_arm_template_file", "get_extension_resource_type_schema"] {
		not authz.decision.allow with input as call(t, "sandbox")
	}
}

test_design_tools_allowed if {
	every tool in ["design_check", "waf_service_guide", "cloud_architect_design", "azure_retail_prices", "learn_docs_search", "learn_docs_fetch"] {
		d := authz.decision with input as call(tool, "sandbox")
		d.allow
		not d.requires_approval
	}
}

test_azure_mcp_write_tools_not_allowed if {
	d := authz.decision with input as call("azmcp_storage_account_create", "sandbox")
	not d.allow
}

test_design_pr_needs_a_workload_name if {
	ok := json.patch(call("open_design_pull_request", "sandbox"), [{"op": "replace", "path": "/tool/args", "value": {"workload": "shop"}}])
	d := authz.decision with input as ok
	d.allow
	not d.requires_approval
	bad := json.patch(ok, [{"op": "replace", "path": "/tool/args/workload", "value": "../policies"}])
	not authz.decision.allow with input as bad
}

# The GitHub "vend" environment approval is the gate for restore_landing_zone, not the run.
test_restore_landing_zone_allowed_without_run_approval if {
	d := authz.decision with input as call("restore_landing_zone", null)
	d.allow
	not d.requires_approval
}

wakeup(args) := json.patch(call("schedule_wakeup", "dev"), [{"op": "replace", "path": "/tool/args", "value": args}])

test_wakeup_within_limits_is_allowed if {
	d := authz.decision with input as wakeup({"delay_minutes": 30, "reason": "check the deploy"})
	d.allow
	not d.requires_approval
}

test_wakeup_limits_follow_config if {
	authz.decision.allow with input as wakeup({"delay_minutes": 10080, "reason": "r"})
	not authz.decision.allow with input as wakeup({"delay_minutes": 10081, "reason": "r"})
	not authz.decision.allow with input as wakeup({"delay_minutes": 0, "reason": "r"})
	not authz.decision.allow with input as wakeup({"delay_minutes": -5, "reason": "r"})
	d := authz.decision with input as wakeup({"delay_minutes": 5, "reason": "r"}) with data.opsagent_config.wakeups.max_delay_minutes as 4
	not d.allow
	d.reasons == ["schedule_wakeup delay must be 1 to 4 minutes"]
}

test_wakeup_delay_must_be_a_number if {
	not authz.decision.allow with input as wakeup({"delay_minutes": "30", "reason": "r"})
	not authz.decision.allow with input as wakeup({"reason": "r"})
}

test_wakeup_needs_a_short_reason if {
	not authz.decision.allow with input as wakeup({"delay_minutes": 30, "reason": ""})
	not authz.decision.allow with input as wakeup({"delay_minutes": 30, "reason": "   "})
	not authz.decision.allow with input as wakeup({"delay_minutes": 30})
	not authz.decision.allow with input as wakeup({"delay_minutes": 30, "reason": concat("", ["x" | some _ in numbers.range(1, 501)])})
	authz.decision.allow with input as wakeup({"delay_minutes": 30, "reason": concat("", ["x" | some _ in numbers.range(1, 500)])})
}

issue_rule := "execute may not change GitHub issues; findings close when the scan stops finding them"

test_shell_may_not_change_issues if {
	every cmd in [
		"gh issue close 41",
		"gh  issue   edit 41 --add-label x",
		"GH ISSUE REOPEN 3",
		"gh api repos/o/r/issues/41 -X PATCH -f state=closed",
		"gh label create goal",
	] {
		d := authz.decision with input as exec_call(cmd)
		not d.allow
		issue_rule in d.reasons
	}
}

test_ordinary_shell_commands_are_not_caught_by_the_issue_rule if {
	d := authz.decision with input as exec_call("ls /workspace && git status")
	d.allow
}
