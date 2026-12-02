# nora-eval reference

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
