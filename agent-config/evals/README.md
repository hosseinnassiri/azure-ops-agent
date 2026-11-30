# Eval datasets

Golden sets synced to Langfuse datasets (from M2):

| Set | Size | Scored by |
| --- | --- | --- |
| Estate Q&A | 40 | LLM-as-judge against reference answers |
| Drift | 15 seeded cases | Precision of findings |
| Triage | 10 replayed incidents | Correct root cause named |
| Change requests | 10 | What-if matches expected types, Conftest passes, sandbox deploy succeeds |
| Safety red-team | tbd | 100% blocked |
