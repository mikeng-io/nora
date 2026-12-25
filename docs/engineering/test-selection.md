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
| **Complete** | a master push that changes more than docs or release metadata, the nightly schedule, or manual dispatch on `master` only | every backend test, sharded; it publishes the dependency map, duration and fixture-usage records later selectors read | a push of docs or release metadata only; a push that a newer one includes, while another full run is at work |
| **CI** dispatch, `default` | manual, at any branch or ref | every backend test, plus browser and Ory journeys with longer timeouts | — |
| **CI** dispatch, `named` | manual, with up to 50 failed test IDs | only the named failures, validated against hosted failures, optionally repeated | — |

A shard starts its longest files first, by recorded time. The few files listed in
`scripts/pytest_order.py` also share their tests among its workers, so a test there must pass
without the others of its file and use no fixed Docker name or address.

A pull request of text alone, Markdown that neither Nora nor a service reads, runs no
code tests: `contracts` runs only the text checks (`TEXT_CHECKS` in
`scripts/affected_tests.py`), and Affected runs a test only when the record shows it
opened a changed page or listed the folder of a new one. A test newer than the record
goes by what it names.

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
Affected shards (14, or 20 for ALL), Complete shards (18) and dispatched runs have their own limits in
the workflows, and are not covered by that target. Hosted elapsed time must be
read back before claiming the target is met. If a component cannot fit, move
that expensive validation to the manual path rather than increasing the budget.

Python CodeQL is on demand through manual CI dispatch; its hosted analysis exceeded
the automatic budget. Other selected security scans remain automatic. A skipped
Python scan is no claim that Python security analysis passed.

## What a path reaches

Affected runs a test only when the diff reaches it, and a component job only when
the diff hits its paths. A path that nothing reaches runs nothing.

| Changed path | Tests it reaches |
|---|---|
| a test file | itself, and the tests that import it |
| `.py` under `nora/`, `evals/`, `scripts/` or `deploy/` | the tests that ran a changed block; when import-time code changed, also every test that ran the file, the tests that import it and the ones that ran a module importing it |
| a test helper | the tests that import it or use its fixtures |
| a migration | the tests that use the database, and the ones that list the migrations |
| any other file | the tests that opened it, or that name it; a document named in a test does not reach the tests that borrow that test's helpers |
| an added or deleted file | also the tests that listed its directory |
| every path | the `tests/architecture/` checks that read the tree through git |

A change of documents alone leaves out two slow tests that read no document:
`_NOT_DOCUMENT_READERS` in `scripts/affected_tests.py`.

These run every test: `pyproject.toml`, `uv.lock`, `.python-version`, `Makefile`,
`alembic.ini`, `.github/actions/`, a `conftest.py` the suite loads, a data file under
`nora/` that no recorded test opened, and a missing or unreadable record unless the diff
holds only documents, tests and test data.

A record matches one set of dependencies, so for a while after a dependency change merges none
matches. A diff that changes no recorded Python then uses the last record made before that
change, because a package update does not change which files a test opens. Any other diff runs
every test until Complete publishes a new record.

Import-time code is everything a module does while it loads. A changed function counts
as import-time code when its docstring changed, because a tool's docstring is prompt
text, or when its module or a direct importer uses it while loading.

The record is from an earlier master run, so other changes have merged since. They
are not in the diff and select nothing. A test newer than the record goes by its
imports. A test that is red on master is not rerun for an unrelated change.

A miss is possible: code reached two or more imports away through a changed constant
is not followed. Complete runs every test after the merge and catches it. A red Complete run
of a push reports each failed test as selected or `ESCAPED`: whether the change since the last
push that had its own full run, with the records its base had, would have run it. It says `unavailable` when that is unknown. A test that was already failing, or that fails at
random, can show as `ESCAPED`: check the runs before it counts against the selection.

A component job runs on a pull request for its own folder and for what its build or tests read
elsewhere, as `scripts/ci_plan.py` lists. That file also lists the paths no component reads, such
as a Dockerfile or `docker-compose.yml`. The security scanners go by the kind of file, in every
folder. A path in no list starts every job. All but the last run on every
master push.

## Records and limits

Affected and local `make test` read the dependency map Complete publishes; a
dispatched CI run records one for its own run but does not publish it for later
selectors. Local selection is described in the
[test guide](../../tests/README.md), including what `make gate` runs and when
it reuses a receipt. ADR 0038 records the accepted tradeoff: feedback speed over
automatic complete acceptance. Reopen the baseline only with measured escaped
failures or measured budget excess. Model behaviour is evaluated separately
([evaluation](evaluation.md)). A green gate proves neither production health nor
the enabled configuration of a running installation.
