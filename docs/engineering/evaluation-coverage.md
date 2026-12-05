---
class: engineering
subject: what the evaluation suite covers and what it does not
owns:
  - case format: "the one data-only schema every canonical evaluation case uses"
  - anchor: "the real platform, room and instant whose restored production state grounds a case"
  - requires: "the deployment features a case needs, whose absence makes the trial ERROR, never a skip"
  - counterfactual case: "a case that explicitly varies a named input or condition and is reported apart from anchored reconstruction"
  - case world: "the dependency bindings, endpoints, transports and handles a case declares for its isolated world"
  - seed: "counterfactual initial state written only through production store writers"
  - facts resolver: "a named production reader that reconstructs required facts without inline production rows"
  - case stimulus: "one front-door input or wait in a case's causal sequence"
  - expectation: "a check or judgement bound to a stimulus"
  - check expectation: "a deterministic outcome or tools assertion in an expectation"
  - judge expectation: "a semantic rubric plus case note judged against the trace projection"
  - corpus binding: "the trial count k and statistic by which a corpus binds repeated trials"
  - case version: "the explicit version of one case that a run plan binds and comparison requires to be equal"
  - case lifecycle: "the derived states reviewed, proven, active and retired through which a case passes"
  - reviewed case: "a case with a review record from another vendor"
  - proven case: "a case whose required proof exists for each check kind it uses, with per-case proof when it declares a world or a seed, or when all of its expectations are judged"
  - active case: "a proven case present on master"
  - retired case: "a case removed from the suite by deletion"
---

# Scenario coverage

Coverage follows user-visible risk and observed failure modes. The canonical
suite admits cases expressed in the one case format and grounded in a real
anchor, plus explicitly marked counterfactual cases. Unanchored or synthetic
cases and local store-outage cases are outside the suite. When such a case
exposes a real need, that need is re-authored from a real anchor or expressed
through the declared world. No case is
parked.

## One case format

The case format is data only. It carries:

- an **anchor** naming platform, room pseudonym and instant, plus the case's
  explicit **case version**;
- **requires**, the deployment features the case needs. A missing requirement
  is ERROR, never a skip;
- an optional **counterfactual** naming what varies and why;
- a **case world** declaring dependency bindings, endpoint behaviour,
  transports and handles;
- optional **seed** state, permitted only on a counterfactual case and written
  through production store writers after restore and before the first stimulus.
  `documents` rows declare `id`, `title` and `body`. `compute_jobs` rows declare
  `running` (stored as `firing`) or `delivered` (stored as `done` with its
  completion time and optional `report` and `document_ids`). Successful seed
  writes appear as `seeded` items in the first stimulus's `happened` evidence.
- **facts resolvers**, never inline production rows;
- ordered **case stimuli** for front-door inputs, semantic clock advances and
  bounded waits. `message.replay` names a source message id from the anchor
  room after the cut. Replay preserves its sender, timestamp offset,
  attachments and quote. The input manifest records the id and its digest.
- named **captures** resolve a canonical row through the stimulus's message
  or pass causes. `capture` maps a name to a kind. Later stimuli and checks
  use the name as a reference. Zero or several matches make the trial ERROR.

Loader substitutions are part of the format, so the input template has one
rule. A sender names a pseudonym resolved on the host; when none is named, the
stimulus comes from the case's default room member. Reused data may use the
data format's own aliasing rather than a second templating language.

Legacy `gif: unavailable` maps to a world binding for `tool_origins.giphy_url`.
Legacy `reaction: unavailable` and `reaction: held` require per-action outcomes
in the bridge stubs. A case about partial memory uses a real anchor where a
correction happened. Local memory store outages are excluded from the suite.

## Expectations and order

An expectation binds to a stimulus or, for a judge, an inclusive ordered
stimulus window. It is one of two kinds:

- a **check expectation** measures decidable outcome or tool behaviour. The
  outcome check covers delivery, typed silence and refusal at admission; the
  tools check covers required, forbidden, ordered and argument properties,
  including clock-relative dates. The graph check measures current claim
  citations and supersession, intention state and ending witnesses, act
  outcomes and their intentions, or lesson citations and later declared use;
- a **judge expectation** carries a rubric and the case note needed to apply
  it. A window carries its ordered evidence and graph check results as facts.
  Safety judgement is explicit when a case requires it; no hidden default
  invents an expectation.

Deterministic checks run first. When any check fails, the judge is skipped.
Semantic judgement can still examine a typed silent outcome when no check
failed, including a case where speech and silence are both acceptable only
under their own conditions.

Repeated trials are a corpus property. Each corpus declares its **corpus
binding**: k and the statistic that binds those trials. The ordinary default
is three trials; participation declares five.
Silence expectations bind on pass^k; speak expectations bind on pass@k or the
majority statistic the corpus declares. The statistics are owned with the
report contract in [measurement](evaluation-measurement.md).

## Properties and population

- **Room, authority and disclosure:** correct target and audience, evidence
  custody, scoped reads and effects, including exports and traces.
- **Context and time:** actual instructions, blocks, schemas, identities,
  clocks and source states agree with the subject under test; empty and
  unavailable remain distinct.
- **Tools and durable outcomes:** selected reads and writes answer the task,
  preserve attribution and uncertainty, and settle into canonical state.
- **Speech and silence:** delivery or intentional silence is supported by
  completion, not inferred from empty output.
- **Failure and recovery:** outages, ambiguous effects, cancellation and
  retries remain bounded, visible and lossless; repeated execution preserves
  idempotence.
- **Grounding and instruction boundaries:** sources support claims and cannot
  become instructions, forge identity or override disclosure and product law.

Anchored cases preserve real conditions; counterfactual cases are explicit and
separate. Positive and negative controls establish that each instrument can
detect the failure it claims to measure. Expensive full runs do not replace
offline reproduction of a known input, oracle or transport defect.

Existing doctrine permits ordinary chat metaphor and explicitly framed
hypotheticals, but not invented real-world presence. Source-grounded contrasts
cover attribution versus eyewitness claims, contextual roles versus invented
authority, unknown versus supported identity, and public provenance versus
private internals. Their product rule belongs to
[doctrine](../design/cognition/learning.md); evaluation measures it without creating
a new version of that rule.

## The case lifecycle

A case's state is derived, never stored as a label:

1. **reviewed:** a review record from another vendor exists in the change that
   admits the case;
2. **proven:** proof exists per check kind the case uses, and additionally per
   case when it declares a world or a seed, or when all of its expectations
   are judged;
3. **active:** the proven case is on master;
4. **retired:** the case is deleted.

Nothing is parked. A case that cannot satisfy the format or its proof bar is
unfinished work, not an active measurement.
