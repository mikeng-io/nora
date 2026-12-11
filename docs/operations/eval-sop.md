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
  for both arms and leave shared templates alone while a run holds the host lock.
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
- Check host load, the eval lock and the availability of the clone and
  dependencies before reserving the run window.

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
   override when regenerating the pair. See `evals/cli.py:264`.

   ```bash
   uv run --extra evals python -m evals subject-config \
     --deployment-config "$DEPLOYMENT_CONFIG" \
     --deployment-identity "$DEPLOYMENT_IDENTITY" --out "$PRIVATE_SUBJECT_DIR"
   CONFIG="$PRIVATE_SUBJECT_DIR/config.toml"
   IDENTITY="$PRIVATE_SUBJECT_DIR/identity.toml"
   ```

1. The operator checks the cross-vendor review recorded in the calibration
   set's PR and approves the SHA-256 digest of the exact set bytes.
   See `evals/cli.py:203`.

   ```bash
   uv run --extra evals python -m evals approve calibration-set "$SET_DIGEST"
   ```

2. Run calibration with the operator-authorized finite budget. Use the
   canonical `evals/calibration/execution-traps.yaml` for the committed lock.
   Retain the printed receipt ID and check family results for the planned cases.
   See `evals/cli.py:210`.

   ```bash
   uv run --extra evals python -m evals calibrate --judge "$JUDGE_ALIAS" \
     --config "$CONFIG" --run-budget "$CALIBRATION_BUDGET"
   ```

   Calibration writes receipts to the private root
   `NORA_EVAL_EVIDENCE` or the `calibration` directory beside `approvals.jsonl`.
   Lock activation and run preflight read the receipts from that root.

3. Write the lock from that receipt. Use the intended subject model setting.
   Review and commit the generated `evals/judge.lock` before planning. Retain the
   hash printed by the command. See `evals/cli.py:240`.

   ```bash
   uv run --extra evals python -m evals lock --receipt "$RECEIPT_ID" \
     --judge "$JUDGE_ALIAS" --subject "$SUBJECT_MODEL"
   ```

4. The operator approves the printed lock hash. The lock's `lock:<hash>` field
   provides the reference to this host-local approval. See `evals/cli.py:203`.

   ```bash
   uv run --extra evals python -m evals approve lock "$LOCK_HASH"
   ```

## Plan, approve and run one arm

5. Once the activated lock is committed, repeat step 0 using that checkout.
   Keep the regenerated pair for both plan and run. Generation checks the
   lesson judge against the lock's subject model. See `evals/cli.py:264`.

6. Plan the selected case, corpus or suite. Use `full` for the full v1 suite.
   Agree both caps with the operator before spend. The planning estimate counts
   message and advance stimuli and judged expectations per trial. Physical
   requests can differ, including from retries, multiple calls and advances
   that dispatch nothing. Size both caps conservatively for the full selection.
   See `evals/plan.py:268`, `evals/plan.py:277` and
   `scripts/snapshot_block_equivalence.py:215`.

   ```bash
   uv run --extra evals python -m evals plan "$SELECTOR" --live \
     --config "$CONFIG" --max-requests "$MAX_REQUESTS" \
     --max-output-tokens "$MAX_OUTPUT_TOKENS" --out "$PRIVATE_PLAN" \
     --restore-check --at "$RESTORE_AT" --message-id "$RESTORE_MESSAGE_ID" \
     --prefill "$PRIVATE_PREFILL" --services "$PRIVATE_SERVICES"
   ```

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
   See `evals/cli.py:203`.

   ```bash
   uv run --extra evals python -m evals approve plan "$PLAN_HASH"
   ```

8. Run once under that approval. Pass the generated config and identity and
   the deployment's policy. Use a separate run evidence root.
   See `evals/runner_cli.py:270`.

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
   authorization.

## Durable run evidence

