# Docs

The design lives here, next to the code it describes. Change it in a PR like anything else;
the repo copy is the source of truth. The Claude Docs these were first written in stay as
readable mirrors and are refreshed from these files after a design change merges; edit here, not there.

| Doc | What it holds |
| --- | --- |
| [architecture.md](architecture.md) | Target design (layers, agent topology, change lifecycle, memory, sandbox, security, tech stack, roadmap) and the POC implementation in one subscription |
| [poc-spec.md](poc-spec.md) | POC scope, success criteria, use cases, functional and non-functional requirements, solution design, data model, interfaces, testing, plan and risks |
| [backlog.md](backlog.md) | Milestone tasks, ticked off per PR |
| [open-decisions.md](open-decisions.md) | Decisions still open, with the placeholders they affect |
| [diagrams/](diagrams/) | Azure-icon diagrams (SVG) used by the architecture doc |

Conventions: environments are `dev`, `test` and `prd`; the reference workload template is `infra/templates/workload-reference` (pilot, refdata and docjobs were removed on 2026-12-20); region
is Canada Central. The context, change lifecycle, roadmap and POC diagrams are Mermaid inside the
Markdown, so edit them in place. The Azure-icon SVGs are drawn with the
[official Azure architecture icons](https://learn.microsoft.com/azure/architecture/icons/); edit
the SVG text directly for small label changes, and redraw for layout changes.
