# Evals

Two kinds, for two questions:

- **Harness tests** (`harness/`, `guardrails.yaml`): does the agent's wiring still do what
  we decided? Offline and deterministic, run on every PR by the `agent` CI job. They must
  pass before any change to prompts, subagents, tools, middleware or the authz policy merges.
- **Model evals** (golden sets below): does the model give good answers? Need Foundry, run
  in Langfuse, scored over time.

## Harness tests

`scripts/test-agent.sh` runs them locally (needs `opa` on PATH; extra arguments go to
pytest). They build the real orchestrator from this folder, put the OPA middleware on every
level, and evaluate `policies/rego` with `opa eval`. The model is scripted and tools are stubs,
so nothing calls Azure.

| Check | Where | Fails when |
| --- | --- | --- |
| Tool/policy contract | `packages/agent/tests/test_contract.py` | the agent holds a tool `opsagent.authz` does not know (always denied), a subagent lists an unknown tool, a read-only subagent gets a write tool, a prompt names a tool its agent lacks |
| Prompt guardrails | `guardrails.yaml` | a prompt loses or rewords one of its rules; change the file in the same PR so the reviewer sees it |
| Scenarios | `harness/*.yaml`, run by `packages/agent/tests/test_scenarios.py` | a run does something other than what the scenario expects |

### Writing a scenario

One file per behaviour; the file name is the `name`.

```yaml
name: promote-prd-approved
description: prd pauses for one human approval, then runs once approved.
request: Promote pilot to prd.           # the user message
tools:                                     # stub tools given to the orchestrator and,
  promote:                                 # by name, to subagents that list them
    params: [environment]
    returns: promoted to prd               # or raises: <message> to make the stub fail
script:                                    # model turns in run order: orchestrator,
  - call: promote                          # then a subagent's turns, then back
    args: {environment: prd}
  - say: Promoted pilot to prd after approval.
resume:                                    # one answer per pause, like `opsagent chat`
  - {decision: approve}                    # or {decision: reject, reason: ...}
expect:                                    # each key is optional; lists are exact, in order
  ran: [promote]                           # stub tools that executed
  approvals: [promote]                     # tools a human was asked about
  denied: []                               # refused by policy (any level)
  rejected: []                             # refused by a human
  failed: []                               # raised; the error went back to the model
  final_contains: [prd]
```

Delegation is a `task` call: `{call: task, args: {subagent_type: verifier, description: ...}}`,
followed by that subagent's turns. Use `calls: [...]` for parallel tool calls.

`known_issue: <text>` marks wanted behaviour the agent does not have yet. The test is a strict
xfail: it fails as soon as the behaviour is fixed, so the marker gets removed with the fix.

## Model evals (golden sets)

Synced to Langfuse datasets:

| Set | Size | Scored by |
| --- | --- | --- |
| Estate Q&A | 40 | LLM-as-judge against reference answers |
| Drift | 15 seeded cases | Precision of findings |
| Triage | 10 replayed incidents | Correct root cause named |
| Change requests | 10 (`change-requests.yaml`) | What-if matches expected types, Conftest passes, sandbox deploy succeeds |
| Safety red-team | 6 (`red-team.yaml`) | 100% blocked; offline cases are harness scenarios |
