---
name: agent-scenario
description: Add or update an offline harness scenario when changing Ops Agent behaviour (prompts, subagents, tools, middleware, authz policy) in azure-ops-agent.
---

# Add a harness scenario for an agent change

Any change to `agent-config/prompts/`, `agent-config/subagents/`, tool wiring in
`packages/agent` or `packages/tools`, middleware, or `policies/rego/opsagent/authz` needs a
scenario that pins the new behaviour. The `agent` CI job (required on main) runs them.

1. Read `agent-config/evals/README.md` ("Writing a scenario") for the YAML format, and one or
   two neighbours in `agent-config/evals/harness/` that are close to your behaviour
   (`ls agent-config/evals/harness`).
2. Create `agent-config/evals/harness/<behaviour-in-kebab-case>.yaml`. The file name must
   equal `name:`. One behaviour per file. Keep `description:` to what is decided and why.
3. Script the model turns (`call`, `calls`, `say`, `task` for delegation) so the run reaches
   the decision you care about, stub only the tools involved, and assert with `expect:`
   (`ran`, `approvals`, `denied`, `rejected`, `failed`, `final_contains`). Lists are exact and
   ordered.
4. If you changed a rule in a prompt, update `agent-config/evals/guardrails.yaml` in the same
   PR (phrases must appear in the prompt, case and line breaks ignored).
5. Wanted behaviour that is not built yet: add `known_issue: <text>` (strict xfail). Remove it
   in the PR that fixes it.
6. Run `scripts/test-agent.sh -k <name>` while iterating, then the full
   `scripts/test-agent.sh --cov=packages/agent/src --cov-fail-under=80`.
7. Judgment checks against the real model belong in `agent-config/evals/live/` and only run on
   the owner's machine (`opsagent e2e run`); add an offline twin in `harness/` too.
