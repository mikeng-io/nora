---
class: engineering
subject: what Nora tests, at which level, which tests a run selects, where each run happens and when it is owed
owns:
  - "run level: local, automatic, affected, named, complete; each with one trigger"
  - "affected set: the tests a change can reach, computed by the selector, never chosen by hand"
  - "fast class: the tests whose recorded hosted cost is under the fast bound"
  - "known-red ledger: the failing or flaky tests master carries, each with an owner and an expiry"
  - "measurement: a claim about the machine (time, volume, throughput) checked outside the suite with a receipt"
  - "test cost budget: the per-test and per-file cost ceilings each test level holds"
---

# Testing

The rule book for tests: what must be tested, where a test lives, which tests a
run selects, where it runs and when it is owed. The directory map and fixtures
are in [tests/README.md](../../tests/README.md); the procedure for writing one
test is the `nora-test` skill; the review checklist is
[code standards](code-standards.md#tests). Each rule below names what holds it,
or says `NOT ENFORCED`.

## 1. A run measures a claim

A run answers one question about one commit: *does this change break what it
can reach?* The selector computes which tests answer it. No person, and no
size of change, chooses "run everything".

| rule | held by |
|---|---|
| A run's selection comes from the selector, never from a hand-written list or a judgement that the change is big. A job that needs a service (Ory, a browser) runs the selected tests that request that service's fixture. | `test_ci_has_no_hand_selection` |
| A run reports what it selected, why, and what it did not run. A skipped test claims nothing. | `test_runs_report_their_selection` |
| A timeout, a collection error or a selector failure is a failed run, never a pass. | `test_ci_plan`; `scripts.ci_plan verify` |

## 2. What must be tested

A test exists for one of these, at the cheapest level that can prove it:

| change | the test |
|---|---|
| a fix | the one that goes red with the fix's production line reverted |
| a behavioural rule, design invariant or acceptance statement | one named test per rule, listed in `RULE_TESTS` |
| a trust boundary: scope, disclosure, egress, credentials, fail-closed | the negative case: what must not happen, does not |
| a new implementation of a port | a parametrization of the port's contract suite |
| non-trivial logic: a branch, a computation, a state transition | the smallest test that fails if it breaks |

No test is written for pass-through code, data classes, what the type checker
proves, a library's own behaviour, implementation shape, a behaviour another
test already proves at the level that matters, or a speculative case.

**Not a test:**

| claim | where it is checked |
|---|---|
| a quantity of the machine: wall time, latency, throughput, write volume, behaviour at production scale | a measurement (§6) |
| model behaviour | an eval (`nora-eval`) |
| a deployment is live and healthy | a read-back (`nora-readback`) |

Held by: `nora-test` step 0 and review; `NOT ENFORCED` by a check.

## 3. Levels and their cost

A test lives at the lowest level that can make it true (directory map:
[tests/README.md](../../tests/README.md)). Each level has a cost budget,
measured on the hosted runner by every complete run:

| level | per test | per file |
|---|---|---|
| `unit/`, `domain/` | 0.5 s | 30 s |
| `architecture/`, `contract/`, `web/`, root | 2 s | 60 s |
| `infra/` | 5 s | 60 s |
| `integration/` | 10 s | 120 s |

A test over budget is made cheaper, moved to the level its cost says it is, or
turned into a measurement. The exceptions are a shrink-only baseline; a new
entry needs the reason it cannot be cheaper.
Held by: `scripts.test_budget` on each complete run, against `tests/budget_baseline.json`.

## 4. Run levels

| level | runs | where | when it is owed | bound |
|---|---|---|---|---|
| **local** | static checks on the changed files; the tests the change adds or edits; the affected set when its recorded cost fits the local bound | the worktree, under the host lease | before every push | 10 min |
| **automatic** | static checks, including the checks that read only a change's changed lines; every test in the fast class; the plumbing guards | hosted | every push to a PR; every push to `master` | 5 min, a timeout fails |
| **affected** | the affected set against the PR's base, minus tests that already passed with unchanged inputs on an earlier run of this PR, sharded by recorded cost | hosted | every push to a PR that is ready for review; on demand on a draft | 15 min wall |
| **named** | test ids that failed in a hosted run of this branch or of `master`, or are in the ledger, or their files or worker context; at most 50, repeated at most 50 times (§7) | hosted; locally any id may run | on demand, to chase a failure | 10 min |
| **complete** | every test | hosted, sharded | after each merge to `master` that changes code, and nightly | 20 min wall |

- The affected and complete runs use as many shards as their recorded cost
  needs to stay within their bound. When the selector correctly returns
  everything (a lock-file change), the affected run is the size of a complete
  run and is still the affected run; its bound is the complete bound.
  Held by: the shard planner in `scripts.ci_plan`; `test_ci_plan`.
- The named level takes only ids that already failed (on this branch, on
  `master`, or in the ledger), so it cannot be pointed at the suite in pieces.
  Held by: the named-level input check; `test_ci_plan`.
- The **fast class** is every test whose recorded hosted duration is under
  0.1 s, from the latest complete run on `master`; a test with no record is in
  it until a run records it.
  Held by: `scripts.ci_fast_tests`; `test_ci_backend_acceptance`.
- A PR other than a release PR merges on a green **affected** run at its head.
  A PR never dispatches a
  complete run; the workflow offers none on a PR ref.
  Held by: the required `acceptance` check; `test_complete_runs_only_on_master`.
- A release PR (the version bump `scripts.ci_plan` recognises) runs no
  affected run: it runs the automatic level and waits for a green complete run at its base commit, so
  nothing the affected set missed is released.
  Held by: `scripts.ci_plan release`; `test_release_waits_for_the_complete_run`.
- The complete run is where the selector is checked. It writes the dependency
  record, the duration record and the escape report (§5).
  Held by: `test_ci_backend_acceptance`.
- No local command runs the complete suite. `make gate` runs the local level.
  Held by: `test_make_has_no_full_suite_target`.
- What local runs before a push is `NOT ENFORCED`; the PR's Gate section names
  it and review reads it.

## 5. The selector

The affected set is the union of four sources, each used for what it can see:

| source | sees | from |
|---|---|---|
| static import closure | every module a test imports, directly or through a test helper, at collection time | the import graph of production and test modules |
| fixture map | every module a `conftest.py` fixture reaches, attributed to the tests that request that fixture: by argument, through another fixture, by `usefixtures`, or by `request.getfixturevalue` with a literal name (an `autouse` fixture: every test in its directory) | the fixture definitions and the test sources |
| recorded execution | every line a test executes, including dynamic imports | the dependency record written by the latest complete run on `master` |
| reader scan | every file a test reads as data | the test sources |

- A shared test helper is a node in the import graph, not a reason to select
  everything. A module reached through a `conftest.py` selects by the fixture
  map, because the record attributes a session or module fixture only to the
  first test that ran it.
- A module whose names a `conftest.py` uses outside a fixture body (a
  collection hook, a parametrization, module-level code) can change what is
  collected without running in any test: it selects every test under that
  `conftest.py`'s directory. So does a test that calls `request.getfixturevalue`
  with a computed name, for every fixture in scope.
- A migration selects every test that requests a database fixture.
- Everything is selected only for:
  - a change to the environment: `uv.lock`, `pyproject.toml`,
    `.python-version`, `Makefile`, a `Dockerfile`, `docker-compose.yml`,
    `alembic.ini`, the workflows and their local actions, `.githooks/`, or a
    `conftest.py`;
  - a change to a non-Python file under `nora/` (doctrine, skills and prompts
    are opened at a path computed at run time);
  - a deleted or renamed test, or an agent-skill link that is not canonical;
  - a missing record.

  A missing record is a defect of the complete run, not a normal state. A
  changed test helper (`tests/builders.py`, `tests/fakes.py` and the like)
  selects the tests that import it, like any other module.
- The record is written by every complete run on `master`, including one with
  failures; a test that failed is always selected. It is keyed to the lock
  file and the Python minor version; fetching it rewrites the record's own
  environment row to the local interpreter once those match, so a local
  checkout reads the hosted record instead of selecting everything.
- **Escapes are counted.** Each complete run lists every failing test and
  whether the merged PR's affected set included it. An escape is a selector
  defect, fixed with a test in `test_affected_tests`.

Held by: `test_affected_tests`; `test_testmon_selection`; the escape report.

## 6. Measurements

A measurement checks a quantity of the machine: how long, how much, how fast,
at what scale. It is not a test, because its answer depends on the runner, the
load and the data volume, not only on the code.

- It lives in `measurements/`, outside `tests/`, and the suite never collects it.
- It runs by name, locally or through the **Measure** workflow, and writes a
  receipt: commit, runner, inputs, the measured numbers, the threshold and the
  verdict.
- A claim that cites a measurement links the receipt. A measurement is owed when
  the change touches what it measures; the selection report names it, and the PR or
  review runs it.
- The correctness half of a timing claim (a deadline fires, a budget is
  enforced) stays a test, on a fake clock.

Held by: `test_tests_assert_no_wall_clock`; `test_measurements_are_not_collected`. Running an owed measurement is review,
`NOT ENFORCED` by a check.

## 7. Results and the known-red ledger

A run's result is **green**, **red**, or **unavailable** (cancelled, timed out,
not collected). Unavailable is never green.

