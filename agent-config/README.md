# agent-config

Prompts, subagent definitions, skills, conventions and eval datasets for Ops Agent.
Everything here is data: changing it changes the agent's behaviour, so every change goes
through a reviewed PR, must pass `scripts/test-agent.sh` (the `agent` CI job) and must not
lower eval scores. See `evals/README.md`.

| Path | Holds |
| --- | --- |
| `AGENTS.md` | Conventions the agent follows when writing Bicep and PRs |
| `prompts/` | Orchestrator and subagent system prompts |
| `subagents/*.yaml` | One file per subagent: name, description, model role, prompt, tools |
| `skills/` | `SKILL.md` folders, loaded on demand (from M4) |
| `evals/` | Harness scenarios and prompt guardrails (CI gate), golden datasets for Langfuse |
| `jobs.yaml` | Jobs (name, cron in UTC and/or event, timeout): `opsagent jobs serve` locally, Container Apps jobs once hosted |

`model_role` is one of `orchestrator`, `strong`, `subagent_default`, `cheap`. The concrete
model per role is set by `OPSAGENT_MODEL_<ROLE>` at deploy time.

Tools listed in a subagent file that are not implemented yet are skipped with a log line, so
the list can describe the target design ahead of the code.
