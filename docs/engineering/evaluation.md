---
class: engineering
subject: "how Nora is measured through her production entry points"
owns:
  - evaluation adapter: "the one task that restores the subject, sends case inputs through the front door, waits for positive settlement and returns the trace projection with outcomes"
---

# Evaluation

Nora is sessionless: her input is world state at a moment plus an event, her
behaviour can span several passes, and her output is side effects or a typed
silence. Evaluation therefore measures her through one evaluation adapter,
not through a conversation-shaped harness. The adapter is the task the Strands
Evals SDK runs and reports; Nora supplies restoration, the isolated world,
production entry points, evidence and domain measurement.

## Parts and flow

```text
restore the sandboxed production subject as of the case's moment
  -> send each input stimulus through the front door
  -> wait for positive settlement bound by owner
  -> return one trace projection and the canonical outcomes
  -> deterministic checks, then the judge where checks pass
  -> report execution, measurement validity and behaviour separately
```

| part | owns |
|---|---|
| [Subject and sandbox](evaluation-subject.md) | the restored production subject, semantic time, the front door, isolation and world responses |
| [Scenario coverage](evaluation-coverage.md) | the case format, the population admitted to the suite, check order and the case lifecycle |
| [Measurement and verdicts](evaluation-measurement.md) | the trace projection, durable record, judge contract, calibration, approvals, comparability and verdicts |
| [Loop suites](evaluation-cognition-loop.md) | the reflection and engagement suites, mechanics checks and behaviour cases, the unit window and checkpoints |

## End state

The evaluation is one tool (one case model, one runner, one projection,
deterministic checks, one judge surface, calibration and a command surface)
holding two suites, one per production loop. Each suite runs mechanics checks
offline on recorded runs and behaviour cases live from saved cuts or replay
checkpoints. Its subject boundary is
one consolidated production subject: sandbox and restoration, the semantic
clock, the isolated world and bridge stubs, the front door and evidence. Those
are parts of one measurement path, not alternative runtimes.

No parallel capture stream, direct drive around admission, or second
composition of Nora exists. A measurement that cannot establish production
equivalence reports that limit; it does not license a smaller subject.

## Invariants

- The subject is the deployment's production Nora, restored as of the case's
  moment. A candidate changes only the declared experimental variable.
- Every input stimulus enters through production ingress: a bridge message, a
  scheduled wake or timer, or the platform's direct event stream where that is
  the production path.
- Settlement is positive evidence bound by the owner of the work. Empty action
  inventory is never settlement.
- The model gateway is the only live external dependency; a mechanics check
  replays a recorded run in its place. Every other effect
  stays inside the declared world, and an undeclared crossing is an ERROR.
- Real production rows stay on the host. Fixtures are generated, and case ids
  are pseudonyms resolved only there.
- One trace carries the subject's spans and the judge's spans. The durable
  record holds only what no span carries.
- Deterministic checks run before semantic judgement. A failed check skips
  the judge.
- A case measures one loop's decision and belongs to that loop's suite.
- A replayed recorded run is a mechanics check, never a behaviour sample.
  Behaviour is a rate over live trials.
- Execution, measurement validity and behaviour are separate axes. Success or
  failure on one axis neither proves nor erases another.
- Missing evidence, unavailable history and instrument failure remain unknown
  or ERROR; none becomes PASS, FAIL or successful absence.

The [eval SOP](../operations/eval-sop.md) owns operating order and commands.
Implementation gaps do not relax these contracts.
