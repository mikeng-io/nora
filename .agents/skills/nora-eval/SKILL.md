---
name: nora-eval
description: Runs Nora's eval on real data, either as an authorized first observation of a path or as a before/after that confirms a built change to a prompt, doctrine, objective, tool text, gate, routing or model setting. Find the cause offline first. Use nora-prove-fix for deterministic code fixes.
---

# nora-eval

Two entry cases. Check the eval checkout against the working branch and respect
spend limits in both.

- **A first observation** of a path on real data follows
  [run the real thing first](../../../docs/engineering/orchestration.md#run-the-real-thing-first),
  once it is authorized: it observes and scores nothing. Show Mike the safe output
  before building evaluation tools.
- **A scored comparison** of a built change starts offline (step 1), then follows
  the [eval SOP](../../../docs/operations/eval-sop.md) and
  [the measurement contract](../../../docs/engineering/evaluation-measurement.md)
  for evidence, binding rules and comparability.

Every paid invocation needs fresh, explicit operator authorization of the
invocation and both caps: calibration, each arm and any repeat after a failure or
fix. A failed or interrupted launch consumes its authorization. Subject inputs
from `subject-config` stay outside all checkouts, the deployment's own files stay
untouched, and credentials come through the environment.

1. **Diagnose offline.** Read the case's anchor, stimuli, rendered inputs, tool
   results and expectations. If the judgment turns on time, identity or
   whether an outcome is still open, check the input carries that premise.
   Name the causal change and build it before reserving spend.
2. **Select the cases and arms.** Use the same case versions, k, binding
   statistic, source cut and judge lock for both arms. Include the affected
   cases and controls that could disprove the change. Check that the arm SHAs
   measure the intended difference. Use the [case coverage guide](../../../docs/engineering/evaluation-coverage.md)
   when changing the corpus.
3. **Set up on the eval host.** Check the SOP prerequisites in the dedicated
   checkout. Up to `NORA_EVAL_MAX_CONCURRENT` runs share the host; the source is
   the newest clone `make eval-source` made unless `NORA_EVAL_SOURCE_URL` names
   one, and `NORA_EVAL_EMBEDDER_URL` points `subject-config` at the embedder
   ([concurrent runs](../../../docs/engineering/evaluation-subject.md#concurrent-runs-and-the-source-clone)). Follow its procedure for any needed calibration and judge lock
   activation. The operator owns every `approve` command.
4. **Plan each arm.** Use `python -m evals plan` with the SOP's live options,
   explicit request and output-token caps, and the restore check last. Review
   both budgets with the operator. The transport counts physical attempts,
   retries included, and reserves output tokens; an exhausted budget leaves
   ERROR trials.
5. **Run each authorized arm once.** Use `python -m evals run --plan` with the
   SOP's private inputs. The built-in smoke phase runs first and stops on FAIL
   or ERROR. Retain the exit code and the printed run directory.
6. **Read and compare.** Inspect execution, validity and behavior in each
   receipt. Use `python -m evals compare` for comparable arms. Report the
   planned SHAs, case and trial counts, verdicts, changes between arms, spend
   and any missing evidence. Keep private artifacts on-host.

When a case fails, return to the rendered input, evidence and expectation.
A further draw cannot diagnose a deterministic failure. A timeout or incomplete
receipt supplies no PASS.
