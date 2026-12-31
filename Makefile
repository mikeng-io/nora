# Thin wrappers around the commands AGENTS.md/README.md already document as
# the gate and the deploy/release workflow, plus the fast-pass targets
# documented in CONTRIBUTING.md and AGENTS.md.
# Nothing here is a new command in spirit — every recipe is one line (or a
# small dispatch over one script's output) pulled from those docs, kept here
# so it does not have to be retyped. Edit the docs first if the underlying
# command changes; this file follows them, not the other way round.

.PHONY: bridge test test-all test-fast test-affected lint typecheck imports gate gate-fresh gate-reuse _gate full-gate _full-gate \
        setup hooks schema-parity heads decision-numbers api-contract \
        eval-adversarial-corpora \
        build aws-up aws-down aws-status \
        branches gc archive

# --- setup (AGENTS.md: a fresh worktree needs this once, or pytest dies at
# COLLECTION on the eval modules — `strands-agents-evals` is an optional extra
# and each worktree has its own venv) ---

setup:
	uv sync --extra evals

# --- hooks (CONTRIBUTING.md §Commit messages: the commit-msg/pre-push check; .githooks/README.md: the identifier scan) ---

hooks:
	git config core.hooksPath .githooks
	@echo "core.hooksPath -> $$(git config core.hooksPath) (repo-level: one run per clone covers all worktrees; a hook fires only where the branch carries .githooks/)"
	@for h in pre-commit commit-msg pre-push; do if [ -x ".githooks/$$h" ] && [ ! -L ".githooks/$$h" ]; then echo "hook $$h: installed"; else echo "hook $$h: MISSING or not executable"; exit 1; fi; done
	@if [ -f "$${NORA_PII_DENYLIST:-$$HOME/.config/nora/pii-denylist.txt}" ] && [ -r "$${NORA_PII_DENYLIST:-$$HOME/.config/nora/pii-denylist.txt}" ]; then echo "pii denylist: present"; elif [ -e "$${NORA_PII_DENYLIST:-$$HOME/.config/nora/pii-denylist.txt}" ]; then echo "pii denylist: UNREADABLE - every commit is an ERROR until it is readable"; elif [ -n "$${NORA_PII_DENYLIST_ABSENT:-}" ]; then echo "pii denylist: absent, acknowledged by NORA_PII_DENYLIST_ABSENT (shape rules only)"; else echo "pii denylist: MISSING - every commit is an ERROR until you build it with scripts/pii_denylist_build.py or, without access to it, set NORA_PII_DENYLIST_ABSENT=<reason> (CONTRIBUTING.md, .githooks/README.md)"; fi
	@if [ -f "$${NORA_PII_KEEP_PHRASES:-$$HOME/.config/nora/pii-keep-phrases.txt}" ]; then echo "pii keep-phrases: present"; else echo "pii keep-phrases: none (optional)"; fi
	@if [ -f "$${NORA_PII_PSEUDONYMS:-$$HOME/.config/nora/pii-pseudonyms.txt}" ]; then echo "pii pseudonyms: present"; else echo "pii pseudonyms: none (optional)"; fi

# --- validation (focused local checks; automatic CI runs the fast baseline;
# complete acceptance is manual; make gate/full-gate remain explicit commands) ---

test-all:
	NORA_TEST_LARGE_RUN=1 uv run python -m scripts.pytest_gate --workers 0

lint:
	uv run ruff check nora/ evals/ tests/ packages/

typecheck:
	uv run mypy nora/domain nora/config nora/clients nora/host_cli nora/calls nora/music nora/app nora/infra nora/presence nora/engagement nora/language nora/ingest nora/analytics nora/doctrine nora/skills nora/instructions nora/web packages/nora-cli/nora_cli

imports:
	uv run lint-imports

# `gate` checks what the BRANCH changed: code/mixed changes run ruff, mypy
# and lint-imports, then the tests scripts/affected_tests.py maps from the diff.
# Ordinary docs run only their readers. The diff is
# against origin/master, INCLUDING uncommitted edits and untracked files (the
# gate must judge the tree as it stands, not just the tree at HEAD — an
# uncommitted fix is still untested if the gate skips it). It fails closed: an
# unmapped or broad change, or a selector that fails or says nothing, runs the
# whole suite, so it is never weaker than full-gate on a change it cannot
# scope. `full-gate` is the whole suite, serial, unconditionally.
gate:
	uv run python -m scripts.gate

