---
class: engineering
subject: which tests run automatically on a change and which run on demand
owns: []
---

# Test selection

Five hosted runs cover a change, and a sixth looks for unreliable tests. Each judges its own result; the CI
workflow's `checks` join, Affected's `acceptance` and `pr-metadata` are required to merge
([Merge rules](../operations/github.md#merge-rules)).

| Run | Trigger | Selection | Skipped when |
|---|---|---|---|
| **CI** automatic baseline | every PR and master push | on a PR, static checks and component jobs by changed path; on a master push, every job except `graph-reader-pins`, `codeql-python` and `ory-journey`, whose files Complete runs, and on the commit of a release only the text checks; both with the fast backend baseline below. `portal-static` retries a failed Vitest case once (`--retry 1`) | its component is not selected |
| **CI** scheduled scans | nightly | the four CodeQL scans (including `codeql-python`) on `master`, with 30-minute timeouts | — |
| **Affected** | a non-draft PR, on open, push, reopen or ready | the tests the PR's diff affects, sharded; ALL when a dependency record the change needs is missing or selection fails | draft or release PR |
| **Complete** | a master push that changes more than docs or release metadata, the nightly schedule, or manual dispatch on `master` only | every backend test, sharded, on the schedule and on dispatch; a push leaves out the [tests of our own tools](#tests-of-our-own-tools). A shard with one to five failed tests reruns only those exact node IDs once in one process without rewriting its records: a pass counts as green `Noise` (recorded in the summary and `backend-noise` artifact for candidate history), while a repeat failure or skip stays red, and a test that ends attempt 1 failed and fails again on attempt 2's first pass stays red even if attempt 2's retry passes. It publishes the dependency map, duration and fixture-usage records later selectors read | a push of docs or release metadata only; a push that a newer one includes, while another full run is at work or an older one is about to be. The newest push's run stops those between it and the oldest at work |
| **Night** | nightly, or manual | every backend test and the web app's (with no retries), on machines kept busy (`scripts/ci_night.py`), where a limit of at most a second has passed at once (`tests/limits.py`). It finds a test whose result depends on the machine and says so in the CI health channel, when one is configured (`DISCORD_CI_HEALTH_WEBHOOK`), never the release channel; each one is repaired at its cause. One quiet machine measures what the graph's reads cost (`test_graph_query_wall_time.py`), which no other run does. Nothing waits for it | — |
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
leave the denominator. A release PR changes only the version, so when
CI and Complete passed on the code under it, by the rule that starts a release, it runs the text
checks alone, and so does the commit it leaves on master; otherwise it uses the automatic baseline. It never waits for a full run. Automatic success does not attest to complete acceptance.

The automatic baseline targets three minutes with a five-minute upper bound
([ADR 0038](../adr/0038-bound-automatic-validation-and-run-full-tests-on-demand.md)).
Most component jobs time out at four or five minutes; the browser journey (15),
Affected shards (14, or 20 for ALL), Complete shards (18) and dispatched runs have their own limits in
the workflows, and are not covered by that target. Hosted elapsed time must be
read back before claiming the target is met. If a component cannot fit, move
that expensive validation to the manual path rather than increasing the budget.

Python CodeQL runs on the nightly CI schedule and on manual CI dispatch; its hosted
analysis exceeded the automatic PR and push budget. Other selected security scans
remain automatic. A skipped Python scan on a PR or push is no claim that Python
security analysis passed.

## What a path reaches

Affected runs a test only when the diff reaches it, and a component job only when
the diff hits its paths. A path that nothing reaches runs nothing.

| Changed path | Tests it reaches |
|---|---|
| a test file | itself, and the tests that import it |
| `.py` under `nora/`, `evals/`, `scripts/` or `deploy/` | the tests that ran a function whose body changed, or one that uses a name whose value changed; the tests that import that name; the tests with a fixture that ran such a function |
| a test helper | the same, by the names the tests and fixtures use |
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

`scripts/affected_names.py` compares the two versions of a file by name, not by line. A new
function, constant or import changes nothing that was there, and neither does a function's place
in the file. A new name selects only the tests that import its module whole, and a new method the
tests that import its class, because such a test may list what is there. A changed constant, class or signature is followed through every function and
constant that uses its name, in its own module and in the ones that import it. So is a function
that code calls while a module loads, and one whose docstring changed, because a tool's docstring
is prompt text. When top-level code that names nothing uses a changed name, or either version
cannot be read, every test that ran the file or a module importing it counts.

The record is from an earlier master run, so other changes have merged since. They
are not in the diff and select nothing. A test newer than the record goes by its
imports. A test that is red on master is not rerun for an unrelated change.

A miss is possible: a name built at run time is not followed, nor is a changed class handed to a
test that names neither it nor a function that makes it. A method or property added to a class
selects only the tests that import that class: one that forbids it on an object a store made is
not selected. Complete runs after the merge and catches it. A Complete push run
with any failed test (including one that passed its in-shard retry and ended green as `Noise`) reports each failed test as selected or `ESCAPED`: whether the change since the last
push that had its own full run, with the records its base had, would have run it. It says `unavailable` when that is unknown. A test that was already failing, or that fails at
random, can show as `ESCAPED`: check the runs before it counts against the selection.

A component job runs on a pull request for its own folder and for what its build or tests read
elsewhere, as `scripts/ci_plan.py` lists. That file also lists the paths no component reads, such
as a Dockerfile or `docker-compose.yml`. The security scanners go by the kind of file, in every
folder. A path in no list starts every job. All but the last run on every
master push.

## Tests of our own tools

The slowest tests of a tool around Nora, the evaluation runner and the test selector, run in the
night. A fault there costs a repeated run, and nobody who talks with Nora meets it.
They hold back only a change that can break them: a pull request that touches the tool's code, a
test module they import or what every test depends on. Any other pull request leaves them out and its
plan says how many, and so does the Complete run of a push, which a release waits for. The nightly
Complete runs them all. `scripts/tool_tests.py` names each file and the code of its tool, so a new
test holds back every change until somebody adds it there.

A file belongs there only when a fault it catches cannot reach a person or the host. One that is
the only test of a part of Nora, or of what a release installs, stays out of it.

After such a push the record holds none of these tests, so a change to the tool runs all of its
tests by name.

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
