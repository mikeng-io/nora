# tests/

What each directory means, so a new test has a home. The reasoning, the
measurements and the war-stories are in `docs/engineering/conventions-rationale.md` under **Test
structure**; this is the map.

A directory names **what makes the test true**, not what the test is about.

| directory | a test here is true because … | needs |
|---|---|---|
| `unit/` | the logic is right; every collaborator is a fake or a value | nothing |
| `contract/` | ONE suite passes against N implementations of a port — the fake and production | Postgres for the SQL ones (module-scoped, truncated between tests) |
| `integration/` | the wired pipeline behaves, through the real composition root | Postgres, real HTTP servers |
| `infra/` | a real adapter agrees with its real backend | Postgres, rustfs, docker |
| `architecture/` | a property of the SOURCE holds — read off the AST, never the runtime | nothing |
| `web/` | the aiohttp control-plane surface answers | an aiohttp test server |
| `domain/` | *legacy, subject-named* — put new pure-logic tests in `unit/` | nothing |
| `.` (this root) | **legacy** — holds no NEW test files; the files here move under R-A (#113) | — |

Three rules, each with a gate under `architecture/`:

- **Where a test lives** (R-A): the table above. The move of the root's files is
  deferred; the container-fixture gate lands with it.
- **Where a test gets its config** (R-B): the `example_config_path` /
  `example_config` fixtures in `conftest.py`, never a path to the repo's own
  `config.toml` or `config.example.toml`. Only a test whose SUBJECT is the
  deployment reads the real file, and it is pinned in
  `architecture/test_config_comes_from_the_template.py`.
- **Where a fake lives** (R-C): a class standing in for a `nora/domain/ports.py`
  port lives in `nora/testing/` and is parametrized into that port's suite under
  `contract/`. Inline classes are local scaffolding — a fault injector, a
  subclass of a shared fake with one twist. Anything else is pinned with a
  reason in `architecture/test_port_fakes_live_in_nora_testing.py`, and the
  list only shrinks.

**When a test exists, and how it is written** — `.agents/skills/nora-test/SKILL.md`
is the procedure. A test exists for a fix (red when reverted), a behavioural
rule, a trust boundary's negative case, a port's contract, or non-trivial logic
— at the cheapest level that can prove it — and not for redundant pass-through
code, framework behaviour, implementation shape, duplicates or speculation. Then: name the
property and prove the test can fail; reuse the
shared fakes, builders and fixtures; one behaviour per test, named as a
sentence; collaborators through `__init__`, with `monkeypatch` only at the
process boundary; time from the fake clock, never a sleep; fakes that behave
like the real thing; three states kept apart; every zero paired with a positive
control; generated data only. A module past about a thousand lines takes no new
group of behaviour.

Shared modules at this level:

- `conftest.py` — the fixtures every directory shares: the Postgres
  testcontainer (`pg_url`, `pg_admin`, `pg_template`), rustfs, the doctrine
  store, the exported-spans provider, the two config fixtures.
- `builders.py` — the ONLY module that constructs or copies a `nora.config`
  object (`override_config`, `make_*`, `copy_example_config`).
- `fakes.py` — doubles that are NOT port implementations (`SinkSender`,
  `FakeClock`, `FixedModelSource`). Port fakes live in `nora/testing/`.
- `fixtures/` — captured data files.

`make test` is incremental; `make test-fast` and `make test-affected` are aliases.
They compare staged, unstaged and untracked changes against HEAD, or the last
commit (HEAD~1) when clean. Only exact generated untracked LFS post-hooks are
ignored. `BASE=<ref>` overrides auto selection. Environment/shared-helper changes,
a missing or unusable dependency record, and selector errors run the full suite;
the command reports its base and scope.
`make test-all` explicitly runs the full serial suite. For a named file/function,
use `uv run python -m scripts.pytest_gate <file-or-node>`.

Selection comes from `scripts/affected_tests.py`, two sources combined: the
recorded dependency map (pytest-testmon, `.testmondata`) answers for `.py`
outside `tests/`; the reader scan answers for everything else, including a
`.py` a test runs only as a subprocess. `nora/` non-`.py`, build and
environment files stay ALL. A missing, corrupt or environment-mismatched
record is ALL, never NONE. Local `make test` and `make gate` fetch the newest matching
`testmon-data` artifact (named for the commit and a hash of `uv.lock`,
`pyproject.toml` and the Python version) via `scripts/testmon_record.py`;
none means ALL.

Run `make test-affected` (or the tests you touched) while iterating. Select
validation by impact on the final candidate; complete acceptance is hosted on
demand, never an automatic local pre-PR gate. `make full-gate` remains an explicit serial full-suite
command (`AGENTS.md`, *Gate commands*).

Automatic CI runs a bounded fast baseline on PRs and master pushes. Backend tests
have a three-minute process budget; automatic jobs have a four-minute limit,
leaving time for classification and the final join within the five-minute target.
A timeout is a failure. The baseline covers unit/domain tests plus CI plumbing guards, except the measured
slow modules listed in `scripts/ci_fast_tests.py`; SQL contracts, integration,
source-wide architecture tests and the complete suite are manual validation.
Dispatch the **CI** workflow at the desired ref to run complete acceptance,
including timing tests and dependency recording. Timing tests are excluded from
the automatic baseline to preserve teardown headroom. Release PRs use the fast checks
and do not wait for a complete run. A green automatic run is not full acceptance.

Python CodeQL is on demand through manual CI dispatch; its hosted analysis exceeded
the automatic budget. Other selected security scans remain automatic. A skipped
Python scan is no claim that Python security analysis passed.

Disposable PostgreSQL reuse:

- `pg_url` remains a fresh migrated database per test, with `DATABASE_URL`
  exported. Dedicated schema/downgrade/database-ownership tests keep it.
- `clean_pg_url` is the ordinary SQL contract/adapter/composition/integration
  fixture. It shares a migrated module clone per worker and exports `DATABASE_URL`.
  Independent engines commit normally; a restart inside a case keeps its data.
  After dependent engines and test-owned background work close, one catalogue-based
  reset clears populated tables plus their FK closure, restores migration seeds
  and changed sequence states, including increments from rolled-back transactions.
  Empty tables are not unconditionally truncated. History capture is disabled
  only in the reset transaction. Schema and triggers are preserved.
  The fixture owns real async engines, including partial construction failures,
  and closes them on their owning loop before reset. A small `_pg_engine_scope`
  dependency keeps that loop alive; lazy SQL/fake fixtures declare it before
  dynamically requesting the URL, without starting Docker for the fake branch.
  A schema change, live old connection or failed reset stops subsequent reuse.
  Deliberate schema/non-row-state cases use `@pytest.mark.fresh_database` to request
  a dedicated migrated clone through the same caller fixtures. `empty_pg_url`
  supplies an actually unmigrated database for bootstrap properties.
- `pg_module_url` opts into one migrated clone per module **per worker**.
  It does not export `DATABASE_URL`. The caller must reset its own tables and
  dispose every engine; it is not a universal rollback or flush fixture.
  Culture, entries and memory-graph contracts retain their existing TRUNCATE
  resets (including the history-capture settings). Migration seeds, sequences,
  history outside those tables and non-row state are not globally reset.
- `record_pg_url` remains the compatibility name for media-fetch/tool-registry
  consumers and delegates to the same complete `clean_pg_url` baseline reset.
- Schema parity uses a module clone for catalogue reads and CHECK probes whose
  SAVEPOINT always rolls back. Deliberate drift still uses scratch databases.
- Make targets use `python -m scripts.pytest_gate`: up to two file-grouped
  workers per job, followed by a serial phase for the timing modules declared in
  that runner. Explicit files/node selectors keep their selection. `TEST_WORKERS`
  defaults to two; use zero or one to reduce concurrency. Full-gate stays serial.
- The runner and direct pytest under `tests/` share a per-user host job limit
  across worktrees. `NORA_TEST_HOST_JOBS` defaults to three. Use one value across
  worktrees while jobs are active. Other suites must use the runner or load its
  plugin. An extra job waits up to `NORA_TEST_WAIT_SECONDS` (default 300).
  `Nora test host busy` means the wait expired. Invalid settings have their own
  errors. Mutation children leave waiting to the mutation runner.
- Ordinary jobs take one slot. Timing jobs, including replays with timing
  tests, reserve all slots up front. Make gates also reserve all slots for
  full runs, an `ALL` selection, or a selector error. Direct parallel pytest
  must exclude timing modules. Workers retain their slots after controller
  exit and generation checks refuse late stale workers. The runner holds its
  slots across both phases. The shared guard also excludes jobs from worktrees
  using the single-job lease protocol.
- Collection-only reads do not acquire the execution lease or start xdist workers;
  the rule-to-test catalogue check can collect during an admitted test job.
- Each requesting worker owns a lazy PostgreSQL container. Its data directory
  lives on a 1 GiB tmpfs at `/var/lib/postgresql`. The server runs with
  `fsync`, `synchronous_commit`, and `full_page_writes` off and
  `max_wal_size` at 128 MB. Testcontainers/Ryuk cleans up disposable
  containers. Pure tests need no Docker.

Each executed runner invocation keeps `nora-test-cost-<generation>.json` in its
worktree's Git directory. It records phase exit status, selected-node digest/count,
outcomes, shared-fixture setup counts and each owned PostgreSQL server's observed
pre-teardown WAL/checkpoints/Docker block writes. Custom database-owner calls are
not inferred from fixture counts. The macOS runner also reads the Docker VM process
before/after; that window includes other daemon services and is not SSD/NAND usage.
It measures the test runner, excluding static checks that preceded it.
An explicit zero block-write reading has status `ok`. A successful stats read
without write entries has status `no_entries` and records zero bytes.
Unavailable counters stay unavailable. On macOS, a valid VM window above
`NORA_TEST_MAX_VM_WRITE_BYTES` (default 512 MiB) exits 2 if the job held all
slots. Otherwise, a recorded excess warns. Worker collection is counted once. Both
functional and serial timing phases share one receipt. Collection-only runs create
neither containers nor a cost receipt. This record includes failures and is separate
from a reusable successful gate receipt; counters never grant a cached PASS.

Local gate receipts:

- `make gate` uses the canonical runner: code/mixed changes run static checks plus
  affected tests; ordinary docs run their reader tests. Canonical in-repository
  `.claude/skills/<name>` links use the linked SKILL.md readers plus the agent-skill
  contract, through the same classification in local gates and hosted CI.
  Missing/redirected links and runtime changes stay broad. Unknown paths/selection
  errors remain broad. README guides under `tests/` are docs; other test/fixture Markdown
  and non-collectible Python helpers remain broad. Only byte-exact regular Git LFS
  post-hooks are excluded from untracked noise; edits, symlinks and tracked hooks
  still count. No arbitrary executable hook is ignored.
- A local successful receipt lives in this worktree's Git directory, outside the
  source tree, with its command, completion time, rc and candidate/context key.
  Only an identical clean HEAD/tree/base, worktree, environment, installed Python
  distributions/files, tools/Git configuration, private input hashes and Docker
  daemon/images/container configuration/state can reuse it. Context must remain
  unchanged during the successful run. Secrets are hashed in memory, never stored
  in the receipt or printed. This is cooperative source acceptance as of the
  recorded run, not a tamper-proof attestation or fresh external-service health.
- Environment directories, PATH entries (including relative/empty entries), and
  the explicit or default tiktoken cache use a private recursive content manifest.
  The total is bounded to 4,096 entries, 64 MiB of file contents and a checked
  two-second traversal/read budget. Enumeration and sizing precede content reads.
  Symlinks, special files, unreadable/changing inputs and exceeded limits reject
  reuse. Filesystem calls can block beyond the checked time budget. Large HOME,
  working or temp directories and ordinary tool paths may therefore always MISS;
  no standard environment directory is silently exempted. Use `gate-reuse` to
  inspect eligibility without accidentally starting another cold gate.
- Dirty trees, unknown untracked files, hidden index flags, external editable
  dependencies, PYTHONPATH overrides, Make command overrides, unavailable context
  and CI do not reuse receipts. Go bridge changes also remain fresh; Go cache
  dependency internals are outside this first Python-acceptance cache.
- `make gate-reuse` checks for a matching receipt only; a miss exits nonzero and
  runs no checks. Use it for a bounded warm readback without accidental cold I/O.
- `make gate-fresh` bypasses reuse. `make full-gate` is always fresh and serial.
  Either invalidates the prior receipt before execution, as does any actual gate
  attempt; failures/interruption never leave the old green receipt reusable.
  Host admission applies before cache lookup and remains held through publication.
- A `REUSED` line means the earlier matched receipt was used, not new passing tests
  or new performance measurements. PR/issue/report updates do not rerun validation.

Selection combines three signals: the reader scan, the static import closure
(what a test file imports — including collection-time imports the record
never sees), and the testmon record (what the test executed — including
dynamic imports the graph cannot see). Neither layer is sufficient alone.
