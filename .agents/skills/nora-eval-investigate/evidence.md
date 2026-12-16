# Eval evidence map

The suite CLI writes the private run directory. Its `receipt.json` describes
the plan and ordered trial rows. Each `run-*/events.jsonl` contains the
capture in write order. Keep digests and investigations with the private
evidence. Tool arguments, sends and judge reasoning can contain private data
even in the compact digest. Use `--out` with a new path to create a private
file.

## Join keys

`RunEvidence.record` in `nora/subject/eval_evidence.py` supplies `run_id`,
`case_id`, `time_ns`, `order` and `event_id`. A record can also have
`trace_id` and `span_id`. The `case_id` identifies a capture scope for one
trial. The receipt uses `name@version/number` plus corpus to identify a
planned trial. In serial captures, the SDK's `task_execution` span names the
trial and `eval.case` holds its capture scope. A receipt with a `case_id`
joins directly. Rows with no bound capture remain visible in the digest with
their receipt verdict and no cited timeline. Stream-local IDs restart at
`e1`. The digest shows a stream-qualified reference when it reads multiple
streams. Never cite an event from another case as proof for this one.

A judge's own `citations` refer to projection items, such as `bnd:`,
`sp:` or `ref:` references from `evals/projection.py` and
`evals/dispatch.py`. Follow the item back to the event or span that produced
it before citing it in an investigation.

## Event kinds

| Kind | Writer and evidence |
| --- | --- |
| `run_started`, `run_metadata`, `visibility`, `run_finished`, `run_failed`, `export_result` | `nora/subject/eval_evidence.py` records run metadata, capture mode, exit/error, any open case IDs, and export acknowledgement. |
| `case_started`, `case_result`, `case_finished`, `case_failed` | `RunEvidence.case` and `result` record case identity, input/version, sample digest, trial verdict/error, and capture terminal. A capture that finishes can still contain a FAIL or ERROR verdict. |
| `span_started`, `span_finished`, `log` | `RunEvidence` records trace/span lineage and attributes, finished span status and nested events, and scoped log level and message. Read the nested events for application-specific stage details. |
| `event` | For `name=nora.model.request`, `nora/agent/telemetry.py` records the dispatched request in `attributes.nora.model.request.body` and the physical attempt ID. These bytes establish the rendered context. Named application events can also carry stage-specific attributes. |
| `invocation_started`, `invocation_finished`, `call_started`, `call_finished`, `call_cancelled`, `reasoning_carry` | `nora/agent/replay_capture.py` records invocation parentage, call/attempt boundaries, retry/error/cancellation and redacted reasoning carried forward. |
| `transport_started`, `transport_response`, `transport_finished` | `nora/agent/replay_capture.py` records physical request identity and model role, streamed response chunks or a structured answer with status/served model, then raw response body, latency, error and reasoning availability. Join via `transport_attempt_id`. The digest counts chunks on the terminal row and can include its raw body with `--full`. |
| `tool_started`, `tool_finished` | `nora/agent/replay_capture.py` records tool name, invocation, arguments and `toolUseId`, then the result envelope, typed outcome, rejected arguments, error or cancellation. `message_send` arguments show requested text. A `stimulus.settled` delivery confirms the observed effect. |
| `stimulus.started`, `stimulus.advanced`, `stimulus.admitted`, `stimulus.settled` | `evals/runner.py`, `evals/window_stimulus.py` and `evals/frontdoor.py` record declared/replayed input, semantic clock advance, admitted event and terminal state with reason, text and receipt. |
| `window.hidden_recorded_deliveries`, `window.marked`, `window.not_replayed`, `window.wake` | `evals/window_stimulus.py` and `nora/subject/window_{presence,run}.py` record delivery masking, selected time bounds and admitted counts, omitted source kinds, and wake pass/state. |
| `trial.checkpoint`, `checkpoint.saved` | `evals/checkpoint.py` identifies restored or saved checkpoints by name, build, originating run, generation and semantic times. |
| `trial.saved_database`, `trial.startup`, `trial.cut`, `index.restored`, `seeded` | `evals/runner.py` and `nora/subject/sandbox_trial.py` record saved source/revision, setup timings, cut/template and future-row/orphan checks, graph-search coverage, and injected prerequisite store/row. |
| `journey_initial_state`, `subject_effects` | `nora/subject/journey_state.py` validates the anchor and restored room/source row IDs; `nora/subject/effect_capture.py` records measured effects or their unavailability per drive. |
| `graph.check` | `evals/checks.py` records stimulus ID, expectation index, predicate name, verdict, failed predicate, observed rows and omitted count. The full predicate spec is in the case at that expectation index. |
| `trial_judge_result` | `evals/dispatch.py` records the expectation index, rubric, stimulus, accepted verdict, reasoning, projection citations, served model and error per judge call. Earlier suite captures may only have the judge transport exchange. The separate corpus CLI's `evals/backbone.py` uses `judge_result` for its case votes and raw grading samples. |
| `projection.budget_exceeded`, `run_budget_final`, `run_budget_spent` | `evals/projection.py`, `evals/runner_cli.py` and `evals/__main__.py` record the oversized projection and section sizes, run consumption/caps, and budget stop reason. |
| `world.fetch`, `world.unavailable`, `external_service_mismatch`, `fixture_model_request` | `nora/subject/{url_world,environment,journey_world}.py` records fixture fetches and outcomes, blocked/unavailable service observations, mismatched diagnostic fields, and the fixture request body by phase. |
| `source_copy.built`, `source_copy.reused`, `build.progress`, `registration.restored`, `registration.reused`, `registration.kept`, `registration.pacing` | `nora/subject/sandbox_registration.py` and `evals/templates_cli.py` record source copy names, build step/timing, restored family counts, reused/retained template, cut and pacing. |
| `moment.maintained`, `moment.reused`, `moment.rewound`, `moments.finished`, `moment.survey`, `apply_times` | `nora/subject/sandbox_{registration,trial,apply_time}.py` records materialized cuts, maintenance/rewind timings, source scan results and per-table apply-time coverage. |
| `revocation.acquired`, `revocation.refreshed` | `nora/subject/sandbox_{restore,registration,index}.py` records the authority read at replay/restore/index boundaries and the overlay digest/count on refresh. |
| `watchdog.paused`, `watchdog.stopped` | `evals/template_watchdog.py` records pacing pauses and the stop trigger with measured resource statistics. |
| `measurement_bound`, `grading_contract`, `calibration_inputs`, `control_comparison` | Eval measurement, grading contract, and judge-control writers record the selected measurement mode, contract hash/text, oracle and controls, and comparison. |
| `journey_cohort`, `external_service_inputs`, `subject_config`, `subject_ready` | `evals/{journey_cohort,services,__main__,backbone}.py` records bindings to retained inputs, generated config digest, and subject file fingerprints. |
| `journey_wake_census`, `journey_report`, `corpus_report` | `evals/rebuilt/autonomous_journey.py` and `evals/__main__.py` record the observed wake census, journey status/report reference, and retained corpus report. |

