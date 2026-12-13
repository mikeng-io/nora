---
name: nora-eval
description: Confirms a built change to a prompt, doctrine, objective, tool text, gate, routing or model setting with Nora's before/after eval. Find the cause offline first. Use nora-prove-fix for deterministic code fixes.
---

# nora-eval

Start with the [real run](../../../docs/engineering/orchestration.md#run-the-real-thing-first).
Check the eval checkout against the working branch. Show Mike the safe output
before building evaluation tools. Respect spend limits throughout.

For an authorized scored comparison, use the [eval SOP](../../../docs/operations/eval-sop.md).
Use [the measurement contract](../../../docs/engineering/evaluation-measurement.md)
for evidence, binding rules and comparability.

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
   checkout. Follow its procedure for any needed calibration and judge lock
   activation. The operator owns every `approve` command.
4. **Plan each arm.** Use `python -m evals plan` with the SOP's live options,
   explicit request and output-token caps, and the restore check last. Review
   both budgets with the operator. Follow the
   [budget and rerun rules](reference.md#budget-and-reruns).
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
