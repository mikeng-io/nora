---
name: nora-diagnose
description: Investigates a Nora failure to its root cause and the long-term fix, for an incident, a Sentry or SigNoz error, a failing CI or eval run, a wrong reply, or an architecture verdict. Load when a task says investigate, diagnose, root cause, why did it fail, or what is the real problem. Not for reading back that a fix landed (nora-readback) or proving a fix is guarded (nora-prove-fix).
---

# nora-diagnose

An investigation ends with a cause proven by evidence and the seam fix that
stops it recurring. It never ends with the symptom restated or a patch for the
one value that failed ([a special case is a missing requirement](../../../docs/engineering/code-standards.md#what-a-change-contains)). A cause
still unknown ends with the next discriminating observation (step 7), never a
bare list of unknowns.

1. **State the symptom once.** What happened, where, when, and how often:
   the trace id, the Sentry issue, the CI run, the eval case. Do not repeat back
   what Mike already said; start from it.
   Check: the symptom names one observable a reader can find.
2. **Reproduce or locate.** Reproduce it offline, or find the exact failing
   record: the trace, the log line, the row, the job step. If it cannot be
   reproduced, say what would reproduce it and get that.
   For a hosted-only test failure, run the
   [named CI procedure](../nora-land/reference.md#hosted-only-test-failure) and
   bring back the first rung that reproduces it, its run ID and the source run.
   Check: you hold the failing input, not a description of it.
3. **Collect evidence across layers.** Read what each layer actually saw:
   Sentry and SigNoz for errors and traces, container logs, Postgres rows, the
   model's rendered input and output (`nora-readback`), CI logs, the config
   that was live. Read the input before blaming the instruction.
   Check: each layer on the path is read, or named as unavailable with the
   access that would open it.
4. **Hypotheses, then the discriminating check.** List the candidate causes.
   For each, name the check whose result tells it apart from the others, run
   the cheapest first, and drop what the evidence refutes.
   Check: the surviving cause explains every observation, including the ones
   that did not fail.
5. **Root cause and the seam.** Name the cause with its evidence (file:line,
   row, trace span) and the seam that let it happen: a parallel implementation,
   a missing contract, a wrong boundary, an untested path. Earlier patches on
   that seam count against it ([standards](../../../docs/engineering/code-standards.md#what-a-change-contains)).
   Check: reverting the proposed fix in your head brings the failure back.
6. **Fix and guard.** Propose or make the fix at the seam, and the test or
   guard that keeps it fixed (`nora-test`, `nora-prove-fix`).
   Check: the fix covers every sibling instance of the seam, not only this one.
7. **Report.** One line of conclusion, then the cause, the evidence pointers,
   the fix and what it does not cover. Unknown is allowed only with the next
   discriminating observation and the evidence or access that would make it.

## Architecture verdict

When the evidence points to a design fault, or the
[circuit breaker](../../../docs/engineering/orchestration.md#circuit-breaker)
trips, check the code, measurement, runtime, model input and prompt. Identify
which assumption failed and why. Judge the whole effort against the request,
not the last finding: first ask whether it needs to exist, whether this
codebase already does it and whether a dependency or the database does it
([the least that works](../../../AGENTS.md#build-the-least-that-works)).
Conclude keep, simplify or replace with the evidence. A tripped breaker always
goes to Mike, and no code changes until he rules; otherwise use the
[workflow](../../../docs/engineering/orchestration.md#escalation) if a
correction requires a decision from him.