`tests/known_red.toml` lists every test that fails on `master`: its id, `red` or
`flaky`, its failure signatures (exception type and failing line), the issue
that owns it, the date it was added, which never changes, and an expiry at most
fourteen days after that date. Only a complete run on `master` adds an entry.

- An entry **covers** a failure only when the failure has one of its recorded
  signatures. The same test failing another way is red.
- A `flaky` entry covers only in a run whose change does not reach that test.
  When the change reaches it, a failure blocks if it repeats on a rerun of the
  failed shard.
- Any other failure that passes on a rerun of its shard at the same commit is
  noise, and the rerun stands only when the change does not reach that test.
  When it does, the failure blocks if it repeats; a one-off is still recorded.
  Every noise event is in the run report, and a test with noise on two runs
  within fourteen days enters the ledger as `flaky`.
- An expired entry fails the ledger check in the automatic level, so every
  PR's automatic check is red until the test is fixed, or deleted by the owner's decision. A PR
  that removes expired entries and adds none passes that check, so two entries
  expiring together never block each other's fix.
- The complete run reports each entry that passed on its last three runs; the
  owner removes it.
- A flaky test is never retried inside the test.

Held by: `scripts.ci_plan verify`; `test_known_red_entries_are_owned_and_dated`;
the run report's noise count. Removal after three green runs is by the owner,
`NOT ENFORCED` beyond the report.

