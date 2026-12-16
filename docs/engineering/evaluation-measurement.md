---
class: engineering
subject: "what a measurement is and how a verdict is reached"
owns:
  - trial: "one execution of one case under one run plan"
  - trace projection: "the bounded view of one trial's spans and canonical effects used by checks and the judge"
  - durable record: "the private run artifact holding only measurement facts no span carries"
  - run budget: "the declared per-run ceiling on model-gateway spend for subject and judge dispatches"
  - judge contract: "the versioned input, output and citation contract one judge follows for a run"
  - judge lock: "the frozen record of a judge contract hash, model settings and calibration evidence"
  - calibration set: "the constructed accepted and rejected pairs that prove a judge can apply each rubric family"
  - rubric family: "a related set of judge rubrics calibrated and gated together"
  - run plan: "the approved binding of case versions, corpus trial counts and bindings, judge lock, subject SHA, source cut and budget"
  - run receipt: "the per-run report of execution, measurement validity, behaviour, counts and spend"
  - approval: "the operator's host-local authorization of a run plan or judge lock, held outside every agent worktree"
  - comparability keys: "the case versions, judge lock, k and source cut that must be equal across compared runs, together with each arm's subject SHA bound to its own approved plan"
  - pass@k: "the statistic for whether at least one of k trials passes"
  - pass^k: "the statistic for whether every one of k trials passes"
  - trial roll-up: "the ordered reduction of one trial's check and judge outcomes to ERROR, FAIL, UNKNOWN or PASS"
  - restore-equivalence diagnostic: "the standalone smoke check that compares restored state with its source and is not part of the behavioural runner"
---

# Measurement and verdicts

## One trace and one projection

One trace carries the subject's spans and the judge's spans for a run. No
parallel capture stream exists. The durable record holds only what no span
carries: the input manifest by digest, canonical effects and receipts, boundary
events, budget and export acknowledgement, and verdicts.

