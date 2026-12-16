---
name: nora-eval-investigate
description: Explains why one eval case failed across its trials using the existing run evidence and the recorded source revision.
---

# Investigate an eval case

Use the digest, the private run folder, and a checkout at the subject commit
in `receipt.json` or the plan. Preserve the judge's verdicts and the source
tree. Read only. Do not run evals, change a host, or write to a database.

1. Run `uv run --extra evals python -m evals.digest <run> --case <case>`.
   Consult [the evidence map](evidence.md). Follow event IDs back to the raw
   record or add `--full` when the body affects a finding.
2. Reconstruct each trial. Read the declared input, the actual model input,
   its actions, their confirmed effects, and the grading record.
3. Contrast passing and failing trials. Identify the earliest divergence and
   which later differences follow from it.
4. Trace the first wrong step through these stages in order: input, perception,
   encoding (graph write), linking, retrieval, context (what the model was
   given), decision, execution (what was sent or done), settlement (how state
   closed), grader, specification (the case itself). Use `unknown` if the
   first wrong step cannot be located.
5. Write hypotheses with event IDs supporting and contradicting them. Name
   the result of a specific test that would disprove each. Use
   `insufficient_evidence` when the record cannot settle the cause.
6. Write `<out-dir>/<case>.json` in private storage using the shape below.
   Validate it with `uv run --extra evals python -m evals.digest <run> --check <file>`.

Use the digest's run ID and head. Copy verdicts as `P`, `F`, or `E` for PASS,
FAIL, or ERROR. For a receipt marked UNKNOWN, use `E` and preserve UNKNOWN and
its reason in `what_happened`. Inside a trial, use the digest's citation
reference as a string. For cross-trial claims use
`{"trial": 1, "event_id": "e123"}` so each reference is checked against its
stated trial. Copy qualified references in full when there are multiple streams.

```json
{
  "case": "", "run_id": "", "head": "",
  "status": "explained|partly_explained|insufficient_evidence",
  "summary": "Two sentences.",
  "trials": [{"trial": 1, "verdict": "P|F|E", "what_happened": "", "evidence": []}],
  "differences": [{"claim": "", "evidence": []}],
  "first_wrong_step": {"stage": "unknown", "claim": "", "evidence": []},
  "hypotheses": [
    {"stage": "unknown", "claim": "", "supporting": [], "contradicting": [], "disproved_by": ""}
  ],
  "code_pointers": ["path:line"]
}
```

See the [worked synthetic investigation](example.md) for the expected depth.
