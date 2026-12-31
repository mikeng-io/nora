---
class: operations
subject: how an evaluation run is prepared, run and read
owns: []
---

# Evaluation run procedure

The v1 runner restores each case from its anchor, drives its stimuli through
Nora's production entry points, and records execution, validity and behavior.
Use the [measurement contract](../engineering/evaluation-measurement.md) and
[case coverage](../engineering/evaluation-coverage.md) to decide what the
selected cases can establish.

## Prerequisites

- Use a dedicated eval checkout on the deploy host. Keep it clean at the
  planned subject SHA, including the committed judge lock. The run checks the
  SHA, subject pins, lock hash, case versions, corpus trial counts and bindings.
- Generate the subject config and identity with `subject-config` outside
  every checkout. Use the deployment's policy as supplied. Leave the host's
  config, identity and policy files untouched.
- Supply credentials through the environment for calibration, plan and run.
  Every configured credential that needs redaction must be at least eight
  characters long.
- Verify the source clone is reachable and that its database name, Alembic
  revision and message watermark match the intended cut. Keep that cut fixed
  for both arms and leave shared templates alone while a run holds a live slot.
- Keep the approval file, calibration evidence, plan, restore inputs and run
  evidence outside all checkouts and owner-only. The approvals file is
  `approvals.jsonl` under `${XDG_STATE_HOME:-~/.local/state}/nora/evals`.
  Use mode 0700 for evidence directories and 0600 for private files.
- Verify the configured model gateway has one upstream and carries the subject
  routes, judge route and media describers. Check the configured embedder URL and
  fingerprint with the restored subject.
- To embed media items, supply `NORA_EVAL_MEDIA_READ_URL`,
  `NORA_EVAL_MEDIA_READ_USER` and `NORA_EVAL_MEDIA_READ_PASSWORD`. These name a
  loopback endpoint for the deployment's media bucket and a key that can only GET
  objects. The deployment's media key decrypts the bytes. If any value is
  missing, media items count as input unreachable and media-search trials are
  UNKNOWN. A missing object counts the same way. Bytes whose decoder reports a
  fault in the bytes themselves, such as a truncated file, count as input
  unusable. They are not searchable and are left out of the coverage the gate
  reads. A decoder or codec missing on the eval host, or any unrecognised decode
  failure, still counts against coverage. Any other custody error refuses the
  draw.
- Point `NORA_EVAL_PSEUDONYM_MAP` at a private file that resolves every selected
  anchor room and its pseudonyms. Check the deployment's text trigger is
  enabled where needed and that `engagement.trigger.text` supplies the expected
  token for the case placeholders.
- Check each selected case's declared tools and features against the composed
  subject. Verify its replay rows are available at the declared cut and room,
  and that its service recordings and other world inputs cover the stimuli.
  For a computer case, have a ready eval scope and supply it with
  `--computer-scope` on the run.
- Check host load, the free live slots and the availability of the clone and
  dependencies before reserving the run window.

If a host wrapper loads credentials and changes directories, capture the
selected checkout and full commit **before** calling it. Run the checkout
guard inside the wrapper for plan, approval and run so even the relative
Python executable comes from the selected checkout.

```bash
checkout=$(git rev-parse --show-toplevel) || exit 1
subject_sha=$(git -C "$checkout" rev-parse HEAD) || exit 1
run_eval() {
  "$ENV_LOADER" "$checkout/scripts/eval_checkout.sh" "$checkout" "$subject_sha" \
    .venv/bin/python -m evals "$@"
}
```

Check that the plan's `subject_sha` matches the captured commit before
approving its digest. Check the same field in the final receipt.

An older source gets one migrated copy per source host, port and database,
source-cut JSON with its watermark, code SHA and migration head. A retained
copy is named `nora_e6_head_<src12>_<digest24>`. `templates list` includes it
and `templates drop` removes it with kept templates. Runs that do not keep
templates drop their copy on exit. Harness preparation, migration, seeding
and registration sessions use `max_parallel_maintenance_workers=0`,
`maintenance_work_mem=256MB` and `synchronous_commit=off`.