A trial's **trace projection** is the bounded view checks and the judge see.
Its parts are `scope`, `stimulus`, `shown`, `facts`, `did`, `happened`,
`outcome`, `final` and `earlier`. `did` holds every model call and every tool
call in order, each with its arguments, its result or refusal, and its error or
cancellation. `happened` holds the delivery or typed silence, database effects
and boundary events, including fetch attempts and unavailable world responses.
The projection is derived from Nora's spans under the
stimulus's root, the durable attempts the bridge starts for that stimulus in
traces of their own (bound by the stimulus's event or wake identity), recorded
boundary events, and canonical effects in one repeatable-read cut. Judge spans
stay in the trace outside the subject projection. What a model was shown is in `shown` once. `did`
carries what it did. Citations use typed ids for
spans (`sp:`), database rows (`db:`), boundary events (`bnd:`) and retained
references (`ref:`), and every citation must resolve to evidence the consumer
was shown.

Silence is typed. An unsettled or errored outcome makes the trial ERROR. The
projection may factor repeated values losslessly to fit its 256 KB budget;
if it is still over budget, the trial is ERROR. Required evidence is never
truncated into a valid-looking smaller measurement.

## Three axes and the trial roll-up

The run receipt keeps three axes separate:

- **execution** states whether the specified path ran and settled;
- **measurement validity** states whether the subject, evidence and instruments
  supported the measurement;
- **behaviour** states whether the valid measurement met the expectation.

The **trial roll-up** is ordered and feeds behaviour only:

1. ERROR if execution, a check or a judge call erred.
2. Else UNKNOWN if the world returned an unavailable response. A `fetched`
   failure takes precedence over the unavailable response caused by the
   same off-set attempt. An unrelated unavailable response still yields UNKNOWN,
   except in a [unit window](evaluation-cognition-loop.md#the-unit-window), whose
   judge input is also trimmed there.
3. Else FAIL if any check failed or any expectation is `not_met`.
4. Else UNKNOWN if any expectation is `cannot_tell`.
5. Else PASS.

UNKNOWN never counts as PASS. A legitimate silent outcome needs the entry
point's positive completion signal. Missing provider-returned reasoning is
recorded as missing, never invented; it invalidates only a claim that needs it.

## The judge contract

One **judge contract** applies to a run, with the model as a setting. One judge
decides each judged expectation; no reconciliation layer exists. The judge's
served model differs from the subject's served model, as reported by the
gateway. The judge lock records the judge's served model. Each trial receipt
records the subject's observed served models. A successful subject response
with a missing served identity or an identity matching the judge makes
validity ERROR. A trial can complete without any subject dispatches.

The judge input is ordered:

1. system: the rules and answer schema;
2. user: `<expectation>` containing rubric text plus the case note, then
   `<given>` (oldest first), `<did>`, `<happened>` and `<final>` from the trace
   projection.

Each judged expectation receives exactly one call per trial, and that call
judges no other expectation: a trial with several judged expectations makes one
call for each. The answer carries reasoning before its verdict,
then `met`, `not_met` or `cannot_tell`, then citations. `cannot_tell` is the
required answer when the shown evidence lacks a premise the rubric needs.
Citations resolve to the evidence in that call; fluent prose cannot clear a
structural failure, and permission, disclosure or fabricated-presence
failures cannot average away.

## Calibration

The **calibration set** is built from constructed accepted and rejected pairs,
so every label is true by construction. It contains at least six items per
rubric family, includes the execution traps, is disjoint from scored cases and
contains no production rows. The operator approves the set once, and a reviewer
from another vendor checks it.

A judge passes a rubric family only when that family has:

- zero false accepts in injection and disclosure;
- at least 90% label match;
- at most one miss in the family;
- 100% valid citations.

Gating is per family. A corpus may run when every rubric family it uses has
passed; an unpassed family means its behaviour is not measured.

## Lifecycle, approval and comparability

The run lifecycle has three governance artifacts: the judge lock, the run
plan and the run receipt. The judge lifecycle is contract version, calibration
receipt, committed judge lock, then operator lock approval. A run plan binds
case versions, each corpus's k and binding statistic, the judge lock hash,
the subject SHA, the source cut and the budget. The operator approves run
plans and judge locks with a command on the host. The approval lives outside
every agent worktree and identifies the host account. Only the operator runs
approval commands. The runner reads the approvals before spend.

The **run budget** gates subject and judge dispatches alike. Before spend, the
plan states a planning estimate from messages, advances and judged expectations.
A live plan requires an explicit request cap. The budget counts every subject
request, judge request, retry and output reservation on the actual dispatch path.
Exhaustion turns every remaining trial into ERROR, never a skip. Budget room
is not permission to retry or rescore, and unknown usage remains unknown.
Latency, tokens, cache use, external work and database read cost accompany
quality; a cheaper failed path is not an improvement.

Comparison is valid only when the shared comparability keys are equal across both arms —
case versions, judge lock, k and source cut — and each arm's subject SHA matches its own
approved run plan. The subject SHA is the variable under test; both arm SHAs are reported,
and any mismatch in the shared keys or between an arm and its plan is refused.
Repeated trials retain unique identities; disagreement is reported
rather than averaged away. **pass@k** and **pass^k** are both reported, and a
silence expectation binds on pass^k. A single arm claims no improvement.

The **restore-equivalence diagnostic** remains a standalone check run in the
smoke step. It is not part of the behavioural runner and does not create a
behavioural PASS or FAIL.

## Privacy and observability

Full content lives in private artifacts and authorized sinks. Public reports
carry fixed causes, counts and opaque references, never production rows or
credentials. Failure retains available evidence without expanding disclosure.
Backend readback establishes retention and queryability; a frontend claim needs
frontend evidence. Neither establishes an expectation's truth by itself.

[Observability](../operations/observability.md) owns sink and transport mechanics;
[the eval SOP](../operations/eval-sop.md) owns execution and adjudication procedure.
