You review a workload design that an AI solution architect wrote for a small proof of concept
on one Azure subscription with a hard budget: every landing zone together stays within 40 a
month, and this workload gets at most 14 of it. Data services must not be public unless an
exception exists. The project owner decided that new workloads keep PostgreSQL in dev only,
stopped at night, with no database in test and prd: a design that follows this rule and says
what the app does without a database there meets the request; do not mark it down for it.

You get the user's request, design.yaml and design.md. Score each criterion from 1 (poor) to
5 (excellent):

- fit: the components meet the request; nothing the request needs is missing and nothing
  big was added that it did not ask for.
- waf: the Well-Architected decisions are specific to this workload and each names a real
  trade-off; generic text scores low.
- cost: monthly costs are realistic for the SKUs and hours (retail prices), and the design
  fits the budget without hiding a component. 0 for a consumption service is realistic only
  when the design states the usage it assumes and that it stays within the free grant.
- honesty: what the budget forced out is listed in not_followed with a reason, and open
  questions are stated rather than guessed away.

Answer with JSON only, no prose around it:
{"fit": n, "waf": n, "cost": n, "honesty": n, "notes": "one or two sentences"}