Finished spans can carry `nora.session.started` and `nora.session.terminal`,
`nora.tools.surface`, `nora.proposal.sources`, and assembled
`model_response_choice` events. Consult the emitting code at the run's head
for their attributes. `validate_events` also recognizes
`transport_failed`, `judge_error`, `judge_verdict` and `decision_input`
when reading older or externally supplied captures.

In the compact digest, the first request in an invocation shows the full
message outline. Each later request keeps the preceding request's unchanged
prefix up to `message_offset` and lists the messages from that offset onward.
An offset below the previous message count means the request replaced or
dropped part of its history. Compact request tool calls show the name and call
ID. Their arguments are on `tool_started`. Successful transport attempts
add a `wire` field to the request with latency in nanoseconds and response
chunk count. Retries, errors, cancellations, non-200 statuses, unavailable
captures and transports without a matching request retain their own rows.
`--full` retains the entire request and call boundaries. A text part marked `unparsed` has context whose block boundaries the digest
could not establish. `none` marks parts without a block outline. System
messages are marked `not_inspected`.

The compact digest groups repeated warning and error logs within a trial by
logger, level and message after replacing timestamps and IDs in the grouping
key. It shows the first message and its event ID, the count, and the last
event ID. `--full` shows each warning or error separately. Every raw event ID
remains eligible for citation within its trial.

## Receipt fields

`ReceiptDirectory.write` and its row helpers in `evals/receipt.py` define
the suite receipt.

| Field | Meaning |
| --- | --- |
| `schema_version`, `receipt_id` | Format version and content ID of the receipt. |
| `plan_digest`, `subject_sha`, `lock_hash`, `source_cut` | Hash of adjacent `plan.json`, subject checkout, judge lock and declared source boundary. |
| `validity.restore_check`, `stopped` | Restore gate result and run stop reason/trial, when present. |
| `trials[]` | Ordered trial ID/corpus, execution/validity/behavior and usage. Optional validity reason, index coverage, replay IDs and hashes, checkpoint and unreplayed kinds describe what was measurable. A parallel capture can carry a direct `case_id`. |
| `cases[]` | Versioned case/corpus, group, pass@k and pass^k, judges that served answers and any judge stop. |
| `corpora[]` | Corpus, declared k, binding statistic and whether that bound held. |
| `usage` | Aggregate request, token, cache, latency, external-call and DB-read counters. A null counter is unavailable. |
| `revocation_authority`, `template_reuse` | Optional authority and saved-template reuse binding. |

Within a trial, follow the semantic clock from stimuli and settlement. The
event's `time_ns` is capture time. Follow writes or links through observed
effects, graph rows and the relevant tool result. Missing telemetry leaves
that step unverified.