9. Retain the printed receipt path and exit code. Open the private run
   directory to read `plan.json`, `receipt.json`, the restore log and the
   captured events. The receipt reports three axes.

   - **Execution** covers whether the trial executed and produced evidence.
   - **Validity** covers whether the evidence can answer the measurement.
     Check restore status and the trial's typed reason when present. The
     subject's observed served models are in the trial row. The judge's
     served model is in the committed lock.
   - **Behavior** is the verdict on the expectations. Read it with the other
     axes, the trial count and the corpus binding. UNKNOWN never counts as
     PASS. A missing terminal record leaves the evidence incomplete.

   Keep prompts, response bodies, room content, restore inputs and credentials
   on the host. Share only approved summaries, counts and opaque references.
   Use the [observability guide](observability.md#evaluation-visibility) for
   trace and sink readback.

10. Compare the private run directories after both arms have receipts. The
   command checks each arm against its plan and checks shared keys across the
   arms. Read the trial counts, disagreement and both binding statistics. A
   single arm provides no evidence of improvement. See `evals/compare.py:185`.

   ```bash
   uv run --extra evals python -m evals compare "$BEFORE_RUN_DIR" "$AFTER_RUN_DIR"
   ```

The legacy corpus-name entry produces no phase-8 measurement.

## Reflection replay (L1)

The L1 replay scores the graph a replayed reflection pass writes against a
known-answer key. Everything runs on the eval host over a disposable clone. The
key, the run directory and the receipts stay in a private directory outside
every checkout, and an agent sees only counts and opaque ids. The commands
run in this order.

0. Create the reflection sandbox. This builds or reuses one registered template
   migrated to the current head at `--until`, then creates one disposable clone
   that stays until you drop it. It prints the template and clone names, never a
   URL or credential; assemble `$CLONE_URL` privately with the source server's
   credentials and that clone name.

   ```bash
   uv run --extra evals python -m evals reflection-sandbox \
     --source-url "$NORA_EVAL_SOURCE_URL" --until "$UNTIL" \
     --config "$CONFIG" --identity "$IDENTITY" --policy "$POLICY" \
     --evidence-root "$RUN_EVIDENCE_ROOT" \
     --revocation-authority-url "$NORA_EVAL_REVOCATION_AUTHORITY_URL"
   ```

1. Inspect the slice with the bounded replay and record the planned wake count
   W, the media-split count and any unknown inputs. Point the config's
   `store.database_url_env` variable (`DATABASE_URL` by default) at the fresh
   clone `$CLONE_URL` before any replay. See `nora/app/graph_replay.py:123`.

   ```bash
   DATABASE_URL="$CLONE_URL" uv run python -m nora.app.graph_replay \
     --config "$CONFIG" --unit "$UNIT" \
     --since "$SINCE" --until "$UNTIL" --room "$ROOM" --inspect
   ```

2. Write the days' rows. For each day of the slice that holds an input in the
   room, this reads the rows observable at that day's end through the graph
   query engine, so a later message, a revoked row and a media reading not yet
   available at that instant are absent. Ids are the graph ids a claim cites.
   Point the config's `store.database_url_env` variable (`DATABASE_URL` by
   default) at the same fresh clone `$CLONE_URL` before any replay; it writes
   `$KEY_ROOT/days.jsonl`, private and outside every checkout.

   ```bash
   DATABASE_URL="$CLONE_URL" uv run --extra evals python -m evals reflection-key days \
     --root "$KEY_ROOT" --config "$CONFIG" --unit "$UNIT" --room "$ROOM" \
     --since "$SINCE" --until "$UNTIL"
   ```

3. Propose the key. Each day in `days.jsonl` is asked once of each of two
   proposers: the production model and the judge lock's model. A day's call sees
   only that day's rows, and a handle from outside them refuses the call. The
   cap is 140 calls and a rerun asks only for the days still missing. The judge
   model also judges against this key, so the operator's confirmation is the
   guard.

   ```bash
   uv run --extra evals python -m evals reflection-key propose \
     --root "$KEY_ROOT" --config "$CONFIG" --unit "$UNIT" \
     --room "$ROOM" --since "$SINCE" --until "$UNTIL" \
     --source-cut "$SOURCE_CUT" --template-digest "$TEMPLATE_DIGEST"
   ```

