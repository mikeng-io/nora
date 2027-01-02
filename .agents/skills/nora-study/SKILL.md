---
name: nora-study
description: Runs a study, a question nobody here can answer or look up. Load for which way is better, would it help, what could we do, research, a benchmark, experiment or baseline to compare, a build turned into one; epistemic cognition, cognitive architecture or augmentation, evaluation science. Not for what exists elsewhere (nora-discovery), a failure (nora-diagnose) or a decided change (nora-eval).
---

# nora-study

[Research](../../../docs/research/README.md) owns what a study is, its record and
when an answer becomes a finding. Start, run and close one without asking Mike:
the [standing authorities](../../lanes.md#standing-authorities) hold as for any
work, and a study grants no spend and no access of its own.

1. **Name it.** Put the label `study` on the work issue that is already open, or
   open one ([work issues](../../../docs/engineering/conventions.md#work-issues)).
   A build that turned into a study keeps its issue and gets the label then.
2. **Read what is known.** Where no [discovery](../nora-discovery/SKILL.md) was made of the subject,
   make it now: our own words find only what uses them. First `docs/research/` and closed studies, what was
   tried and dropped included; then published work, what speaks against the
   idea included. Read the source, not its summary, before citing it.
   ```bash
   gh issue list -R mikeng-io/nora-work --label study --state all
   ```
3. **Write `## Study` into the issue's description** in the
   [form](../../../docs/research/README.md#the-record), before the first run that
   counts. A first look without a prediction is allowed and says so; what was run
   before the work was named a study is such a look.
   Check: somebody else could tell from it which result would refute it.
4. **Run the smallest thing that could refute it**, beside the baseline, in the
   same conditions. Model runs follow `nora-eval`, reads of the installation
   `nora-readback`. A changed question or measure is written down before the next
   run, never after its result.
   Start with a few tries. [After two failures](../../../docs/research/README.md#after-two-failures)
   towards one goal, stop and ask Mike.
5. **Write `## Answer` into the description**: supported, refuted or not settled,
   with the numbers, the tries, the limits and the questions it opened. A
   correction rewrites the answer. A long report goes into a comment of the
   issue; a file on one machine is no record.
6. **Pass it on.** What is built next cites the answer. An answer that meets the
   [bar for a finding](../../../docs/research/README.md#findings) becomes a page
   in `docs/research/`, in a PR like any other. An architecture change follows
   `nora-design`.
7. **Close it.** Refuted closes as Done. `uv run python -m
   scripts.governance_inventory` names a study without its record.
