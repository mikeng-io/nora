---
class: engineering
subject: how a change is reviewed against its scope and acceptance
owns: []
---

# Reviewing Nora

The [workflow](orchestration.md#review-once-before-merging) sets timing and
independence. Use [nora-review](../../.agents/skills/nora-review/SKILL.md)
to decide whether the change meets the request and what it could break.

## Scope and inputs

Give the reviewer the original request and approved changes, exclusions,
base and head, available evidence and limits on checks or spending. Identify
any missing context that affects the verdict.

## Findings and return

Lead with APPROVE or REQUEST CHANGES, the base and head, the reviewer's
vendor and the [circuit breaker](orchestration.md#circuit-breaker)'s state
after this round. Each BLOCKER names its class and root, as the breaker
defines them, and whether an earlier round recorded that class. Mark each agreed condition met, unmet or unavailable with evidence.
Name anything that could not be checked. Request changes for a blocker or
missing evidence needed to decide a required condition.

A finding names the violated requirement, [standard](code-standards.md) or
boundary, the failed C, file and line, reachable trigger, harm, evidence
and smallest correction. Distinguish introduced and pre-existing problems.
Keep severity (P1 material, P2 bounded) separate from what to do next.
Report at most eight findings, one per class. Each states its certainty:
**proven** (a check run, its output or a quoted line shows it), **plausible**
(traced, not run; name the check that would prove it), **open** (the files
cannot settle it; name the check) or **taste** (a preference, never a
defect). Run that check before calling a finding proven when the review may
run it. Severity is harm to the agreed outcome, never confidence; a plausible
or open finding blocks only once its named check proves it.

- **BLOCKER** prevents the agreed outcome or introduces a material regression
  such as data loss, disclosure, a crash or a weakened required check.
- **FIX-IF-CHEAP** identifies a bounded defect in the change.
- **ISSUE** identifies actionable work outside scope.
- **DROP** dismisses an unsupported concern or preference.

No findings is a valid result. Approval covers only the scope examined.
