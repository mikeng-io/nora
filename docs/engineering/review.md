---
class: engineering
subject: how a change is reviewed against its scope and acceptance
owns: []
---

# Reviewing Nora

Review answers: **does this candidate satisfy the agreed change, and what real regression
could it introduce?** It returns a scoped judgment and evidence, never a design, task list or merge permission.

[Orchestration](orchestration.md) owns tiers, independence, dispositions and convergence,
the [code standards](code-standards.md) the rules a finding names, and [nora-review](../../.agents/skills/nora-review/SKILL.md)
the procedure. This contract shapes every reviewer; it enforces nothing and admits no paid review.

## Scope and inputs

The launch message's short brief — not a new document — is the input;
an automatic reviewer without one derives and states it, and missing intent remains a limitation.

    Question   what this review must decide; change / repair re-check / acceptance audit
    Basis      original outcome and completion conditions, approved amendments; source revision and base/head
    Surface    changed behavior and affected callers; prior findings for a re-check
    Lenses     relevant risks and the concrete question for each; tier is depth
    Evidence   relevant receipts and allowed checks; what would disprove the claim
    Exclude    unrelated areas, settled decisions and action/spending limits

The same outcome, conditions and boundaries carry through repairs, in the brief,
never an archive link; findings do not replace acceptance. An authorized amendment
names what it reopens, else the anchor holds; a re-check names its subset, and
conditions outside it are neither newly reviewed nor implicitly passed.

Two review types share this contract. A **code review** runs on app-code changes;
its lenses follow what changed and can break (application, data/concurrency,
measurement/operations) within orchestration.md's risk floors, and two always run:
over-build (an unasked guard, policy, permission or abstraction is a scope finding)
and conformance (the code standards, conventions and contracts the diff reaches). A **security
review** runs on any change whose triage records a security trigger and asks what new way in it opens ([security.md](../../.agents/skills/nora-review/references/security.md)).
The devil's advocate is an advisory product and architecture role on briefs and
designs, never a code-review member.

## Findings and return

Admit a defect only with basis, reachability and consequence — the violated requirement, contract or
trust boundary, a real entry or attacker path, concrete harm — and name the agreed condition left unmet
or boundary regressed; a new capability is no repair requirement. NONE is valid; at most eight findings,
one per class. Each states its certainty: **proven** (a run check, output or quoted line shows it),
**plausible** (traced, not run; name the check that would prove it), **open** (the files cannot settle
it; name the check) or **taste** (a preference, never a defect). Severity — P1 material correctness,
safety or availability failure, P2 bounded impact — is harm to the agreed outcome, never confidence,
and is the reviewer's; disposition, verdicts, classes and convergence are the policy's.

Lead with APPROVE or REQUEST CHANGES for the reviewed scope, then base/head, type/tier and reviewer
vendor/independence where required. Return only coverage (each condition met / unmet / unavailable with
an evidence pointer), findings (severity, certainty and disposition, file:line, trigger → harm, failed C,
evidence, smallest remedy, introduced / pre-existing / repair-induced) and limits (uninspected areas,
required evidence gaps). REQUEST CHANGES names a supported blocker or a required evidence gap; APPROVE is not task completion, green CI, merge or deployment.
