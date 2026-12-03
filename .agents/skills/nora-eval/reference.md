# nora-eval reference

## Subject inputs

Generate the private config and identity with `subject-config` before
calibration. Keep the pair outside all checkouts and leave the deployment's
files untouched. Supply credentials through the environment for calibration,
plan and run.

After committing the activated lock, generate the pair again in that
checkout so the lesson-check rule sees the locked subject model. Pass the
resulting config to plan and run. Pass the resulting identity and the
deployment's policy to run. Follow the [eval SOP](../../../docs/operations/eval-sop.md#calibrate-and-freeze-the-judge)
for the commands and approval order.

## Budget and reruns

Get fresh, explicit operator authorization for every paid run or rerun,
including calibration, each comparison arm and any repeat after a failure or
fix. An approval file entry records the approved artifact. The operator also
authorizes the invocation and both spend caps. A failed or interrupted launch
consumes its invocation authorization.

The plan's request count is a planning estimate. Set a conservative
`--max-requests` and `--max-output-tokens` for the whole selection before spend.
The transport counts physical attempts, including retries, and reserves output
tokens. Budget exhaustion leaves ERROR trials. Use the retained evidence to
diagnose any failure before requesting another invocation.

## Reading the receipt

Read the three axes separately. A validity ERROR can leave execution
successful while behavior remains unmeasured. UNKNOWN supplies no PASS.
Use the case's binding statistic and report the case and trial counts with
the comparison. A single arm provides no evidence of improvement.

The private run directory holds the plan, receipt and captured events. Read
the plan and lock alongside the receipt when verifying source, judge and spend
claims. Follow the [eval SOP](../../../docs/operations/eval-sop.md#durable-run-evidence)
for retention and disclosure.