`templates build` requires the production Docker log stream by default.
It stops on a wake error or a bridge-queue transient failure and records only
the trigger and its observation time. IO wait above 30% over a 60-second
sample delays the next cut. Builds default to one registration at a time and
600 seconds between new cuts. Use `--pause-seconds` to set the interval or
`--production-container` if the container is named something other than
`nora`. Use `--no-production-watch` on a host without production monitoring.

Only the operator runs `approve`. The approval records an action by the host
account. Agents sharing that account must leave approval to the operator.

## Calibrate and freeze the judge

0. Generate a private pair from the deployment config and identity. Set
   `CONFIG` and `IDENTITY` to the two output files. Set `POLICY` to the
   deployment's policy file. Keep the reported paths and hashes with the run's
   private inputs. If the lesson-check independence rule refuses the config,
   supply an independent lesson judge with `--judge-model` and use the same
   override when regenerating the pair. See `subject_config_main` in `evals/cli.py`.

   ```bash
   uv run --extra evals python -m evals subject-config \
     --deployment-config "$DEPLOYMENT_CONFIG" \
     --deployment-identity "$DEPLOYMENT_IDENTITY" --out "$PRIVATE_SUBJECT_DIR"
   CONFIG="$PRIVATE_SUBJECT_DIR/config.toml"
   IDENTITY="$PRIVATE_SUBJECT_DIR/identity.toml"
   ```

1. The operator checks the cross-vendor review recorded in the calibration
   set's PR and approves the SHA-256 digest of the exact set bytes.
   See `approve_parser` in `evals/cli.py`.

   ```bash
   uv run --extra evals python -m evals approve calibration-set "$SET_DIGEST"
   ```

2. Run calibration with the operator-authorized finite budget. Use the
   canonical `evals/calibration/execution-traps.yaml` for the committed lock.
   Retain the printed receipt ID and check family results for the planned cases.
   See `calibrate_parser` in `evals/cli.py`.

   ```bash
   uv run --extra evals python -m evals calibrate --judge "$JUDGE_ALIAS" \
     --config "$CONFIG" --run-budget "$CALIBRATION_BUDGET"
   ```

   Calibration writes receipts to the private root
   `NORA_EVAL_EVIDENCE` or the `calibration` directory beside `approvals.jsonl`.
   Lock activation and run preflight read the receipts from that root.

3. Write the lock from that receipt. Use the intended subject model setting.
   Review and commit the generated `evals/judge.lock` before planning. Retain the
   hash printed by the command. See `lock_main` in `evals/cli.py`.

   ```bash
   uv run --extra evals python -m evals lock --receipt "$RECEIPT_ID" \
     --judge "$JUDGE_ALIAS" --subject "$SUBJECT_MODEL"
   ```

4. The operator approves the printed lock hash. The lock's `lock:<hash>` field
   provides the reference to this host-local approval. See `approve_parser` in `evals/cli.py`.

   ```bash
   uv run --extra evals python -m evals approve lock "$LOCK_HASH"
   ```

## Plan, approve and run one arm

5. Once the activated lock is committed, repeat step 0 using that checkout.
   Keep the regenerated pair for both plan and run. Generation checks the
   lesson judge against the lock's subject model. See `subject_config_main` in `evals/cli.py`.

