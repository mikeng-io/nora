"""Command: python -m nora.memory.adapters.cutover STEP --config PATH --cutover JSON.

It builds the cutover catch-up's inputs from the candidate config, policy and identity, and runs one
of its steps on the restored result, which is the database the config's URL names. The operator's
JSON holds what no file of production says: the instants, Nora's own accounts and the rulings.
Reports hold counts, and the lists for the operator hold ids only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora import config
from nora.access import EmptyPersons, IdentityAccess, SocialPreferenceUnavailableError
from nora.app.composition_stores import managed_identity
from nora.app.wake_poller import wake_policy
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.reminders import PROACTIVE_KIND
from nora.infra.embedder import fingerprint
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.schema import (
    MESSAGES,
    PROFILE_DISPUTE,
    REMINDERS,
    SOCIAL_ITEM,
    SOCIAL_PERCEPTION,
    SOCIAL_POLL,
)
from nora.memory.adapters.cutover_check import check_settled
from nora.memory.adapters.cutover_import import import_graph
from nora.memory.adapters.cutover_settle import SettleInputs, plan_settle, settle
from nora.memory.adapters.cutover_vectors import VectorSource
from nora.memory.adapters.register_stored import _registration_policy
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_settle import SettleRulings, require_ruled, waiting
from nora.persons import load_persons
from nora.policy import Policy
from nora.subject.backfill_state import saved_since

#: The live database's name. The result is installed under it only after every check passes.
_LIVE = "nora"
_FINISHED_URL = "CUTOVER_FINISHED_URL"


class CutoverFile(BaseModel):
    """The operator's JSON. An unknown key is refused, so a misspelt ruling can't be lost."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stop: AwareDatetime
    snapshot_at: AwareDatetime
    #: Nora's own account ids on each platform, every alias a message can name her by.
    self_ids: dict[str, frozenset[str]]
    #: Only for a unit the finished copy holds no cursor for.
    backfill_began: dict[str, AwareDatetime] = Field(default_factory=dict)
    unworked: dict[str, int] = Field(default_factory=dict)
    due: dict[str, Literal["sent", "send"]] = Field(default_factory=dict)
    disputes: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    def rulings(self) -> SettleRulings:
        return SettleRulings(due=self.due, disputes=self.disputes)


@dataclass(frozen=True, slots=True)
class Report:
    """What a step prints, and whether the window may go on."""

    step: str
    ok: bool
    counts: Mapping[str, Any] = field(default_factory=dict)
    waiting: tuple[str, ...] = ()


async def run_step(
    step: str, *, cfg: Any, policy: Policy, file: CutoverFile,
    finished: AsyncEngine, result: AsyncEngine,
) -> Report:
    """Run one step on `result`. `finished` is only read."""
    await _refuse_wrong_databases(finished, result)
    try:
        if step == "import":
            return await _import(cfg, file, finished, result)
        await _refuse_unimported(finished, result)
        async with _access(cfg, policy, result) as (access, persons):
            inputs = await _inputs(cfg, policy, file, finished, result, access, persons)
            if step == "plan":
                plan = await plan_settle(result, inputs, file.rulings())
                left = tuple(f"{q.question}:{q.row}" for q in waiting(
                    plan.questions, file.rulings(),
                ))
                return Report(step, not left, {
                    "owed": len(plan.owed), "questions": len(plan.questions),
                    "proactive": plan.proactive,
                }, left)
            if step == "settle":
                return Report(step, True, asdict(await settle(result, inputs, file.rulings())))
            plan = await plan_settle(result, inputs, file.rulings())
            require_ruled(plan.questions, file.rulings())
            check = await check_settled(result, inputs, owed=len(plan.owed))
            return Report(step, not check.failures, check.counts, check.failures)
    except GraphImportError as exc:
        return Report(step, False, {"refused": exc.code}, exc.details or (str(exc),))
    except SocialPreferenceUnavailableError:
        return Report(step, False, {"refused": "social_preference_unavailable"})


async def _import(
    cfg: Any, file: CutoverFile, finished: AsyncEngine, result: AsyncEngine,
) -> Report:
    report = await import_graph(
        finished, result, accepted_unworked=file.unworked, wake_policy=wake_policy(cfg.cognition),
    )
    return Report("import", True, {
        "copied": {name: count.copied for name, count in sorted(report.table_counts.items())
                   if count.copied},
        "translated_references": report.translated_references,
        "tombstones": len(report.tombstones),
        "history_rows": report.history_rows_imported,
    })


