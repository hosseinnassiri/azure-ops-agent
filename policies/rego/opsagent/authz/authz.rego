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
	"graph_query", "impact_of", "similar_episodes", "resource_graph_query", "log_query",
	"bicep_validate", "whatif", "read_file", "ls", "glob", "grep", "write_todos", "task",
}

# Writes inside the agent's own scratch filesystem or the code sandbox.
workspace_tools := {"write_file", "edit_file", "sandbox_exec"}

# GitHub writes; real environments change only after merge, through the pipeline.
github_tools := {"open_pull_request", "upsert_issue"}

approval_tools := {"open_pull_request", "delete_resource", "delete_stack", "new_subscription"}

known_tools := ((read_only_tools | workspace_tools) | github_tools) | {"sandbox_deploy"}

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
	input.context.token_budget
	input.context.tokens_used >= input.context.token_budget
}

denies contains "pull requests to prod are blocked in the POC" if {
	input.tool.name == "open_pull_request"
	env == "prod"
}

denies contains "pull requests to test are blocked in the POC" if {
	input.tool.name == "open_pull_request"
	env == "test"
}

requires_approval if {
	input.tool.name in approval_tools
	not input.context.approved
}

default requires_approval := false