**Chasing a failure that only reproduces on the hosted runner** uses the named
level, never a complete run, in this order:

1. the test alone, repeated twenty times;
2. its file;
3. the tests its worker ran before it, in the same order, from the run's report;
4. any of the above under CPU load.

A fix states which rung reproduced the failure, and a paired control is red
without the fix. No sleep, retry, widened bound or skip. Held by: the named
level's inputs; the rung and the paired control are review, `NOT ENFORCED` by a
check.

## 8. How a test earns and keeps its place

A test earns its place when:

1. it answers a row of §2;
2. it is shown to fail: by hand when written (`nora-test` step 5), and its
   file is the target of at least one mutation row in `scripts/mutations/`;
3. it fits its level's budget (§3);
4. it is green on `master`, or in the ledger with an owner.

It loses its place when:

- the behaviour it guards is removed;
- its mutation row no longer turns it red: it is fixed or deleted;
- another test proves the same thing at the same or a lower level and cost:
  the costlier one goes;
- it exceeds its budget with no baseline entry;
- its ledger entry expires.

Every complete run ranks test files by cost. The audit takes them from the top:
a costly file without a current mutation proof is checked first.

Held by: `test_every_test_file_has_a_mutation_row`, against a shrink-only
baseline of the files that have none; `scripts.test_budget`. Duplicates are
found by the audit and review; `NOT ENFORCED` by a check.

## 9. When a test fails

A failing run hands back its failing ids, their messages and its artifacts.
Those are the input to the next step; another run is not.

1. **Classify each failure before touching code.** The run report does this:
   - *covered by a ledger entry* (§7): not this change's; carry on;
   - *in the affected set*: this change's until shown otherwise;
   - *a collection error in the code or the tests*: red, this change's;
   - *a runner, container or service failure*: unavailable, not red. Rerun the
     failed shard once; a repeat is an infrastructure defect, filed with its
     cause.
2. **Reproduce by id.** Run the failing ids locally. If they pass locally, climb
   the named-level ladder (§7). Do not push to find out.
3. **Fix against the ids.** Change the code, or the test when the change
   intends the new behaviour (the test is updated in the same PR, never
   loosened). Rerun only those ids until green, then push. The next affected
   run reruns those ids plus whatever the fix touched.
4. **Stop at the third failure.** A test that is still red after two fix
   attempts on one PR is not fixed by a third push. Stop, find the root cause
   (`nora-diagnose`), and report it. The run report counts consecutive red runs
   per test id on the PR and marks the third.

Held by: the run report's classification and attempt count; review. Stopping
at the third attempt is `NOT ENFORCED` beyond the report.

## 10. Building against tests

- Never dispatch a run to find out what fails. The failing ids from the last run
  are the input to the next fix.
- A test that fails on `master` is a bug now: it is fixed, or entered in the
  ledger with its cause, before work ships on top of it.

Held by: no complete run on a PR ref; the hosted named level accepts only ids
that already failed; the affected level's incremental selection. An unledgered failure on
`master` is a red complete run (§7); that later work waits for it is
`NOT ENFORCED` beyond that red run.

## Ownership

| subject | owner |
|---|---|
| these rules | this file |
| directory map, fixtures, databases, the host lease | [tests/README.md](../../tests/README.md) |
| writing one test, step by step | `nora-test` |
| the commands to run each level and read their exit codes | `nora-land` |
| the review checklist for a test | [code standards](code-standards.md#tests) |
| proving one fix | `nora-prove-fix` |
| model behaviour | [evaluation](evaluation.md) |
