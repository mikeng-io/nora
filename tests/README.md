# tests/

What each directory means, so a new test has a home. The reasoning, the
measurements and the war-stories are in `docs/engineering/conventions-rationale.md` under **Test
structure**; this is the map.

A directory names **what makes the test true**, not what the test is about.

| directory | a test here is true because … | needs |
|---|---|---|
| `unit/` | the logic is right; every collaborator is a fake or a value | nothing (a few existing files still request Postgres or start an HTTP server; they belong under `integration/` or `infra/`) |
| `contract/` | ONE suite passes against N implementations of a port — the fake and production | Postgres for the SQL ones (fixture: *Test PostgreSQL* below) |
| `integration/` | the wired pipeline behaves, through the real composition root | Postgres, real HTTP servers |
| `infra/` | a real adapter agrees with its real backend | Postgres, rustfs, docker |
| `architecture/` | a property of the SOURCE holds — read off the AST, never the runtime | nothing |
| `web/` | the aiohttp control-plane surface answers | an aiohttp test server |
| `domain/` | *legacy, subject-named* — put new pure-logic tests in `unit/` | nothing |
| `.` (this root) | **legacy** — holds no NEW test files | — |

Three rules, with gates under `architecture/`:

- **Where a test lives** (R-A): the table above. Its gate checks only that the
  root takes no new files; the rest of the table is held by review.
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
is the procedure, and the [code standards](../docs/engineering/code-standards.md#tests)
are what a reviewer checks. A test module is held to the same 800-line file
budget as source ([size](../docs/engineering/code-standards.md#documents-and-comments)):
split it before a new group of behaviour would pass that.

Shared modules at this level:

- `conftest.py` — the fixtures every directory shares: the Postgres
  databases (`pg_url`, `pg_admin`, `pg_template`), rustfs, the doctrine
  store, the exported-spans provider, the two config fixtures.
- `builders.py` — the ONLY module that constructs or copies a `nora.config`
  object (`override_config`, `make_*`, `copy_example_config`).
- `ports.py` — `lease_port()`, for a port number that something else binds later.
- `fakes.py` — doubles that are NOT port implementations (`SinkSender`,
  `FakeClock`, `FixedModelSource`). Port fakes live in `nora/testing/`.
- `fixtures/` — captured data files.

`make test` is incremental; `make test-fast` and `make test-affected` are aliases.
They compare staged, unstaged and untracked changes against HEAD, or the last
commit (HEAD~1) when clean. Only exact generated untracked LFS post-hooks are
ignored. `BASE=<ref>` overrides auto selection. Environment changes,
a missing or unusable dependency record, and selector errors run the full suite;
the command reports its base and scope.
`make test-all` explicitly runs the full serial suite. For a named file/function,
use `uv run python -m scripts.pytest_gate <file-or-node>`.

Selection comes from `scripts/affected_tests.py`, which combines what each test ran
(pytest-testmon, `.testmondata`), what it opened and which fixtures it used
(`.fixture-usage.json`), and what it imports or names. A path that nothing reaches
runs nothing; [test selection](../docs/engineering/test-selection.md#what-a-path-reaches)
lists what each kind of path reaches. When a change
needs the record, a missing, corrupt or environment-mismatched record is ALL,
never NONE. Local `make test` and `make gate` fetch the newest matching
`testmon-data` artifact (named for the commit and a hash of `uv.lock`,
`pyproject.toml` and the Python version) via `scripts/testmon_record.py`;
none means ALL.

Run `make test-affected` (or the tests you touched) while iterating. Select
validation by impact on the final candidate; complete acceptance is hosted
([test selection](../docs/engineering/test-selection.md)), never an automatic
local pre-PR gate. `make full-gate` remains an explicit serial full-suite
command (*Local gate receipts* below).

Test PostgreSQL:

- Every run on this machine shares one server, the container
  `nora-test-postgres-<settings hash>` (`tests/infra/postgres_servers.py`). The
  first run that needs it starts it on a loopback port and it stays up; its data
  is in memory. `docker rm -f` on it is safe when no run is using it: the next
  run starts another. If it stops during a run, that run's database tests error.
- A run is one pytest process. Its databases carry its token, and it holds a lock
  on the server while it lives, so the next run to join removes what a killed one
  left. The migrated template is built once per state of `nora/` and `uv.lock`,
  and dropped after two hours without use.
- `clean_pg_url` is the ordinary fixture: a fresh migrated copy per test, exported
  as `DATABASE_URL`, already at the head revision, so never call `run_migrations`
  on it. Independent engines commit normally and a restart inside a case keeps its
  data. The fixture closes the engines the test made, on their own loop. A lazy
  SQL/fake fixture declares `_pg_engine_scope` before it asks for the URL
  dynamically; that keeps the loop alive without a server for the fake branch.
- `pg_url` is the same copy without engine ownership. `empty_pg_url` is an
  unmigrated database for bootstrap properties. `pg_module_url` is one migrated
  copy per module; its users reset their own tables and dispose their engines, and
  `DATABASE_URL` is not exported.
- A test's Kratos, Keto and Hydra (`tests/integration/managed_ory.py`) each have a new
  database on this server, as in production. They reach it from container to container.
  On SQLite one writes at a time, and of two people at once Kratos refused one.
- Other runs are on the server too, so a statement that could see or touch them
  fails the test (`tests/infra/postgres_guard.py`), even when the code under test
  handles the error. A query over `pg_locks`, `pg_stat_activity` or `pg_database`
  names its own backend, one database or `current_database()`; a database or role
  gets a generated name. A module that is about the server itself sets
  `pytestmark = pytest.mark.own_postgres` and gets a server of the run's own; the
  timing modules get one without the marker. The guard reads this process only: a
  child process a test starts is not covered. It is there for the ordinary mistake,
  so a green run does not prove that a statement is scoped.
- Make targets use `python -m scripts.pytest_gate`: file-grouped workers per
  job, capped by `NORA_TEST_MAX_WORKERS` (two by default; a CI job may set its
  own), followed by a serial phase for the timing modules declared in that
  runner. Explicit files/node selectors keep their selection. `TEST_WORKERS`
  defaults to two; use zero or one to reduce concurrency. Full-gate stays serial.
- Direct parallel pytest must exclude timing modules. Collection-only reads
  run without xdist workers or fixtures.
- Outside CI a run of more than 200 selected tests is refused before any test
  runs, workers or not. Name the tests you touched; the pull request's Affected
  run takes the rest. `NORA_TEST_LARGE_RUN=1` allows one that has to be local, and
  `make test-all` and `make full-gate` set it.
- A server of either kind runs with `fsync`, `synchronous_commit` and
  `full_page_writes` off, `max_wal_size` at 128 MB and its data on tmpfs (8 GiB
  shared, 2 GiB for a run's own, which Testcontainers/Ryuk removes outside CI). Pure tests
  need no Docker.

Each executed runner invocation keeps `nora-test-cost-<run-id>.json` in its
worktree's Git directory. It records phase exit status, selected-node digest/count,
outcomes, shared-fixture setup counts and each PostgreSQL server's observed
WAL/checkpoints/Docker block writes, whether this run started it, and whether it is
the shared one, whose counters cover every run since it started. Custom database-owner calls are
not inferred from fixture counts. The macOS runner also reads the Docker VM process
before/after; that window includes other daemon services and is not SSD/NAND usage.
It measures the test runner, excluding static checks that preceded it.
An explicit zero block-write reading has status `ok`. A successful stats read
without write entries has status `no_entries` and records zero bytes.
Unavailable counters stay unavailable. On macOS, a valid VM window above
`NORA_TEST_MAX_VM_WRITE_BYTES` (default 512 MiB) emits a warning. Worker collection is counted once. Both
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
- A `REUSED` line means the earlier matched receipt was used, not new passing tests
  or new performance measurements. PR/issue/report updates do not rerun validation.

# A server in another language

`python -m tests.web.examine_server` holds a server that already runs on a local port to the
suite of `tests/web/api_conformance.py`. It really sends the operations it is given samples of, so it
is run against a stand-in for the platform and a database of its own. Its settings come from the
environment:

| variable | is |
|---|---|
| `NORA_API_SERVER` | whose committed document it serves, by its name in `PARTS` (`scripts/api_contract.py`), such as `whatsapp-bridge` or `voice-controller` |
| `NORA_API_ADDRESS` | such as `http://127.0.0.1:18081` |
| `NORA_API_CREDENTIAL`, `NORA_API_OTHER_CREDENTIAL` | two callers registered for everything the server offers |
| `NORA_API_NARROW_CREDENTIAL`, `NORA_API_NARROW_READS` | a caller for no kind, and the collections it may read: `platform.own-accounts,platform.rooms` |
| `NORA_API_SAMPLES` | a JSON file: `{"operations": {"platform.send": {"body": {…}, "change": {"text": "other"}}}, "queries": {"platform.rooms": {"room": "…"}}, "files": {"platform": {"key": "…", "text": "…"}}}`. A `body` leaves out the `id`; `change` makes another effect of it |
| `NORA_API_CONTROL` | an address of the server's own test, which answers `GET /effects` with `{"effects": n}`, how many effects reached the platform; `POST /restart` with `{"address": "…"}`, after ending the server and starting it over what it keeps; `POST /lose`, after which the next effect happens and the server waits for its answer until it is ended; and `POST /break`, after which the next effect happens and the connection breaks instead of saying so |

The first three are required. What cannot be checked without the others is printed as `not
checked`, and a pull request names each such line. It exits 1 when a rule is broken.