gate-fresh:
	uv run python -m scripts.gate --fresh

gate-reuse:
	uv run python -m scripts.gate --reuse-only

_gate: lint typecheck imports
	@if ! git diff --quiet origin/master -- deploy/instagram-bridge 2>/dev/null \
		|| git ls-files --others --exclude-standard -- deploy/instagram-bridge | grep -q .; then \
		$(MAKE) --no-print-directory bridge; \
	else echo "bridge: deploy/instagram-bridge untouched, skipped"; fi
	@$(MAKE) --no-print-directory test-affected BASE=origin/master INCLUDE_WORKTREE=--include-worktree

full-gate:
	uv run python -m scripts.gate --full

_full-gate: lint typecheck imports bridge test-all

# --- the Go instagram-bridge -------------------------------------------------
# Nothing else builds it before an image does. `gate` runs it when the diff
# touches the bridge, or when that diff cannot be computed (fail closed).
# Needs a Go toolchain.
bridge:
	cd deploy/instagram-bridge && go vet ./... && go test ./...

# --- fast pass (for the edit-run-edit loop) ---
# For the edit-run-edit loop only. `make full-gate` above stays serial.

TEST_WORKERS ?= 2

# All iteration entry points share safe auto selection: dirty worktree vs HEAD,
# otherwise the last commit. Explicit BASE overrides auto; gate pins origin/master.
# FAILS CLOSED. The selector's one line of stdout is `ALL`, `NONE` or a list of
# targets (its module docstring). Only an explicit `NONE` runs nothing: a
# nonzero exit status, or an EMPTY line (a script that died before it could
# answer), runs the whole suite: an empty line is never a docs-only change.
# SELECTOR and PYTEST are variables so tests/test_affected_tests.py can
# drive this exact recipe against a stub from the COMMAND LINE. They are
# assigned with `:=`, not `?=`, so an exported SELECTOR='echo NONE' in someone's
# shell cannot replace the gate's command: only `make SELECTOR=...` can.
BASE ?=
INCLUDE_WORKTREE ?= --include-worktree
SELECTOR := uv run python scripts/affected_tests.py
PYTEST := uv run python -m scripts.pytest_gate --workers $(TEST_WORKERS)
test test-fast test-affected:
	@targets="$$($(SELECTOR) $(if $(BASE),--base $(BASE)) $(INCLUDE_WORKTREE))"; rc=$$?; \
	if [ "$$rc" -ne 0 ] || [ -z "$$targets" ]; then \
		echo "affected_tests: selector failed (exit $$rc) or printed nothing, running the full suite"; \
		$(PYTEST); \
	elif [ "$$targets" = "ALL" ]; then \
		echo "affected_tests: unmapped or broad change, running the full suite"; \
		$(PYTEST); \
	elif [ "$$targets" = "NONE" ]; then \
		echo "affected_tests: no test reads this diff (NONE), nothing to run"; \
	else \
		echo "affected_tests: $$targets"; \
		$(PYTEST) $$targets; \
	fi

# --- eval gates (evals/scenarios, the SDK-native spine; the live ones need
# the LLM key env set) ---
#
# `python -m evals` runs a NAMED corpus (or `--class`, or `--all`) rather than
# a file path — `docs/engineering/evaluation-coverage.md`  «Classes»'s port put the
# 150 corpus cases behind `evals.scenarios.experiment_for()`, and adding a
# corpus adds a dict entry there, not a target here.
#
# WHERE IT RUNS: on the deploy host, against the deployment's clone
# (the newest `*_eval`, made by `scripts/refresh_eval_clone.sh`). Every case names a
# real room at a real instant, is seeded from the clone into a sandbox
# database of its own, and composes the deployment's own config, policy and
# roster (docs/engineering/evaluation-subject.md). Off the deploy
# host there is no source and no deployment to compose, and the run says so.
EVAL_GRADING = --grading-contract "$(EVAL_GRADING_CONTRACT)" --grading-contract-sha256 "$(EVAL_GRADING_CONTRACT_SHA256)"

# Refresh the eval source from production. Deploy host only.
eval-source:
	./scripts/refresh_eval_clone.sh

# Releases are cut on GitHub by release-please (DEC-314, the nora-release
# skill); there is no release target here.

# --- local image build (deploy/README.md) ---
# Application deployment belongs to the installed Komodo Stack. There are no
# project-wide up/stop shortcuts: infrastructure maintenance selects services.
build:
	scripts/build-image.sh

