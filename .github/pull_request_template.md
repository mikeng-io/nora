<!-- Use a Conventional Commit title. Remove optional sections that do not apply. -->

## What

<!-- Original outcome/scope/non-goals and revisioned acceptance source (or direct
     operator brief), then concrete changes and evidence. Amendments are explicit. -->

## Architecture

<!-- Each design bundle this change edits (nora-design): the trigger, the
     behaviour before and after, and the test or read-back that shows it.
     Or `none` and why: a code-level change (hotfix, refactor, threshold,
     prompt wording, eval). -->

## Also

<!-- Findings left outside this change. Delete if none. -->

## Gate on the merged tree

<!-- First, what you ran for real before opening this PR and what you saw; or
     why there was nothing to run, or why only production can show it and what
     to look at there. Then give the tested commit, checks run, exit codes and limits.
     Distinguish the automatic baseline from a full CI run.
     At the end, under ### Review, lead with the circuit breaker's tally
     (docs/engineering/orchestration.md «Circuit breaker»), then record the
     reviewed revision, coverage and any repairs. -->

## Produced by

<!-- One row per builder and per reviewer: role (builder, reviewer or security reviewer), the ADE or
     IDE, the coding agent and the exact model id with its effort when set. A
     human writes `human` as the agent and `none` as the model. Fields:
     docs/engineering/documents.md «Provenance»; the reviewer's vendor differs
     from every author's: docs/engineering/orchestration.md «Review once before merging».
     A row reads, for example: | builder | <ADE> | <agent> | <model> (effort high) | -->

| role | Environment | Agent | Model |
|---|---|---|---|
| builder |  |  |  |

## Closes

<!-- Closes #N only when this PR fully resolves it; otherwise use issue #N
     in the prose. Delete if none. -->
