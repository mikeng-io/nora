---
class: engineering
subject: which tests run automatically on a change and which run on demand
owns: []
---

# Test selection

Five hosted runs cover a change. Each judges its own result; the CI
workflow's `checks` join, Affected's `acceptance` and `pr-metadata` are required to merge
([Merge rules](../operations/github.md#merge-rules)).

| Run | Trigger | Selection | Skipped when |
|---|---|---|---|
| **CI** automatic baseline | every PR and master push | on a PR, static checks and component jobs by changed path; on a master push, every job except `graph-reader-pins` and `codeql-python`; both with the fast backend baseline below | its component is not selected |
| **Affected** | a non-draft PR, on open, push, reopen or ready | the tests the PR's diff affects, sharded; ALL when a dependency record the change needs is missing or selection fails | draft or release PR |
| **Complete** | a master push that changes more than docs or release metadata, the nightly schedule, or manual dispatch on `master` only | every backend test, sharded; it publishes the dependency map, duration and fixture-usage records later selectors read | a push of docs or release metadata only |
| **CI** dispatch, `default` | manual, at any branch or ref | every backend test, plus browser and Ory journeys with longer timeouts | — |
| **CI** dispatch, `named` | manual, with up to 50 failed test IDs | only the named failures, validated against hosted failures, optionally repeated | — |

The fast backend baseline runs unit and domain tests recorded under 0.1
seconds of total JUnit time, setup included, on the newest qualifying master Complete run that
published a record, tests at those levels without a record, and the plumbing
guards. It fails if no qualifying record exists or it collects fewer than 90%
of the recorded fast IDs that still exist; IDs a deletion is proven to remove
leave the denominator. Release PRs use the automatic baseline and never wait for
a full run. Automatic success does not attest to complete acceptance.

The automatic baseline targets three minutes with a five-minute upper bound
([ADR 0038](../adr/0038-bound-automatic-validation-and-run-full-tests-on-demand.md)).
Most component jobs time out at four or five minutes; the browser journey (15),
Affected shards (14, or 20 for ALL) and dispatched runs have their own limits in
the workflows, and are not covered by that target. Hosted elapsed time must be
read back before claiming the target is met. If a component cannot fit, move
that expensive validation to the manual path rather than increasing the budget.

Python CodeQL is on demand through manual CI dispatch; its hosted analysis exceeded
the automatic budget. Other selected security scans remain automatic. A skipped
Python scan is no claim that Python security analysis passed.

Affected and local `make test` read the dependency map Complete publishes; a
dispatched CI run records one for its own run but does not publish it for later
selectors. Local selection is described in the
[test guide](../../tests/README.md), including what `make gate` runs and when
it reuses a receipt. ADR 0038 records the accepted tradeoff: feedback speed over
automatic complete acceptance. Reopen the baseline only with measured escaped
failures or measured budget excess. Model behaviour is evaluated separately
([evaluation](evaluation.md)). A green gate proves neither production health nor
the enabled configuration of a running installation.