async def _refuse_wrong_databases(finished: AsyncEngine, result: AsyncEngine) -> None:
    """The steps write to the result, so it is never the live database or a finished copy."""
    names, clocks = [], []
    for engine in (finished, result):
        async with engine.connect() as conn:
            names.append(await conn.scalar(sa.select(sa.func.current_database())))
            clocks.append(await conn.scalar(sa.select(sa.func.to_regnamespace("nora_eval_clock"))))
    if _LIVE in names:
        raise SystemExit(f"refused: a database is named {_LIVE!r}, the live one")
    if names[0] == names[1]:
        raise SystemExit("refused: the finished copy and the result are one database")
    if clocks[1] is not None:
        raise SystemExit("refused: the result has the backfill clock, so it is a finished copy")


async def _refuse_unimported(finished: AsyncEngine, result: AsyncEngine) -> None:
    """Without the import a settle would find nothing to do, and every check would be zero."""
    held: list[int] = []
    for engine in (finished, result):
        async with engine.connect() as conn:
            held.append((await conn.execute(
                sa.select(sa.func.count()).select_from(REGISTRY).where(REGISTRY.c.kind == "claim"),
            )).scalar_one())
    if held[1] < held[0]:
        raise GraphImportError("not_imported", "the result lacks claims of the finished copy")


@asynccontextmanager
async def _access(
    cfg: Any, policy: Policy, engine: AsyncEngine,
) -> AsyncIterator[tuple[IdentityAccess, Any]]:
    """The identity backend the release would use, and the file's people when it is the file."""
    if cfg.identity.backend != "managed":
        persons = load_persons(cfg.identity_file)
        yield IdentityAccess.for_files(persons, policy), persons
        return
    managed = await managed_identity(cfg, EmptyPersons(), policy, engine)
    try:
        yield managed.services.access, None
    finally:
        if managed.session is not None:
            await managed.session.close()


async def _inputs(
    cfg: Any, policy: Policy, file: CutoverFile, finished: AsyncEngine, result: AsyncEngine,
    access: IdentityAccess, persons: Any,
) -> SettleInputs:
    emission = EmissionPolicy(cfg.cognition.wake.emission)
    async with result.connect() as conn:
        platforms = set(await conn.scalars(sa.select(MESSAGES.c.platform).distinct()))
        named = set(await conn.scalars(sa.union(
            sa.select(REMINDERS.c.requester_person_id).where(
                REMINDERS.c.state.in_(("pending", "firing")), REMINDERS.c.kind != PROACTIVE_KIND,
            ),
            sa.select(PROFILE_DISPUTE.c.disputed_by).where(
                PROFILE_DISPUTE.c.recorded_at > file.snapshot_at,
            ),
        )))
        social = set(await conn.scalars(sa.union(
            *(sa.select(table.c.person) for table in (SOCIAL_ITEM, SOCIAL_PERCEPTION, SOCIAL_POLL)),
        )))
    if missing := sorted(p for p in platforms if not file.self_ids.get(p)):
        raise GraphImportError(
            "missing_input", "Nora's own accounts aren't named on every platform",
            details=tuple(f"self_ids:{platform}" for platform in missing),
        )
    # `canonical_person` returns an unknown id unchanged under the file backend; this doesn't.
    known = {person: await access.identity_ids(person) for person in sorted(named)}
    people = {person: ids[0] for person, ids in known.items() if ids}
    if unknown := sorted(named - people.keys()):
        raise GraphImportError(
            "missing_input", "the identity backend doesn't know who asked",
            details=tuple(f"person:{person}" for person in unknown),
        )
    registered = RegistrationScope(
        policy, persons, access=None if access.is_file_backend else access,
    )
    return SettleInputs(
        stop=file.stop, snapshot_at=file.snapshot_at,
        backfill_began=await _began(file, finished, _units(policy)), rooms=policy,
        person=lambda person: people.get(person, person),
        registration=SqlItemRegistration(
            registered, RuntimeRevisions(cfg.model_dump(), policy, persons), emission=emission,
        ),
        self_ids=lambda platform: file.self_ids[platform],
        opted_out=await _opted_out(access, sorted(p for p in social if p)),
        emission=emission,
        vectors=VectorSource(finished, fingerprint(cfg.memory.index.embedder_model)),
    )