# --- Nora on AWS (deploy/aws/README.md) ---
# What they are told, such as FILES=../nora-files REGION=ap-southeast-1 MODE=test, reaches the
# program as its environment. The database's address and other secrets never go on this line.
aws-up aws-down aws-status:
	@uv run -q --locked --project deploy/aws python deploy/aws/deploy.py $(@:aws-%=%)

# --- branch hygiene (docs/engineering/conventions.md: "Cleanup") ---
# Reports only. Deleting is a decision, and a branch with a live worktree or an
# uncommitted change belongs to whoever is working in it.

branches:
	@echo "== worktrees =="; git worktree list
	@echo; echo "== local, merged into master (candidates; '+' = checked out elsewhere) =="
	@git branch --merged master | grep -v -E '^\*|master$$' || echo "  none"
	@echo; echo "== local, NOT merged =="
	@git branch --no-merged master || echo "  none"
	@echo; echo "== remote, merged into origin/master (candidates) =="
	@git branch -r --merged origin/master | grep -v -E 'HEAD|master$$' || echo "  none"
	@echo; echo "== remote, NOT merged =="
	@git branch -r --no-merged origin/master || echo "  none"
	@echo; echo "Delete with: git branch -d <b> ; git push origin --delete <b>"

# Artifact retirement (docs/engineering/conventions.md «Cleanup»). Dry run by
# default — it classifies every remote branch, local branch and registered
# worktree as remove/keep/unknown and exits nonzero while anything is unknown.
# Only the literal APPLY=1 performs the removals and logs each removed ref with
# its SHA; any other nonempty APPLY (0, false, inherited from the shell) is refused.
gc:
	@case "$(APPLY)" in ""|1) ;; *) echo "gc: APPLY must be 1 or unset, got '$(APPLY)'"; exit 2;; esac
	uv run python scripts/git_gc.py $(if $(filter 1,$(APPLY)),--apply)

# Archive a finished artifact that did not merge (docs/engineering/conventions.md
# «Cleanup»): an annotated archive/<branch> tag on the committed tip records
# the reason, source tip and worktree, pushed and verified; a dirty worktree
# is refused. Merged work's record is its merged PR; `gc` retires worktree
# and branch, counting the tag as custody.
archive:
	@test -n "$(BRANCH)" && test -n "$(REASON)" || { echo 'usage: make archive BRANCH=<b> REASON="..."'; exit 2; }
	uv run python scripts/git_archive.py "$(BRANCH)" --reason "$(REASON)"

# --- merge-time checks (docs/engineering/code-standards.md and AGENTS.md "Never").
# Reports, not assertions: `uniq -d` exits 0 whether or not it prints, so read
# the output rather than trusting the exit code. ---

# Exactly ONE line, or the container fails at boot on `upgrade "head"`.
heads:
	uv run alembic heads

# Empty output under both headings is what clean looks like. A sub-lettered
# row (`R-6b`) is its own id: the trailing `\|` keeps it from reading as its
# parent, and the optional letter keeps a duplicated `R-6b` from going unseen.
decision-numbers:
	@echo "== duplicate DEC numbers =="
	@grep -oE '^\| DEC-[0-9]+[a-z]? \|' docs/design/decisions.md | grep -oE '[0-9]+[a-z]?' | sort -V | uniq -d
	@echo "== duplicate R numbers =="
	@grep -oE '^\| R-[0-9]+[a-z]? \|' docs/design/decisions.md | grep -oE '[0-9]+[a-z]?' | sort -V | uniq -d

# The schema gate on its own (DEC-53: `alembic check` is blind to the CHECK
# constraint and the `ts DESC` index ordering, so this is the real one).
schema-parity:
	uv run pytest -q tests/infra/test_schema_parity.py

# After a change to a route of Nora's own doors: the committed contract document of each, then
# whether every server's can still be put together to one (scripts/api_contract.py).
api-contract:
	NORA_WRITE_PORTAL_CONTRACT=1 uv run python -m scripts.pytest_gate tests/web/test_portal_contract.py
	uv run python -m scripts.api_contract > /dev/null
	uv run python -m scripts.api_contract --copies

# --- live evals (docs/operations/eval-sop.md "What gates a change"; they need the model
# and run on the deploy host, never part of the gate) ---

# Routing is the `tool_selection` corpus; this target runs the adversarial
# corpora, judged.
eval-adversarial-corpora:
	uv run python -m evals injections near_miss being_contradicted --judge $(EVAL_GRADING)
