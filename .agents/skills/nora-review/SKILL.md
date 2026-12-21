---
name: nora-review
description: Review a complete Nora change against the request, verify the evidence and report findings and limits. Also use for an explicitly requested audit.
---

# Nora review

Use the [workflow](../../../docs/engineering/orchestration.md#review-once-before-merging)
and [review contract](../../../docs/engineering/review.md). Stay read-only.
Leave repairs, integration and merge to the orchestrator.

1. Read the original request, approved amendments and exclusions. Check the
   actual authors and reviewer vendor. Verify the checkout, status and head,
   then read `git diff <base>...<head>` for the whole effort. For a narrower
   audit, state exactly which parts were examined.
2. Trace changed behavior from real callers through failures and side effects.
   Check the applicable [standards](../../../docs/engineering/code-standards.md)
   and design contracts. Look for unnecessary changes and lost requirements.
   Include [security](references/security.md) when trust, access, inputs,
   credentials, dependencies, CI permissions or data flows change.
3. Compare claims with observed results at this revision. Check what the model
   received when judging model behavior. For recurring database reads check
   scaling with history, foreground progress and release on cancellation.
   For documents verify ownership, links and consistency with actual procedures.
   Run only authorized focused checks. A refused lease leaves evidence unavailable.
   The revert proof is the builder's (`nora-prove-fix`): verify the named test and
   reverted change against the cited run at this head. Reverting code yourself, or
   any other destructive probe, needs explicit scope and a disposable checkout;
   without both, mark missing proof unavailable.
4. Read the tally in the PR's `### Review`, add this round and report the
   [circuit breaker](../../../docs/engineering/orchestration.md#circuit-breaker)'s
   state. A tripped breaker is reported, never repaired around.
5. Check the full agreed scope even if you find a defect. Report coverage,
   findings and limits using the review contract. Give the real trigger and
   consequence for each defect. Treat unverified premises as unknown.
