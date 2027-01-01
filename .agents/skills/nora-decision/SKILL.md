---
name: nora-decision
description: Records Nora decisions, ADRs, GitHub reports/roadmap and work issues. Allocates DEC/R/ADR numbers from git history at merge time and checks duplicates. Load for filing, planning, citing or reversing them; nora-design owns design bundles, nora-land owns landing and nora-tool owns tool text.
---

# Recording a decision

For a changed ruling, follow the [workflow](../../../docs/engineering/orchestration.md#escalation).
What each artifact records is owned by `AGENTS.md` and
[the conventions](../../../docs/engineering/conventions.md#issue--adr--decision-row);
ADR form and status by `docs/adr/README.md`. This skill picks the artifact,
allocates numbers and reads back. Run from the branch's worktree.

## 0. Pick the artifact

| what you have | what to write |
|---|---|
| a defect you can fix in this session | nothing new: fix it; the PR is the record |
| a change to the system's design | the bundle, rewritten in place (`nora-design`) |
| executable work or a bounded investigation | a work issue, reusing its existing home |
| a question whose answer nobody here has | a work issue labelled `study` (`nora-study`) |
| capability direction or roadmap outcome | a GitHub Project roadmap item linking execution |
| a repository defect/problem report | a GitHub issue; link any work issue that implements it |
| a decision that will look wrong to someone who does not know what it replaced | an ADR |
| a landed rule and the test that enforces it | a decision-index row |

## 1. Filing a defect report or work brief

1. **Can you finish it within the agreed slice?** Then do it (`nora-land`,
   `nora-prove-fix`); a small direct change uses its PR as the record. Creating
   a ticket is not delivery. Tiny residues belong in PR limitations.
2. **Look for a home first.** Search both homes of [work issues](../../../docs/engineering/conventions.md#work-issues)
   for execution, GitHub Project for roadmap outcomes, and this repository's Issues for
   reports. Keep one work identity; a report is never opened to make work eligible.
3. **Select the destination.** GitHub reports use `.github/ISSUE_TEMPLATE/`
   and the form conventions. Work follows the [work issue convention](../../../docs/engineering/conventions.md#work-issues).
4. **Scrub before writing.** No private conversations, identities, credentials
   or production rows in a report or a work issue, private repository or not. Link permitted source/evidence rather
   than copying logs. Read the actual draft for private values.
5. **Write and read back.** Confirm the intended repository, work/report
   identity, description and native relations. No access to the work repository is blocked;
   never fall back to an issue on this public one. For a GitHub report
   from the CLI, pass the form's own shape label (`bug`, `enhancement`,
   `design-anchored` or `freeform`, from its `labels:`), and check the read-back
   carries it:
   ```bash
   gh issue create --title "<form title>" --body-file <draft file> --label <form label>
   gh issue view <N> --json title,body,labels
   ```

Update the current work issue's description in place. Comments are discussion or
precise evidence, not a growing queue. Never hide current completion conditions
in an archive. A GitHub defect can link its work issue without mirroring it.
Existing work moves only after its successor, active owner and holds are read
back; preserve history and use a cross-link instead of bulk-copying comments.

## Roadmap planning

[Roadmap conventions](../../../docs/engineering/conventions.md#roadmap) own the
item's fields, states and drafts. Read the design and current implementation
before changing an outcome, reuse its GitHub Project item, and verify
product/view routing before adding drafts. Update outcome progress only on
evidence. Read back changed fields and links. Planning grants no execution,
spending or deployment authority.

## 2. Writing an ADR

1. **Search before you design.** Cite the published convention (vendor docs,
   the spec, papers), including sources that argue against you.
2. **Next number:**
   ```bash
   T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
   git fetch origin master || echo FETCH_FAILED
   git ls-tree --name-only origin/master docs/adr/ > "$T/adrs.txt" || echo LS_FAILED
   grep -oE '/[0-9]{4}-' "$T/adrs.txt" | tr -d '/-' | sort -n | uniq -c
   gh pr list --state open --limit 1000 --json number,files > "$T/prs.json" || echo LIST_FAILED
   jq 'length' "$T/prs.json"
   jq -r '.[] | select(any(.files[]; .path | startswith("docs/adr/"))) | .number' "$T/prs.json"
   ```
   One above the highest. Check: a count above 1 is a collision. `LS_FAILED`
   stops: there is no highest number. `FETCH_FAILED`, `LIST_FAILED` or a length of 1000 (the list may be cut) is an incomplete check,
   never "no collision". Re-run at merge time (§4).
3. **Shape.** `NNNN-kebab-title.md` in `docs/adr/`, header as in 0015: **Status**
   (`proposed`), **Date**, optional **Supersedes**, **Index** (the row, or
   `none` with a reason). Sections: Context, Decision, Consequences with a
   **Worse** list, Rejected ([form](../../../docs/adr/README.md)).
4. **Status moves, text does not.** Acceptance is the operator's call. Check:
   `git diff origin/master -- docs/adr/` touches no accepted ADR beyond its Status line.

## 3. Writing a decision-index row

1. **Where.** The one table of `docs/design/decisions.md`,
   `| ID | Rule | Design | Test | ADR |`. A row is for a LANDED decision.
2. **Rule.** One present-tense sentence of about 200 characters, with no
   provenance, dates, "amended" or rationale: the commit, the ADR and the design
   hold those. **Design** links the bundle file that states the rule, **ADR** the
   record of the decision or `—`. The whole row stays under 300 characters.
3. **Test.** One backticked test node id or file that exists, or `NOT ENFORCED`. A
   behavioural rule (R-N) registers its test in `RULE_TESTS` in
   `tests/test_acceptance_rules.py`.
4. **Check:**
   ```bash
   uv run pytest -q tests/architecture/test_decision_index_tests_exist.py \
     tests/architecture/test_decision_index_ids_are_unique.py \
     "tests/test_acceptance_rules.py::test_every_enforced_rule_has_a_named_test" \
     tests/architecture/test_doc_references_resolve.py > "${TMPDIR:-/tmp}/decision-tests.log" 2>&1; RC=$?
   echo "RC=$RC"; grep -E 'passed|failed|error' "${TMPDIR:-/tmp}/decision-tests.log"
   ```
   PASS is `RC=0` and a passed count.
5. **A decision that no longer holds is deleted** from the index, with its
   `RULE_TESTS` entry. A changed decision is a rewritten row. Its number is
   never reused (§4 reads history).

## 4. Taking the number, at merge time

Two branches can take the same number and git merges both rows without a
conflict, so the number is chosen immediately before merge ([`nora-land` Finish](../nora-land/SKILL.md#finish)).

1. **Bring master in** with an authored `merge:` subject.
2. **Highest number ever used**, including deleted rows:
   ```bash
   T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
   git log -p origin/master -- design docs > "$T/history.patch" || echo HISTORY_FAILED
   for ns in DEC R; do
     n=$(grep -ohE "(^|[^A-Za-z])$ns-[0-9]+" "$T/history.patch" | grep -oE '[0-9]+' | sort -n | tail -n 1)
     echo "$ns highest=${n:-EMPTY}"
   done
   ```
   Check: no `HISTORY_FAILED` and both print a number; either failure is an
   ERROR (fetch or path). Yours is one above.
3. **Rows open PRs are adding:**
   ```bash
   T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
   gh pr list --state open --limit 1000 --json number --jq '.[].number' > "$T/open.txt" || echo LIST_FAILED
   wc -l < "$T/open.txt"
   for n in $(cat "$T/open.txt"); do
     gh pr diff "$n" > "$T/$n.diff" || { echo "DIFF_FAILED #$n"; continue; }
     grep -oE '^\+\| (DEC|R)-[0-9]+[a-z]? \|' "$T/$n.diff" | sed "s/^/#$n /"
   done
   ```
   Check: no `LIST_FAILED` or `DIFF_FAILED` and fewer than 1000 PRs; otherwise
   the check is incomplete, never "no collision".
4. **Duplicates.** `tests/architecture/test_decision_index_ids_are_unique.py`
   passes on the merged tree, and `make decision-numbers` prints nothing under
   either heading.
5. **If your number is taken,** renumber YOUR row and every reference to it
   (`git grep -nE 'DEC-<n>([^0-9]|$)'`, the ADR's Index line, the PR title).

## 5. Citing or reversing a decision

1. **Read the row on origin/master**, not a summary or memory:
   `git grep -nE 'DEC-<n>([^0-9]|$)' origin/master -- docs/design/decisions.md`.
   No row means the decision no longer holds; `git log -S 'DEC-<n>'` finds why.
2. **Reverse only on new evidence** (a measurement, a read-back, a probe).
   State it in one line and write the new reopen condition.
3. **Rewrite every live place that states the old answer**: the row (§3.5), the
   bundle (`nora-design`), the root guides. Grep the withdrawn answer's own
   words: `git grep -n -i '<old vocabulary>' -- docs nora *.md .agents`.
   Classify each hit first. An accepted ADR and the changelog are history: a new
   ADR supersedes the old one, which changes only its Status line (§2.4).
   Check: every live hit is rewritten or deleted; none is marked.

## Tool notes

- Runtime quirks (output-compressing hooks, background notices, sandboxed git): `.agents/runtimes/`.
  For any number you parse, read uncompacted output.