async def _opted_out(access: IdentityAccess, people: Iterable[str]) -> frozenset[str]:
    """Who opted out. Nobody can say whether an unknown person did, so they count as opted out."""
    out: set[str] = set()
    for person in people:
        if await access.identity_ids(person) is None:
            out.add(person)
        else:
            out |= await access.social_off_ids((person,))
    return frozenset(out)


def _units(policy: Policy) -> list[str]:
    return sorted({room.unit for room in policy.rooms() if room.unit})


async def _began(
    file: CutoverFile, finished: AsyncEngine, units: Iterable[str],
) -> dict[str, datetime]:
    """Each unit's gap start: the finished copy's own cursor, else the operator's word."""
    if stray := sorted(file.backfill_began.keys() - set(units)):
        raise GraphImportError(
            "invalid_ruling", "a start names a unit the policy doesn't have",
            details=tuple(f"backfill_began:{unit}" for unit in stray),
        )
    async with finished.connect() as conn:
        cursors = await conn.scalar(sa.select(
            sa.func.to_regclass("nora_eval_clock.backfill_cursor").is_not(None),
        ))
    began: dict[str, datetime] = {}
    missing = []
    for unit in units:
        since = await saved_since(finished, unit) if cursors else None
        if since is not None and unit in file.backfill_began:
            raise GraphImportError(
                "invalid_ruling", "the finished copy says when this unit's backfill began",
                details=(f"backfill_began:{unit}",),
            )
        since = since or file.backfill_began.get(unit)
        if since is None:
            missing.append(f"backfill_began:{unit}")
        else:
            began[unit] = since
    if missing:
        raise GraphImportError(
            "missing_input", "a unit has neither a cursor nor a start", details=tuple(missing),
        )
    return began


def read_file(path: Path) -> CutoverFile:
    try:
        return CutoverFile.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"refused: the cutover JSON is unusable: {exc.strerror}") from None
    except ValidationError as exc:
        # Where and what kind only: a wrong path could name a file of secrets.
        wrong = "; ".join(
            f"{e['loc'][0] if e['loc'] and e['loc'][0] in CutoverFile.model_fields else '?'}: "
            f"{e['type']}" for e in exc.errors(include_input=False, include_url=False)
        )
        raise SystemExit(f"refused: the cutover JSON is unusable: {wrong}") from None


async def _run(args: argparse.Namespace) -> Report:
    cfg = config.load(args.config, require_secrets=False)
    result_url = cfg.credentials.get(cfg.store.database_url_env)
    finished_url = os.environ.get(_FINISHED_URL)
    if not result_url or not finished_url:
        raise SystemExit(f"both {cfg.store.database_url_env} and {_FINISHED_URL} must be set")
    policy = _registration_policy(cfg.policy_file, args.channel_directory)
    finished, result = create_readonly_sql_engine(finished_url), create_sql_engine(result_url)
    try:
        return await run_step(
            args.step, cfg=cfg, policy=policy, file=read_file(args.cutover),
            finished=finished, result=result,
        )
    finally:
        await finished.dispose()
        await result.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one step of the graph cutover's catch-up")
    parser.add_argument("step", choices=("import", "plan", "settle", "check"))
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--cutover", type=Path, required=True, metavar="JSON",
                        help="The operator's instants, accounts and rulings")
    parser.add_argument("--channel-directory", type=Path, metavar="JSON",
                        help="Offline Discord room-channel snapshot, as register_stored takes it")
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(_run(args))
    except sa.exc.StatementError as exc:
        # The error's own text quotes the row it failed on, and a row holds people's messages.
        cause = getattr(exc.orig, "__cause__", None)
        where = [str(value) for source, name in (
            (exc.orig, "sqlstate"), (cause, "table_name"), (cause, "constraint_name"),
        ) if (value := getattr(source, name, None))]
        raise SystemExit(
            f"failed: {args.step}: a database error: {' '.join([type(exc.orig).__name__, *where])}",
        ) from None
    print(json.dumps(asdict(report), indent=2, sort_keys=True))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
