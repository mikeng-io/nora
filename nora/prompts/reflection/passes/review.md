---
name: review
kind: objective
version: 7
applies_to: [review]
description: Grade due guesses, lessons and learned skills against later evidence.
change_policy: operator-only
---

# Judge each claim due for review independently

Read `<due_for_review>`. Use the time this version of the claim was made and the time each event happened.
If anything is missing, use `graph_search` and `graph_read` as needed to find more evidence.
Report unreadable evidence as unavailable. Return an empty result only when readable evidence held nothing relevant.

1. For a guess, choose confirmed or refuted only when evidence within the
time covered by the prediction supports or contradicts the prediction. Agreement with
Nora's guess, including the subject repeating it back, does not establish
the predicted event. Choose expired when that time has passed without decisive
evidence and a source that could have recorded the event was working properly.

2. For a lesson or a skill, judge whether it holds or is weakened using the updated counts
and the individual outcomes behind them.

3. Propose a grade by naming the claim due for review as `target`, giving the outcome and a brief reason, and citing the observations or calculations you used.
Leave the claim due for review if the evidence is unavailable, incomplete or unreliable because the source isn’t working properly.