4. Review `$KEY_ROOT/key.jsonl` by hand, spike window first. Each line is one
   candidate, and you set its `status` to `confirmed` or `rejected`. A
   candidate left as `candidate` enters no denominator, and so does a rejected
   one. Then run `confirm` from a terminal. It checks the file, marks the facts
   you edited and stamps what you reviewed.

   ```bash
   uv run --extra evals python -m evals reflection-key confirm --root "$KEY_ROOT"
   ```

5. Seal the key. Any edit after `confirm` is refused until you confirm again.
   The printed digest is the key's file digest.

   ```bash
   uv run --extra evals python -m evals reflection-key seal --root "$KEY_ROOT"
   ```

6. Approve the key's digest for this one slice.

   ```bash
   uv run --extra evals python -m evals approve reflection-key "$KEY_DIGEST"
   ```

7. Plan the replay. The plan refuses a key without an approval and records the
   slice, the room's digest, the caps and the key's digest.

   ```bash
   uv run --extra evals python -m evals plan reflection --config "$CONFIG" \
     --unit "$UNIT" --room "$ROOM" --since "$SINCE" --until "$UNTIL" \
     --spike-until "$SPIKE_UNTIL" --stage-until "$STAGE_UNTIL" \
     --key "$KEY_ROOT/key.jsonl" --wakes "$W" --max-requests "$MAX_REQUESTS" \
     --out "$PRIVATE_PLAN"
   ```

8. Approve the printed plan SHA-256.

   ```bash
   uv run --extra evals python -m evals approve plan "$PLAN_HASH"
   ```

9. Run the three stages in order against that same clone `$CLONE_URL`, each
   under the same plan and evidence root. After the spike and after the stage,
   `run` refuses the next stage when the measured attempts per wake project the
   replay past 2,000 calls.

   ```bash
   uv run --extra evals python -m evals run reflection "$PRIVATE_PLAN" --stage spike \
     --room "$ROOM" --key "$KEY_ROOT/key.jsonl" --clone-url "$CLONE_URL" \
     --evidence-root "$RUN_EVIDENCE_ROOT" --config "$CONFIG"
   uv run --extra evals python -m evals run reflection "$PRIVATE_PLAN" --stage stage \
     --room "$ROOM" --key "$KEY_ROOT/key.jsonl" --clone-url "$CLONE_URL" \
     --evidence-root "$RUN_EVIDENCE_ROOT" --config "$CONFIG"
   uv run --extra evals python -m evals run reflection "$PRIVATE_PLAN" --stage rest \
     --room "$ROOM" --key "$KEY_ROOT/key.jsonl" --clone-url "$CLONE_URL" \
     --evidence-root "$RUN_EVIDENCE_ROOT" --config "$CONFIG"
   ```

10. Export the replayed rows from the clone, then score them against the sealed
    key.

    ```bash
    uv run --extra evals python -m evals reflection-score rows "$PRIVATE_PLAN" \
      --run-dir "$RUN_EVIDENCE_ROOT" --clone-url "$CLONE_URL" --config "$CONFIG"
    uv run --extra evals python -m evals reflection-score "$PRIVATE_PLAN" \
      --key "$KEY_ROOT/key.jsonl" --run-dir "$RUN_EVIDENCE_ROOT" \
      --days "$KEY_ROOT/days.jsonl" --key-log "$KEY_ROOT/key-candidates.jsonl" \
      --config "$CONFIG" --run-budget "$SCORE_BUDGET"
    ```

To resume, rerun the same stage: it runs only the batches that have no receipt.
A run refused with `sandbox_has_unreceipted_writes`, `embed_incomplete` or
`receipt_mismatch` cannot resume; it needs a fresh clone, and the spend counts.
A later stage or fix between stages that needs a fresh clone runs
`reflection-sandbox` again, which reuses the kept registered template and
creates a new clone. Drop finished clones with
`python -m evals reflection-sandbox drop "$CLONE_NAME"`. Step 9 refuses a plan
whose key, cut or approvals changed since they were approved. Set the source URL
and the revocation authority privately, as for plan, approve and run above.