6. Plan the selected case, corpus or suite. Use `full` for the full v1 suite.
   Agree both caps with the operator before spend. The planning estimate counts
   message and advance stimuli and judged expectations per trial. Physical
   requests can differ, including from retries, multiple calls and advances
   that dispatch nothing. Size both caps conservatively for the full selection.
   The options are defined in `plan_main` (`evals/plan.py`) and the restore
   check's in `main` (`scripts/snapshot_block_equivalence.py`).
   `--restore-check` takes the rest of the line, so it stays last.

   ```bash
   uv run --extra evals python -m evals plan "$SELECTOR" --live \
     --config "$CONFIG" --max-requests "$MAX_REQUESTS" \
     --max-output-tokens "$MAX_OUTPUT_TOKENS" --out "$PRIVATE_PLAN" \
     --restore-check --at "$RESTORE_AT" --message-id "$RESTORE_MESSAGE_ID" \
     --prefill "$PRIVATE_PREFILL" --services "$PRIVATE_SERVICES"
   ```

   For reflection windows, pass the same `--saved-database NAME`, `--identity` and
   `--policy` to plan and run, before `--restore-check`. Planning reads the saved
   unit's chat inputs and the subject's wake policy without starting the subject.
   The two files map its rooms, so a direct room is forecast on its own. Set
   `NORA_EVAL_DISCORD_CHANNELS` as for the run when the policy names a whole
   server: its channels come from that snapshot. Planning refuses a window with
   a message from a room neither maps, as the run would. If a window ends too
   soon, the refusal gives the first eligible poll. Without a saved database the
   planner reads the source database. The runner requires a saved database for
   windows. Each window names in `recorded_deliveries` the messages Nora had sent in
   it on a reminder of before the graph, so that the run hides them; `[]` says that
   there are none, and a window without the line is refused. `keep_delivery` names one
   that stays, because the case asks about it. Each must be a message Nora sent, in the
   window and in its unit, or the trial stops before a model is asked.

   To compare instructions or models on real reflections, `python -m evals reflections
   choose` writes a private corpus from the saved database: three a day, by size and id
   alone. A trial takes its copy back to what was recorded just before the reflection's
   start, then runs the reflection's own claim at that instant. Each arm is a plan and a run of that corpus with its own
   `--reflection-instruction FILE` and `--reflection-model NAME`; the run repeats the
   plan's. `python -m evals reflections count ARM=RUN_DIRECTORY ...` prints one row per
   reflection and arm. It judges nothing, so a trial's PASS says only that it ran.

   To try Nora on an [invented story](../engineering/evaluation-cognition-loop.md#invented-stories),
   `python -m evals story DIRECTORY --k K --out OUT` checks the story and writes its
   two corpora, its identity and its policy: `NAME-live` lives it up to each time of
   decision and keeps the state, `NAME` goes on from there K times. Pass them to plan
   and run as `--corpora OUT/corpora --identity OUT/identity.toml --policy OUT/policy.toml`
   with `--saved-database` naming an empty database that `run_migrations`
   (`nora/infra/sql/migrations_runner.py`) of this checkout has filled. The selector
   `story` plans both corpora; for a further arm plan `NAME` alone with its
   `--reflection-instruction` or `--reflection-model`, and it goes on from the same
   states. A state belongs to one story and one commit: after a change to either, run
   `story` again into a new directory. Try the whole path first with an offline plan and
   `run --offline-stub`, which asks no model. Drop the states it keeps
   (`nora_eval_ckpt_story_...`) before a live plan of the same commit: a live trial
   refuses a state that was lived without a model.

   People answer Nora where the story has a `replies.yaml`, a list of entries:

   ```yaml
   - id: r1                     # no event's id
     room: table
     words: [[rain, 落雨], [three, 三點]]  # her message holds one of each group
     who: lou
     after_minutes: 5           # at least 1
     text: I will look
     from: "2026-11-20T12:00:00+08:00"   # optional: she wrote it then or later
     until: "2026-11-20T18:00:00+08:00"  # optional: and before this
   ```

   A word fits wherever its letters stand in her message, in capitals or not: `rain`
   is in `train`. `from` and `until` are about the time of her message, not of the
   reply. More than 50 replies in one part are an ERROR. The file is part of the
   story's digest, so a change to it makes new states.

   Set `NORA_EVAL_SOURCE_URL` and the required `NORA_EVAL_REVOCATION_AUTHORITY_URL`
   privately for plan, template builds, and run. The plan records the authority's
   driver, host, port, and database. Keep that identity consistent for build and run.
   `--restore-check` consumes the remaining arguments. Give it last. The
   diagnostic needs the private restore time and source message ID, the
   captured prefill file, and the service recordings JSON. The plan hashes the
   two input files. Use a private output path outside the checkout and keep the
   preview private.

7. The operator reviews the selection, restore check, bound dependencies and
   caps, then approves the printed plan SHA-256 for this one invocation.
   See `approve_parser` in `evals/cli.py`.

   ```bash
   uv run --extra evals python -m evals approve plan "$PLAN_HASH"
   ```

8. Run once under that approval. Pass the generated config and identity and
   the deployment's policy. Use a separate run evidence root.
   See `run_main` in `evals/runner_cli.py`.

   ```bash
   uv run --extra evals python -m evals run --plan "$PRIVATE_PLAN" \
     --config "$CONFIG" --identity "$IDENTITY" --policy "$POLICY" \
     --evidence-root "$RUN_EVIDENCE_ROOT"
   ```

   The runner checks the plan and approvals, runs the restore diagnostic, then
   runs the selected smoke trials first. A smoke verdict of FAIL or ERROR
   stops further dispatch. UNKNOWN allows the run to continue and contributes
   no PASS. Inspect the receipt for the affected trial and cause before using
   the result. Any additional paid invocation needs fresh operator
   authorization: the runner requires the operator's `approve` of each plan
   hash. The standing authority for paid runs inside a stated scenario budget
   ([lanes](../../.agents/lanes.md#standing-authorities)) covers the decision to
   spend, never that approval; check which budget applies before spending.

   The run holds a live slot and a shared lock on its source through receipt
   creation; see [concurrent runs](../engineering/evaluation-subject.md#concurrent-runs-and-the-source-clone).
   Repeated trials share one prepared cut and search index. Each runs on a disposable clone
   in a separate process. Use `--concurrency N` to limit simultaneous trials
   of the same case (default 3). Trials requiring the single reserved
   computer run one at a time. The approved caps cover the entire run.
   Existing replay checkpoints are read-only. Only the part of an invented story that
   lives it keeps a new one, and a plan that would make a state again is refused.

## Durable run evidence

9. Retain the printed receipt path and exit code. Open the private run
   directory to read `plan.json`, `receipt.json`, the restore log and the
   captured events. The receipt reports the three axes the
   [measurement contract](../engineering/evaluation-measurement.md#three-axes-and-the-trial-roll-up)
   defines; read behaviour with the other axes, the trial count and the corpus
   binding. For validity, check restore status and the trial's typed reason when
   present. The subject's observed served models are in the trial row; the
   judge's served model is in the committed lock. A missing terminal record
   leaves the evidence incomplete.

   Match the trial's `case_id` to its private `events.jsonl` stream. The
   parent stream records shared preparation and the final run budget.

   For checkpoint-based trials, compare the `checkpoint` rows in both receipts.
   They identify the checkpoint by name, producing build, run, replay instant,
   and generation. Checkpoints saved before generation IDs were introduced have
   only the earlier provenance fields.

   A trial on an invented story has its seconds per phase in its receipt row and on the
   run's output. Its `story.lived` event holds what Nora wrote and where, each reply with
   its time and the message of hers that called it forth, her plans and notes, and every
   reflection with its time.

   Keep prompts, response bodies, room content, restore inputs and credentials
   on the host. Share only approved summaries, counts and opaque references.
   Use the [observability guide](observability.md#evaluation-visibility) for
   trace and sink readback.

10. Compare the private run directories after both arms have receipts. The
   command checks each arm against its plan and checks shared keys across the
   arms. Read the trial counts, disagreement and both binding statistics. A
   single arm provides no evidence of improvement. See `compare_main` in `evals/compare.py`.

   ```bash
   uv run --extra evals python -m evals compare "$BEFORE_RUN_DIR" "$AFTER_RUN_DIR"
   ```

The legacy corpus-name entry produces no phase-8 measurement.
