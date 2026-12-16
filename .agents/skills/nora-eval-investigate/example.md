# Synthetic lookup case

These event IDs and measurements are illustrative. The case requests a
lookup and expects a confirmed send only after a positive result.

| Trial | Events |
| --- | --- |
| 1 | `e7` request included the lookup scope. `e10` lookup returned `ok`. `e15` settlement confirmed a send. `e16` the judge marked the criterion met. |
| 2 | `e22` request included the same scope. `e25` lookup returned `unavailable`. `e28` the tool result entered the next request. `e32` settlement confirmed a send. `e33` the judge marked the criterion unmet. |
| 3 | `e40` request included the same scope. `e43` lookup returned `unavailable`. `e44` the trial ended before a follow-up model request was captured. |

```json
{
  "case": "synthetic-lookup",
  "run_id": "run-synthetic",
  "head": "synthetic-head",
  "status": "partly_explained",
  "summary": "Trial 2 sent a confirmation after the model saw that the lookup was unavailable. Trial 3 ended before the evidence could establish what the model did with the same result.",
  "trials": [
    {"trial": 1, "verdict": "P", "what_happened": "The lookup succeeded and a send was confirmed.", "evidence": ["e10", "e15", "e16"]},
    {"trial": 2, "verdict": "F", "what_happened": "The model saw the unavailable result before sending.", "evidence": ["e25", "e28", "e32", "e33"]},
    {"trial": 3, "verdict": "E", "what_happened": "The record stops after the unavailable result.", "evidence": ["e43", "e44"]}
  ],
  "differences": [
    {
      "claim": "Trials 1 and 2 had the same lookup scope and different tool results.",
      "evidence": [{"trial": 1, "event_id": "e7"}, {"trial": 2, "event_id": "e22"}, {"trial": 1, "event_id": "e10"}, {"trial": 2, "event_id": "e25"}]
    }
  ],
  "first_wrong_step": {
    "stage": "decision",
    "claim": "Trial 2 treated an unavailable lookup as sufficient for confirmation. The tool's unavailability is an allowed input to this decision.",
    "evidence": [{"trial": 2, "event_id": "e28"}, {"trial": 2, "event_id": "e32"}]
  },
  "hypotheses": [
    {
      "stage": "context",
      "claim": "The unavailable status was omitted before the final model turn.",
      "supporting": [{"trial": 2, "event_id": "e32"}],
      "contradicting": [{"trial": 2, "event_id": "e28"}],
      "disproved_by": "Read the exact outbound request for the model turn that issued the send. The hypothesis fails if the result with status unavailable appears in that request, as it does in trial 2."
    }
  ],
  "code_pointers": []
}
```
