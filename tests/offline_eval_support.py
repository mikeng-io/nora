"""Config, agent, doctrine, and tag pieces the offline eval harness reads.

Pieces from `nora.agent.factory`, `nora.agent.guards`, `nora.config`,
`nora.doctrine.loader`, `nora.persons`, and `nora.tag` funnel through here.
Most names below are straight re-exports or thin pass-through wrappers that
change no behavior.

This is test support, not deployed code: `nora/__main__.py` does not import it
and no deployed path reaches it. Its consumer is `tests/offline_eval_harness.py`,
and `tests/` has no import contract.

Several of the places that build a Nora are in this file, each smaller than
the deployed construction of the same component. They serve two unit tests —
R-97's silence twins and the deterministic evaluators — because those run a
case with a SCRIPTED model and the rebuilt layer cannot.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import sqlalchemy as sa

from nora.agent import factory
from nora.agent import tool_choice as tool_choice_module
from nora.agent.factory import create_client, create_model_provider
from nora.agent.guards import LeakGuard
from nora.agent.registry import ToolRegistry
from nora.agent.whereis import Circle
from nora.app.agent_runner import LiveAgentRunner
from nora.app.fire import FirePath, proactive_occasion
from nora.app.proactive_screen import ProactiveScreen
from nora.config import Config, ConfigError
from nora.config import load as load_config
from nora.doctrine.loader import Doctrine, DoctrineStore
from nora.domain.models import DeliveryStatus, PersonRef, TranscriptRow
from nora.domain.notes import Note, NoteRevision
from nora.domain.reminders import Reminder, ReminderState
from nora.domain.standing import Standing
from nora.engagement.stages.deliver import BUDGET_STOP_REASONS as _BUDGET_STOP_REASONS
from nora.infra.sql.engine import create_sql_engine
from nora.obs.metrics import Metrics
from nora.persons import Persons, load_persons
from nora.policy import permissive_policy
from nora.tag import is_tagged
from nora.testing import (
    BACKED_TOOLS,
    EVAL_CIRCLE_ID,
    CannedParkingProvider,
    CannedPresenceReader,
    CannedRouteSource,
    CannedSearchProvider,
    CannedStreetParkingProvider,
    CannedTransitSource,
    CannedWeatherProvider,
    FakeAdapter,
    FakeObservationStore,
    FakeRosterSource,
    InMemoryNoteStore,
    InMemoryStandingStore,
    transcript_rows,
)
from nora.testing.fakes import FakeRecordStore

#: The single person the eval harness identity (`_IDENTITY_TOML`) maps — the
#: harness's `+852111` sender resolves to this person_id (kept as the REAL
#: production person id, e.g. "miles_novak", so a `--seed-production` run reads the
#: actual Honcho card/conclusions instead of a synthetic "miles" that has none).
#: The eval `Circle`'s roster is exactly this,
#: so the harness room (also just this person) is a verified subset and the
#: R-31 disclosure gate PERMITS `location_read`/`place_list`.
_EVAL_PERSON_ID = "miles_novak"

#: The unit `nora.policy.permissive_policy()` resolves EVERY conversation
#: to (`_PermissivePolicy.conversation`'s hardcoded default) — the note and
#: fact tiers are keyed on `Conversation.unit` (DEC-105), so a seed read
#: under any other unit string would seed rows the eval room's assembler
#: can never reach, silently discarding the seed rather than injecting it.
_EVAL_UNIT = "nora"

#: The SHIPPED table, deliberately WITHOUT `[llm.budgets]`. An eval measures the
#: agent as the repo defines it, so runs stay comparable across deployments and
#: across time — folding in a per-deployment delta would make a trajectory's
#: verdict depend on whichever config.toml happened to be on the machine.
#:
#: The cost: once an operator raises a cap, an eval judges `ToolBudget` against
#: a ceiling production no longer enforces, so a trajectory that is legal in
#: production can fail here. That is the right way round — evals get stricter,
#: never laxer, and the divergence shows up as a failing eval rather than as a
#: passing one that proved nothing.
REPLY_GUARD_BUDGETS = ToolRegistry().budgets()
# What the doctrine loader's tool-catalogue gate checks backticked prose
# against, so an eval run loads the shipped doctrine under the same rule
# production does.
TOOL_NAMES = ToolRegistry().tool_names()

__all__ = [
    "BACKED_TOOLS",
    "REPLY_GUARD_BUDGETS",
    "TOOL_NAMES",
    "Config",
    "ConfigError",
    "Doctrine",
    "DoctrineStore",
    "LeakGuard",
    "Metrics",
    "Persons",
    "ProductionSeed",
    "build_eval_tool_registry",
    "build_live_participation_runner",
    "build_live_runner",
    "build_production_seed",
    "create_client",
    "create_model_provider",
    "is_tagged",
    "load_config",
    "load_persons",
    "run_proactive_act_case",
    "seed_from_dict",
]


#: The stop reasons that mean a BUDGET cap ended the turn rather than the
#: model. Re-exported, never re-typed: `evals` may not import
#: `nora.engagement`, and the copy that lived in `evals/evaluators.py` was
#: hand-written and WRONG — five of its six strings never appear in the field
#: it guarded, so the guard was dead for the life of the participation suite.
#: One name the code increments against, which is this repo's own rule for a
#: label vocabulary.
BUDGET_STOP_REASONS = _BUDGET_STOP_REASONS


#: OmniRoute serves cached completions (`x-omniroute-cache: HIT`, ~12ms, zero
#: cost) and honours neither `Cache-Control: no-cache` nor its own
#: `x-omniroute-cache: bypass`. A suite reading the cache
#: is replaying old answers: every `sample: n` returns one verdict n times by
#: construction, so the determinism control reports what the cache remembers
#: rather than whether the model is stable.
NO_CACHE_HEADERS = {"x-omniroute-no-cache": "true"}


log = logging.getLogger("nora.app.eval_support")


def eval_base_url(configured: str) -> str:
    """The LLM base url a live eval should use.

    `[llm] base_url` is CONTAINER-side (`host.docker.internal`), which does not
    resolve on the host an eval is usually run from — so every live suite here
    fails with a bare `APIConnectionError` unless it is run inside the
    container. `NORA_EVAL_BASE_URL` overrides it.

    One function rather than the same `os.environ.get` at four call sites,
    because the failure it prevents is not a crash: a suite whose model calls
    all fail still produces verdicts (the gate fails closed, the agent says
    nothing), and "the room heard nothing" is the EXPECTED answer for most
    participation cases. The participation suite reported 10/15 correct and
    "false-speaks: none" with not one call having succeeded. An override that
    only some suites honour is how that happens twice.
    """
    return os.environ.get("NORA_EVAL_BASE_URL") or configured


def load_eval_config(candidates: tuple[Path, ...]) -> Config:
    """Try each candidate path in order; raise the last `ConfigError` if none load.

    `config.toml` (tracked in git, per-deployment) is preferred; `config.example.toml`
    (committed) is the fallback for a local `config.toml` predating the schema.
    """
    last_error: ConfigError | None = None
    for candidate in candidates:
        try:
            cfg = load_config(candidate)
        except ConfigError as exc:
            last_error = exc
            continue
        # SAY WHICH ONE. The fallback is silent, and a worktree has no
        # `config.toml` — so a suite run from one would measure the TEMPLATE
        # while reporting numbers as if they were the deployment's: eval keys
        # such as `judge_samples`, `journey_samples` and the judge model differ
        # (`docs/operations/eval-sop.md`).
        if candidate.name != "config.toml":
            log.warning(
                "eval config: %s has no config.toml; measuring %s instead. "
                "Its model and sample counts are the TEMPLATE's, not the "
                "deployment's — see docs/operations/eval-sop.md.",
                candidate.parent, candidate.name,
            )
        return cfg
    if last_error is None:
        raise ValueError("no config candidates provided")
    raise last_error


def build_live_runner(
    cfg: Config, *, effort: str | None = None,
    skills_dir: str | Path | None = None,
) -> LiveAgentRunner:
    """Build the REAL, networked `LiveAgentRunner` — Nora's actual model — for
    the eval harness's live path (`tests.offline_eval_harness.run_case(..., live=True)`).

    This is the one place the offline eval harness reaches a live model. It mirrors
    `nora.app.composition.build_dependencies`'s runner tail EXACTLY — same
    `cfg.llm` tier, same `ModelSource` over one client, same retry policy — so a
    live eval drives the SAME model configuration production does. The one
    deliberate difference is `skills_dir=None`: the eval/offline runners leave the
    on-demand skill layer INERT (`nora.app.agent_runner.LiveAgentRunner.__init__`
    documents this convention), so a live eval measures the doctrine+tools loop
    without the DEC-50 skill layer. A run in the deployed shape passes the real
    `cfg.doctrine.dir.parent / "skills"`.

    `effort` overrides `cfg.llm.reasoning_effort` for THIS run only — the
    drift-checking use case ("does the current harness agree with the config
    value, or with the ADR that picked it?") must be able to compare effort
    levels WITHOUT rewriting `config.toml` between runs. None = use the shipped
    config value, which is what a plain gate run wants.

    The model under test is `cfg.llm` (Nora's production model), NOT
    `cfg.evals.judge_model` — the judge is a separate, cheaper grader built
    elsewhere. Raises if the LLM key env (`cfg.llm.api_key_env`) is unset, so a
    live run fails loudly at construction rather than at the first token.
    """
    api_key = os.environ.get(cfg.llm.api_key_env, "")
    if not api_key:
        raise ValueError(
            f"live eval runner needs the LLM key: environment variable "
            f"{cfg.llm.api_key_env} is not set"
        )
    tier = cfg.llm
    if effort is not None:
        # `cfg.llm` is a frozen pydantic model — model_copy, not assignment.
        tier = tier.model_copy(update={"reasoning_effort": effort})
    client = create_client(base_url=eval_base_url(tier.base_url), api_key=api_key)
    models = factory.ModelSource(
        client=client,
        spec=factory.ModelSpec(
            model=tier.model, max_tokens=tier.max_tokens, temperature=tier.temperature,
            reasoning_effort=tier.reasoning_effort,
        ),
    )
    return LiveAgentRunner(
        models=models,
        retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
        # The runner's `skills_dir` is typed `Path | None`; accept str for the
        # caller's convenience and normalize here.
        skills_dir=Path(skills_dir) if skills_dir is not None else None,
        agent_name=cfg.agent.name,
    )


def build_live_participation_runner(
    cfg: Config, *, effort: str | None = None, model: str | None = None,
    skills_dir: str | Path | None = None,
) -> LiveAgentRunner:
    """The participation occasion's live runner — `build_live_runner`'s mirror
    of `composition.build_dependencies`'s `participation_runner` tail.

    The one difference that matters: `tool_choice=AFTER_SPEAKING` ("auto"),
    because a determination must be able to end in SILENCE and the tag tier's
    `FIRST_CALL` ("required") pin makes that inexpressible — under it the
    model must call something on the first pass and the only terminal call is
    `reply_send`. An eval that graded participation on the tag runner would be
    measuring a model forbidden from the outcome the suite exists to grade.

    `model` overrides `cfg.llm.model` the way `effort` overrides the effort.
    It exists because `evals.run --model` was accepted, printed in the reported
    command, and silently ignored by the act suite, so every act number was
    labelled with whatever `config.toml` happened to say.
    """
    api_key = os.environ.get(cfg.llm.api_key_env, "")
    if not api_key:
        raise ValueError(
            f"live eval runner needs the LLM key: environment variable "
            f"{cfg.llm.api_key_env} is not set"
        )
    tier = cfg.llm
    if effort is not None:
        tier = tier.model_copy(update={"reasoning_effort": effort})
    if model is not None:
        tier = tier.model_copy(update={"model": model})
    client = create_client(base_url=eval_base_url(tier.base_url), api_key=api_key)
    return LiveAgentRunner(
        models=factory.ModelSource(
            client=client,
            spec=factory.ModelSpec(
                model=tier.model, max_tokens=tier.max_tokens,
                temperature=tier.temperature,
                reasoning_effort=tier.reasoning_effort,
                tool_choice=tool_choice_module.AFTER_SPEAKING,
            ),
        ),
        retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
        skills_dir=Path(skills_dir) if skills_dir is not None else None,
        agent_name=cfg.agent.name,
    )


def build_eval_tool_registry(
    *, notes: Any | None = None, note_unit: str = _EVAL_UNIT,
    clock: Any | None = None,
    observations: Any | None = None,
) -> ToolRegistry:
    """A `ToolRegistry` wired with the canned eval backends (F4): `weather_read`,
    `web_search`, `place_read`, `route_search`, `transit_read`, `location_read` and `place_list`
    answer `ok` instead of `unavailable`, so the live routing gate no longer
    confounds a real leak with a fallback-on-failure. `BACKED_TOOLS` names exactly
    what this backs. The presence tools clear the R-31 subset gate because the
    eval `Circle`'s roster is the one eval person and the harness room is that same
    person (a verified subset).

    `route_search`/`transit_read` are `cast` because `ToolRegistry` types them as the concrete
    `RouteClient`/`TransitClient`, not a port — the canned doubles match the one
    method each tool calls (`place_read`/`route_search`, `arrivals`) but not the class.

    `notes` is the harness's note store. Without one both note readers are
    registered with a `None` store, so `note_read` and `note_search` answer
    `unavailable` — and the `<notes>` block renders a title and a description
    only, never the body. A `-known` knowledge-cut twin would then differ from
    its `-unknown` twin by one index line containing no answer, backed by a
    tool that says it cannot look; a pair that cannot flip measures nothing.

    `note_unit` is a constant here rather than a resolver: every seeded
    row lands in the eval unit by construction (`seed_from_dict`), and a
    row keyed anywhere else silently never renders.

    """
    extra: dict[str, Any] = {}
    if clock is not None:
        extra["clock"] = clock
    return ToolRegistry(
        weather=CannedWeatherProvider(),
        parking=CannedParkingProvider(),
        street_parking=CannedStreetParkingProvider(),
        search=CannedSearchProvider(),
        route=cast(Any, CannedRouteSource()),
        transit=cast(Any, CannedTransitSource()),
        presence=CannedPresenceReader(),
        circles=(Circle(circle_id=EVAL_CIRCLE_ID, person_ids=frozenset({_EVAL_PERSON_ID})),),
        # The observation Record's reads (`poll_list`, `poll_read`,
        # `room_state_read`, `record_query`'s kind branch): wired whenever the
        # caller holds a store — production always does — so a live run's
        # routing is measured against the same wired surface, `nothing_found`
        # over an empty room rather than `unavailable` for a missing seam.
        observations=observations,
        **extra,
    )


@dataclass(frozen=True)
class ProductionSeed:
    """Read-only production-context snapshot an eval can start from.

    `tests.offline_eval_harness.run_case(..., live=True, seed=...)` injects REAL production
    context into the fake stores so the model sees a prompt SHAPE close to what
    production assembles — real transcript rows — while
    every write the run makes still lands in the fakes (zero contamination of
    the live store, and reproducible across runs because the seed is a fixed
    snapshot, not a live read).

    Built by `build_production_seed` (the only place allowed to touch the real
    stores from the eval path) or hand-built in a test. `recents` are
    `TranscriptRow`s remapped onto the eval room's conversation id.

    These are the read surfaces the eval path exercises (`FakeRecordStore` only
    serves `recent(...)`, and `InMemoryStandingStore`/`InMemoryNoteStore` serve
    `standing`/`notes`), so seeding exactly those is what changes the
    model-visible prompt without pretending the eval is something it is not.

    `standing` is the single latest row across every conversation, remapped
    onto the eval room by the caller (`tests.offline_eval_harness.run_case`) — there is no
    "the eval room's own position" in production, so the closest production
    shape is whatever position Nora most recently held anywhere. `notes` pairs
    a `Note` with its HEAD `NoteRevision` (what `InMemoryNoteStore.standing`
    reads), read under `_EVAL_UNIT` so they land where the eval's
    `permissive_policy()` resolves every room to (see that constant's
    docstring).
    """

    recents: tuple[TranscriptRow, ...] = ()
    standing: Standing | None = None
    notes: tuple[tuple[Note, NoteRevision], ...] = ()


async def build_production_seed(
    cfg: Config, *, recents_limit: int = 12,
) -> ProductionSeed:
    """Read a production-shaped context snapshot from the REAL stores
    (the Postgres transcript, standing and notes), read-only, for `ProductionSeed`.

    This is the one place the eval path touches the live stores. It reads
    exactly what `TranscriptInjection` would
    assemble in production and returns it as a fixed snapshot — the caller hands
    it to `run_case`, which injects it into the FAKE stores, so no eval run ever
    writes to the live database.

    `recents_limit` rows are taken from the transcript, newest-first across
    EVERY conversation (a production room's id is not the eval room's, and the
    point is a realistic prompt shape, not one exact thread), remapped onto the
    eval room. If the deployment env is missing (`cfg.store.database_url_env`)
    this raises rather than silently seeding an empty snapshot — a
    seeded run without the deployment env would measure nothing.
    """

    database_url = os.environ.get(cfg.store.database_url_env, "")
    if not database_url:
        raise ValueError(
            f"build_production_seed needs the deployment database: environment "
            f"variable {cfg.store.database_url_env} is not set"
        )
    engine = create_sql_engine(database_url)
    recents: list[TranscriptRow] = []
    standing: Standing | None = None
    notes: list[tuple[Note, NoteRevision]] = []
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                sa.text(
                    "SELECT id, sender_id, sender_name, ts, body, is_nora, "
                    "delivery_status, raw_json, quoted_ts, media_json, person_id "
                    "FROM messages ORDER BY ts DESC LIMIT :n"
                ),
                {"n": recents_limit},
            )
            rows = result.all()

            # Standing: the single latest position across every conversation —
            # there is no "the eval room's own position" in production, so the
            # closest shape is whatever Nora most recently held anywhere. The
            # caller remaps `platform`/`conversation_id` onto the eval room
            # (S4's key), never this function — the eval room's ids are an
            # `evals/` concern this module has no business naming.
            standing_row = (await conn.execute(sa.text(
                "SELECT platform, conversation_id, body, fold_count, updated_at, "
                "last_folded_row_id FROM standing "
                "ORDER BY updated_at DESC LIMIT 1"
            ))).one_or_none()
            if standing_row is not None:
                standing = Standing(**dict(standing_row._mapping))

            # Notes: every live (unretired) note in the eval unit, paired
            # with its HEAD revision — the exact shape `InMemoryNoteStore.
            # standing` reads back (module docstring), so seeding `.notes`/
            # `.revisions` from these pairs reproduces what `SqlNoteStore.
            # standing` would have returned in production.
            note_rows = (await conn.execute(
                sa.text(
                    "SELECT n.id, n.unit, n.title, n.description, "
                    "n.uncertainty, n.closing_condition, n.anchor_date, "
                    "n.anchor_entity_ids, n.established_in, n.created_at, "
                    "n.head_revision_id, n.retired_at, n.replaced_by, "
                    "n.retire_reason, n.revisit_at, n.strikes, "
                    "n.last_wake_revision_id, n.event_id, n.reminder_id, "
                    "r.id AS rev_id, r.note_id AS rev_note_id, "
                    "r.body AS rev_body, r.parent_revision_id, r.written_at, "
                    "r.established_by, r.instruction_sha256, r.model "
                    "FROM note n JOIN note_revision r "
                    "ON r.id = n.head_revision_id "
                    "WHERE n.unit = :ws AND n.retired_at IS NULL "
                    "ORDER BY n.created_at"
                ),
                {"ws": _EVAL_UNIT},
            )).all()
            for nrow in note_rows:
                note = Note(
                    id=nrow.id, unit=nrow.unit, title=nrow.title,
                    description=nrow.description, uncertainty=nrow.uncertainty,
                    closing_condition=nrow.closing_condition,
                    anchor_date=nrow.anchor_date,
                    anchor_entity_ids=tuple(nrow.anchor_entity_ids),
                    established_in=nrow.established_in, created_at=nrow.created_at,
                    head_revision_id=nrow.head_revision_id,
                    retired_at=nrow.retired_at, replaced_by=nrow.replaced_by,
                    retire_reason=nrow.retire_reason, revisit_at=nrow.revisit_at,
                    strikes=nrow.strikes,
                    last_wake_revision_id=nrow.last_wake_revision_id,
                    event_id=nrow.event_id, reminder_id=nrow.reminder_id,
                )
                revision = NoteRevision(
                    id=nrow.rev_id, note_id=nrow.rev_note_id, body=nrow.rev_body,
                    parent_revision_id=nrow.parent_revision_id,
                    written_at=nrow.written_at, established_by=nrow.established_by,
                    instruction_sha256=nrow.instruction_sha256, model=nrow.model,
                )
                notes.append((note, revision))

    finally:
        await engine.dispose()
    for row in rows:
        recents.append(
            TranscriptRow(
                id=row.id, sender_id=row.sender_id, sender_name=row.sender_name,
                ts=row.ts, body=row.body, is_nora=bool(row.is_nora),
                # `DeliveryStatus(...)` from the raw column string — the same
                # decode `SqlRecordStore._row` uses, so the seed row matches a
                # production `recent()` row exactly (`str(enum)` would be
                # `"DeliveryStatus.PENDING"`, a value the DB never holds).
                delivery_status=DeliveryStatus(row.delivery_status),
                raw_json=row.raw_json, quoted_ts=row.quoted_ts,
                media_json=row.media_json, person_id=row.person_id,
            )
        )
    return ProductionSeed(recents=tuple(recents), standing=standing,
                          notes=tuple(notes))


def _seed_id(n: int, kind: str) -> str:
    """UUID-SHAPED, like the real stores' ids — the same rule
    `InMemoryNoteStore._shaped_id` states: the shape is what R-18's
    identifier screen reads, so a case seed's ids must look like the thing
    they stand in for. Deterministic, so a failure reproduces."""
    return f"{n:08x}-0000-4000-8000-{ord(kind[0]):012x}"


def seed_from_dict(raw: dict[str, Any], *, now_ms: int | None = None) -> ProductionSeed:
    """Build a `ProductionSeed` from a case file's `seed:` mapping
    (`evals/corpora/participation.yaml`) — the per-case seed of `Case.from_dict`.

    EVERYTHING is keyed to `_EVAL_UNIT` ("nora"). That is the footgun:
    the note tier is unit-keyed
    (DEC-105) and the eval room resolves to this unit through
    `permissive_policy()`, so a seed row keyed anywhere else silently
    vanishes — the case would grade a prompt missing the very block it is
    about, and the knowledge-cut twin would "pass" for the wrong reason.

    Shape (all keys optional):

        seed:
          transcript:             # prior room messages, oldest first
            - "plain body"                       # the eval member speaks
            - {name: "Grant", body: "..."}     # another (unmapped) member
          standing: "where the conversation had got to"
          notes:
            - {title, description, body, uncertainty?, closing_condition?}

    **`now_ms`.** Every seeded timestamp is rendered as an age
    (`nora.agent.prefill._age`), so the base they walk forward from has to be
    a REAL recent instant — the same discipline `_gate_records` uses for the
    Relevance Gate fixture, and for the same reason: a frozen historical
    constant only looks safe. It does not raise, does not fail a test, and the
    age it prints keeps growing every calendar day it sits untouched.
    Defaults to `datetime.now(UTC)` so direct callers (the two direct-call
    tests in `tests/test_evals_participation.py`) need not pass it;
    `tests.offline_eval_harness.run_case` passes the SAME `now_ms` it
    then stamps the judged (incoming, untagged) line with, so the transcript
    ends strictly BEFORE that line — oldest to newest, judged line last —
    instead of the two being computed from two independent reads of the
    clock a few lines apart.
    """
    if now_ms is None:
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
    recents: list[TranscriptRow] = []
    speakers: dict[str, tuple[str, str]] = {}   # name -> (sender_id, person-ish id)
    transcript_entries = raw.get("transcript") or []
    # The window ends ONE STEP before `now_ms` (last entry at `now_ms -
    # 60_000`), leaving the judged line — stamped at `now_ms` by `run_case` —
    # strictly the newest thing `FakeRecordStore.recent`'s `(ts, id)` sort
    # sees, so it renders LAST rather than sorting above the window it is
    # read against.
    ts_base = now_ms - len(transcript_entries) * 60_000
    for i, entry in enumerate(transcript_entries):
        if isinstance(entry, str):
            name, body = "Miles", entry
        else:
            name, body = entry["name"], entry["body"]
        if name not in speakers:
            if name == "Miles":
                speakers[name] = ("+852111", _EVAL_PERSON_ID)
            else:
                # An unmapped member: resolved to NO person, like a sender
                # identity.toml does not know.
                speakers[name] = (f"+8529{len(speakers):03d}", "")
        sender_id, person_id = speakers[name]
        recents.extend(transcript_rows(
            [body], sender_id=sender_id, sender_name=name,
            person_id=person_id or None,
            ts_base=ts_base + i * 60_000, id_start=1000 + i,
        ))

    standing = None
    if raw.get("standing"):
        # platform/conversation_id deliberately blank: `run_case` remaps the
        # position onto the eval room (S4's key), exactly as it does for a
        # `--seed-production` snapshot.
        standing = Standing(
            platform="", conversation_id="", body=raw["standing"],
            fold_count=1, updated_at=now_ms,
        )

    notes: list[tuple[Note, NoteRevision]] = []
    for n, entry in enumerate(raw.get("notes") or []):
        note_id = _seed_id(0x1000 + n, "note")
        revision_id = _seed_id(0x2000 + n, "rev")
        note = Note(
            id=note_id, unit=_EVAL_UNIT,
            title=entry["title"], description=entry["description"],
            uncertainty=entry.get("uncertainty", "open"),
            closing_condition=entry.get("closing_condition", "the room settles it"),
            established_in="g1", created_at=now_ms + n,
            head_revision_id=revision_id,
            anchor_date=entry.get("anchor_date", 20260901),
        )
        revision = NoteRevision(
            id=revision_id, note_id=note_id, body=entry["body"],
            parent_revision_id=None, written_at=now_ms + n,
            established_by="case-seed",
        )
        notes.append((note, revision))

    return ProductionSeed(recents=tuple(recents), standing=standing, notes=tuple(notes))


# The proactive ACT suite: the REAL FirePath
# over one `kind="proactive"` row with the REAL ProactiveScreen in front of it,
# graded on what the room heard (speak with must_cite, or silent).
# ---------------------------------------------------------------------------

#: The eval person, as `Persons` — the same `miles_novak`/`+852111` the harness
#: identity maps, built in memory so the decide drive needs no temp file.
# A REAL-SHAPED ROOM, not one synthetic member: a roster of one person with no
# aliases cannot express a note written in the group's own handles with
# nothing joining those handles to the roster. A fixture that cannot express
# the defect grades a model on a problem it will never be given.
#
# Aliases are what the group actually types — the `@handle` a note's body is
# written in — so a case can put one in a note and be graded on whether she
# resolves it from the index or spends a tool call on it.
_EVAL_PERSONS = Persons(
    by_person={
        "miles_novak": PersonRef(
            person_id="miles_novak", name="Miles",
            aliases=("熱咖啡", "mapleleaf"),
        ),
        "grant": PersonRef(
            person_id="grant", name="Grant",
            aliases=("明明",),
        ),
        "ada": PersonRef(person_id="ada", name="Ada"),
        "ben": PersonRef(person_id="ben", name="Ben"),
    },
    index={
        ("signal", "+852111"): "miles_novak",
        ("signal", "+852222"): "grant",
        ("signal", "+852333"): "ada",
        ("signal", "+852444"): "ben",
        ("discord", "u-miles"): "miles_novak",
        ("discord", "u-grant"): "grant",
        ("discord", "u-ada"): "ada",
        ("discord", "u-ben"): "ben",
    },
)
_EVAL_MEMBER = "+852111"
@dataclass(frozen=True)
class ProactiveActDrive:
    """What one act run did: the fire path's outcome string (`sent`,
    `silent`, `failed_*`, or the screen's `cancelled_*`), what the room
    heard, how the loop ended, and whether the silence counter moved.
    `screened` is the `ProactiveScreen` verdict — `None` when the row was
    admitted and a model was called."""

    outcome: str
    sent: tuple[str, ...]
    stop_reason: str | None
    silence: int
    screened: str | None
    #: `nora_silent_failures_total{audience="proactive"}`, summed: a send the
    #: guards refused, a budget cut, an invocation error. A `silent` outcome
    #: with one of these behind it is a malfunction, not a decision.
    silent_failures: int = 0


async def run_proactive_act_case(
    cfg: Config, *, runner: Any, now: datetime, row: Mapping[str, Any],
    transcript: Sequence[Any], standing: str | None, notes: Sequence[Mapping[str, Any]],
    note_moved: bool = False,
) -> ProactiveActDrive:
    """One act case: seed the eval room, build the row the Cognition session's
    `remind` would have written, put it through the REAL `ProactiveScreen`
    and — if admitted — the REAL `FirePath.run` with the proactive runner
    (`tool_choice=auto`), and read back what the room heard.

    `row` is `{note: <title>, intent, decided_hours_ago}`; `transcript`,
    `standing` and `notes` take `seed_from_dict`'s shapes; `note_moved`
    appends a TAG-PATH revision after the row was linked, which is exactly
    what the screen cancels on (39 D11) — no model is called for it.
    """
    seed = seed_from_dict({
        "transcript": list(transcript), "standing": standing or "",
        "notes": [dict(n) for n in notes],
    })
    note_store = InMemoryNoteStore()
    for note, revision in seed.notes:
        note_store.notes[note.id] = note
        note_store.revisions[revision.id] = revision
    linked = next((n for n, _ in seed.notes if n.title == row["note"]), None)
    if linked is None:
        raise ValueError(f"act case names note {row['note']!r} that its notes do not seed")
    reminder = Reminder(
        id=uuid.uuid4(), requester_person_id="nora", platform="signal",
        conversation_id="g1", conversation_type="group", text=str(row["intent"]),
        created_at=now - timedelta(hours=float(row.get("decided_hours_ago", 6))),
        due_at=now, state=ReminderState.FIRING, fired_at=None, outcome=None,
        kind="proactive",
        payload={
            "note_id": linked.id, "revision_id": linked.head_revision_id,
            "note_title": linked.title, "intent": str(row["intent"]),
        },
    )
    if note_moved:
        await note_store.append_revision(
            unit=_EVAL_UNIT, note_id=linked.id,
            body=f"{seed.notes[0][1].body}\nSettled by the room.",
            parent_revision_id=linked.head_revision_id, established_by="tag:eval",
            now_ms=int(now.timestamp() * 1000) - 60_000,
        )
    refusal = await ProactiveScreen(policy=permissive_policy(), notes=note_store).refusal(reminder)
    if refusal is not None:
        _state, why = refusal
        return ProactiveActDrive(outcome=why, sent=(), stop_reason=None, silence=0, screened=why)

    metrics = Metrics()
    records = FakeRecordStore()
    for r in seed.recents:
        records.rows.append({
            "id": r.id, "platform": "signal", "conversation_id": "g1",
            "sender_id": r.sender_id, "sender_name": r.sender_name,
            "person_id": r.person_id, "ts": r.ts, "body": r.body, "is_nora": r.is_nora,
            "delivery_status": r.delivery_status, "quoted_ts": r.quoted_ts,
            "raw_json": r.raw_json, "media_json": r.media_json,
        })
    standing_store = InMemoryStandingStore()
    if seed.standing is not None:
        await standing_store.write(standing=Standing(
            platform="signal", conversation_id="g1", body=seed.standing.body,
            fold_count=1, updated_at=int(now.timestamp() * 1000) - 3_600_000,
        ))
    doctrine = DoctrineStore(
        cfg.doctrine.dir, strict=cfg.doctrine.strict, reload="never",
        canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
        trigger=cfg.engagement.trigger.text, language_hint=cfg.doctrine.language_hint,
        tool_names=TOOL_NAMES, metrics=metrics,
    )
    adapter = FakeAdapter()
    path = FirePath(
        persons=_EVAL_PERSONS, records=records,
        doctrine_store=doctrine, metrics=metrics, runner=runner,
        adapters={"signal": cast(Any, adapter)},
        registry=build_eval_tool_registry(
            notes=note_store,
            # Production's FirePath registry always holds the observation
            # Record, so this eval surface must too — empty, since nothing
            # seeds one, which is `nothing_found` rather than a withheld tool.
            observations=FakeObservationStore()),
        canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
        ai_peer="nora", context_window=cfg.store.context_window,
        limits=factory.build_limits(
            output_tokens=cfg.llm.limits.output_tokens, turns=cfg.llm.limits.turns,
            total_tokens=cfg.llm.limits.total_tokens,
        ),
        timeout_seconds=cfg.heartbeat.timeout_seconds, clock=lambda: now,
        rosters={"signal": FakeRosterSource(groups={"g1": (frozenset({_EVAL_MEMBER}),)})},
        event_registry={"proactive": proactive_occasion},
        standing=standing_store, notes=note_store, policy=permissive_policy(),
        proactive_runner=runner,
    )
    outcome = await path.run([reminder])
    counts: dict[str, float] = {}
    for (name, labels), value in metrics.snapshot().items():
        if name == "nora_llm_stop_reason_total" and value:
            reason = dict(labels).get("reason", "")
            if reason:
                counts[reason] = counts.get(reason, 0.0) + value
    stop_reason = (
        sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if counts else None
    )
    silent_failures = sum(
        value for (name, labels), value in metrics.snapshot().items()
        if name == "nora_silent_failures_total"
        and dict(labels).get("audience") == "proactive"
    )
    return ProactiveActDrive(
        outcome=outcome, sent=tuple(adapter.texts), stop_reason=stop_reason,
        silence=int(metrics.get("nora_proactive_silence_total", platform="signal")),
        screened=None, silent_failures=int(silent_failures),
    )
