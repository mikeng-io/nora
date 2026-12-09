# Brief review and item marking

Two review jobs that fall to the reviewer chosen by rule, beside code review
(`docs/engineering/review.md`). The reviewer's independence rule is in `docs/engineering/orchestration.md`
«Reviewer independence».

## Brief review (propose → plan)

**Input:** the brief, its attached plan, the author's source census, the
source issue or request, and the design it cites, all readable at named
revisions (`nora-dispatch/references/brief.md` «Before review»). Without the
plan or the census, a standard- or full-route brief is returned unreviewed. An
input that cannot be opened is also returned, as a packet gap, not reviewed
around.

Check, and cite file:line or the source for each finding:

1. **Finite.** Each Done-when item passes the checklist in
   `nora-dispatch/references/brief.md`. Quote any item that is still open-ended.
2. **Faithful.** No requirement of the source or the design that belongs to
   this outcome is dropped or weakened. Name the requirement and where it comes from.
3. **Mapped.** Every item maps to a plan unit with a named check. Each unit
   states its write set, base, side effects and rollback, and overlapping write
   sets are sequenced.
4. **Operator authority.** The authority, side effects and blast radius are
   stated, and none exceeds what Mike has granted.
5. **Route.** The route matches the triggers in `nora-work/references/lifecycle.md`.
6. **Scoped.** For a split's child, each item advances a named parent item,
   and nothing adds a capability, tool, store or read path to a removal
   outcome (`nora-dispatch/references/brief.md` «Small»). Either one is a
   BLOCKER that goes to Mike.

**Devil's advocate.** On standard and full routes a devil's advocate reviews
the same packet beside the reviewer by rule ([council.md](council.md) «Standing
roles»). Its challenges are advisory: they go to the orchestrator, never become
a BLOCKER on their own, and do not hold the round open. A reviewer by rule that
grounds one in a check above reports it as its own finding.

**Return:** for each item, APPROVE or BLOCKER with a one-line reason. Label a
BLOCKER that the author's pre-flight should have caught as `pre-flight miss`.
A round with no BLOCKER ends brief review, passes propose → plan and locks
the Done-when list. Escalate under `nora-work/references/lifecycle.md`
«When Mike is asked».

## Marking items (verify)

In code review, the reviewer marks each Done-when item the candidate addresses
as met, unmet or unavailable. The evidence comes from the execution receipt and
the reviewer's own reading of it. The author never marks its own items, and a
mark the reviewer could not verify is unavailable, not met.

## Severity and follow-through

A finding's severity is the reviewer's. The orchestrator chooses the
disposition (`docs/engineering/orchestration.md` «Bounded independent review») but never
lowers or raises the severity.

After a repair, a re-check covers the repair delta, the open findings and
any evidence that was unavailable. One focused re-check follows a repair,
without asking. A BLOCKER it leaves open gets one more repair (a round with no
BLOCKER ends review, `docs/engineering/orchestration.md`); a new blocker
class, or a finding open after its second repair, is an architecture verdict
for Mike (`nora-work/references/lifecycle.md` «Escalation»), never another round.

When fixing a reported defect class, the author searches for every sibling
instance, as the reviewer does when reporting one. A re-check that finds an
instance the author missed is the same class, not a new one.
