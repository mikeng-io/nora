---
class: engineering
subject: which tests run automatically on a change and which run on demand
owns: []
---

# Test selection

The automatic backend job has a five-minute timeout. It runs unit and domain
tests recorded under 0.1 seconds of JUnit time on master's latest complete
run, tests at those levels without a record, and the plumbing guards. The
job fails if the record is unavailable or fast-test collection falls below 90%.

Complete acceptance is on demand: dispatch the **CI** workflow at the desired
branch/ref. It runs every backend test, including SQL contracts, integration,
architecture and serial timing checks. It also records the dependency map when
run successfully on master. Release PRs use the automatic baseline and never
wait for a full run. Automatic success does not attest to complete acceptance.

The component classifier still selects Python, frontend, Go and security checks.
Other automatic component jobs are limited to four minutes; classification and the
final join are short overhead. Hosted elapsed time must be read back before
claiming the five-minute overall target is met. If a component cannot fit, move
that expensive validation to the manual path rather than increasing the budget.

Python CodeQL is on demand through manual CI dispatch; its hosted analysis exceeded
the automatic budget. Other selected security scans remain automatic. A skipped
Python scan is no claim that Python security analysis passed.

Local affected-test selection remains the union of the static import graph,
recorded dependency map and reader scan. Missing evidence still selects ALL;
this no longer launches the full backend suite automatically in hosted CI.

[ADR 0038](../adr/0038-bound-automatic-validation-and-run-full-tests-on-demand.md)
records the accepted tradeoff: feedback speed over automatic complete acceptance.
Reopen the baseline only with measured escaped failures or measured budget excess.

`make gate` runs lint, scoped type checks, import contracts and affected tests. The suite
includes real database and container tests; model behaviour is evaluated separately
([evaluation](evaluation.md)). A green gate proves neither production health nor the enabled
configuration of a running installation.
