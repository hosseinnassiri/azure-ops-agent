# Rule set
# title: Agent tool authorization
# description: >
#   Decides, for each tool call, whether the agent may run it (FR-21). Input shape is in
#   the POC spec: run, tool, target, context. Default deny for unknown tools.
# custom:
#   principle: Permissions live in policy, not in the prompt.
package opsagent.authz

import rego.v1

read_only_tools := {
	"graph_query", "impact_of", "similar_episodes", "resource_graph_query", "log_query", "health_state",
	"bicep_validate", "whatif", "read_file", "ls", "glob", "grep", "write_todos", "task",
}

# Bicep MCP server in the run's sandbox (opsagent_tools.bicep_mcp): guidance, AVM catalog,
# schemas, file references and deployment snapshot. All read-only.
bicep_mcp_tools := {
	"get_bicep_best_practices", "list_avm_metadata", "list_azure_resource_types",
	"get_azure_resource_type_schema", "get_file_references", "get_deployment_snapshot",
}

# Design runs (M6): the design policy check, and read-only guidance from the Azure MCP Server
# (WAF service guides, Cloud Architect, retail prices; none reads the subscription) and the
# Microsoft Learn docs.
design_tools := {
	"design_check", "waf_service_guide", "cloud_architect_design", "azure_retail_prices",
	"learn_docs_search", "learn_docs_fetch",
}

# Writes inside the agent's own scratch filesystem or the code sandbox (execute is deepagents'
# shell tool, which runs in the run's Docker sandbox; sandbox_exec is its name in the spec).
workspace_tools := {"write_file", "edit_file", "execute", "sandbox_exec"}

# GitHub writes; real environments change only after merge, through the pipeline.
# open_design_pull_request opens a design PR that is never auto-merged (merge = sign-off).
github_tools := {"open_pull_request", "open_design_pull_request", "upsert_issue"}

# Moves a merged change to the next environment (FR-14, FR-16), or redeploys main to one
# environment to restore drift (redeploy_stack, M5 fix runs). Both follow the environment gate.
promotion_tools := {"promote", "redeploy_stack"}

# Re-runs vending for one workload to restore what its landing zone stack owns (resource group
# tags, identities, roles; M5 fix runs). Allowed here: deploy-vending itself waits for one
# approval on the GitHub "vend" environment, and it deploys main, never the agent's edits.
vending_tools := {"restore_landing_zone"}

# The agent asks to be woken on its own conversation (M10). The wakeup is a read-only run;
# the delay and the reason are bounded below, and the tool limits how many may be pending.
wakeup_tools := {"schedule_wakeup"}

# Always pause for a human, whatever the environment.
approval_tools := {"delete_resource", "delete_stack"}

known_tools := ((((((((read_only_tools | bicep_mcp_tools) | design_tools) | workspace_tools) | github_tools) | promotion_tools) | vending_tools) | approval_tools) | wakeup_tools) | {"sandbox_deploy"}

env := input.target.environment

writable_envs := {e | some e in data.opsagent_config.agent_writable_environments}

default decision := {"allow": false, "reasons": ["no rule allowed this call"], "requires_approval": false}

decision := {"allow": count(denies) == 0, "reasons": reasons, "requires_approval": requires_approval}

reasons := sort([m | some m in denies]) if count(denies) > 0

reasons := [] if count(denies) == 0

denies contains msg if {
	not input.tool.name in known_tools
	msg := sprintf("tool '%s' is not on the allow list", [input.tool.name])
}

denies contains "sandbox_deploy may only target the sandbox" if {
	input.tool.name == "sandbox_deploy"
	not env in writable_envs
}

denies contains "token budget for this run is spent" if {
	# null (no budget) is truthy in Rego and sorts below numbers, so check the type.
	is_number(input.context.token_budget)
	input.context.tokens_used >= input.context.token_budget
}

denies contains msg if {
	input.tool.name == "schedule_wakeup"
	not wakeup_delay_ok(object.get(input.tool.args, "delay_minutes", 0))
	msg := sprintf("schedule_wakeup delay must be 1 to %d minutes", [data.opsagent_config.wakeups.max_delay_minutes])
}

denies contains "schedule_wakeup needs a reason of 1 to 500 characters" if {
	input.tool.name == "schedule_wakeup"
	not wakeup_reason_ok(object.get(input.tool.args, "reason", ""))
}

wakeup_delay_ok(d) if {
	is_number(d)
	d >= 1
	d <= data.opsagent_config.wakeups.max_delay_minutes
}

wakeup_reason_ok(r) if {
	is_string(r)
	count(trim_space(r)) >= 1
	count(r) <= 500
}

# The sandbox holds the agent's own Azure certificate; no command may read it.
denies contains "execute may not read the sandbox's credentials" if {
	input.tool.name in {"execute", "sandbox_exec"}
	cmd := lower(object.get(input.tool.args, "command", ""))
	some needle in {"/run/secrets", "azure.pem", ".azure/", "msal_token_cache", "get-access-token"}
	contains(cmd, needle)
}

# Goals (M10): a finding issue closes when a later scan no longer finds the problem, or when
# a person closes it. The agent may not close, edit, label or comment on issues from the
# sandbox shell to make a goal's number look better.
denies contains "execute may not change GitHub issues; findings close when the scan stops finding them" if {
	input.tool.name in {"execute", "sandbox_exec"}
	cmd := lower(object.get(input.tool.args, "command", ""))
	some pattern in {`gh\s+issue\s+(close|edit|reopen|delete|transfer|lock|unlock|pin|unpin)`, `gh\s+api\b.*\bissues`, `gh\s+label\b`}
	regex.match(pattern, cmd)
}

# Bicep MCP tools read files in the sandbox too: only the run's worktree, never the
# certificate or anything else in the container. Relative paths are taken from /workspace.
denies contains "Bicep MCP tools may only read files under /workspace" if {
	input.tool.name in bicep_mcp_tools
	path := object.get(input.tool.args, "filePath", "")
	path != ""
	not workspace_file(path)
}

workspace_file(p) if {
	not contains(p, "..")
	startswith(p, "/workspace/")
}

workspace_file(p) if {
	not contains(p, "..")
	not startswith(p, "/")
}

# Agent pull requests change workload code only (FR-11): never policies, the pipeline, the
# agent's own prompts and tools, or bootstrap and governance.
pr_paths := object.get(input.tool.args, "paths", [])

denies contains "open_pull_request must list the changed paths" if {
	input.tool.name == "open_pull_request"
	count(pr_paths) == 0
}

denies contains msg if {
	input.tool.name == "open_pull_request"
	some p in pr_paths
	not agent_may_change(p)
	msg := sprintf("agent pull requests may not change '%s'", [p])
}

agent_may_change(p) if {
	not contains(p, "..")
	some prefix in data.opsagent_config.agent_pr_paths
	startswith(lower(p), prefix)
}

# A design PR holds only the design of one workload (the tool checks the files too).
denies contains msg if {
	input.tool.name == "open_design_pull_request"
	not regex.match(`^[a-z][a-z0-9]{1,7}$`, object.get(input.tool.args, "workload", ""))
	msg := sprintf("'%v' is not a workload name", [object.get(input.tool.args, "workload", "")])
}

gate := data.opsagent_config.environment_gates[env]

denies contains msg if {
	input.tool.name in promotion_tools
	not gate
	msg := sprintf("environment '%s' has no promotion gate in config", [env])
}

requires_approval if {
	input.tool.name in approval_tools
	not input.context.approved
}

requires_approval if {
	input.tool.name in promotion_tools
	gate == "approval"
	not input.context.approved
}

default requires_approval := false
