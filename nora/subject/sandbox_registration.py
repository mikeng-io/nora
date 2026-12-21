"""Postgres templates containing the cutover graph at each restored cut.

A template is owned by its run unless the run keeps it; kept templates persist
until `drop_kept` removes them."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeVar
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from nora import memory as memory_area
from nora.config import MemoryIndexConfig
from nora.domain.graph_stimuli import EmissionPolicy
from nora.infra.embedder import fingerprint
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationsUnavailableError,
    capture_restore_revocations,
    install_revocations_in,
)
from nora.infra.sql.item_registration import DEFAULT_EMISSION_POLICY
from nora.infra.sql.migrations_runner import current_revision, head_revision
from nora.infra.sql.schema import MESSAGES
from nora.persons import Persons, load_persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy
from nora.subject.bridge_stubs import GuildChannels
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.sandbox import _maintenance, _sibling, sandbox_as_of, sandbox_database
from nora.subject.sandbox_index import index_sandbox
from nora.subject.sandbox_lock import live_slots_held, template_clone_lock_async
from nora.subject.sandbox_restore import (
    _same_schema_copy,
    harness_engine,
    require_revocation_authority,
    verify_restored_cut,
)
from nora.subject.sandbox_trial import MomentSurvey, trim_trial, verify_trial_cut
from nora.subject.trial_time_gate import prepare_rewind_indexes

_LOG = logging.getLogger(__name__)
T = TypeVar("T")
_Key = tuple[str, str, datetime, str, str, str, str, str, str]
_DEFAULT_MODEL = MemoryIndexConfig().embedder_model
_TRIAL_GATE_SECONDS = 5.0


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _source_tag(source_url: str) -> str:
    return _digest(make_url(source_url).database or "")[:12]


def _kept_pattern(source_url: str) -> str:
    return f"^nora_e6_(kept|head|moment)_{_source_tag(source_url)}_[0-9a-f]{{24}}$"


async def _admin(source_url: str, statements: Callable[[AsyncConnection], Awaitable[T]]) -> T:
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            return await statements(conn)
    finally:
        await admin.dispose()


async def _exists(source_url: str, name: str) -> bool:
    async def read(conn: AsyncConnection) -> bool:
        return bool(await conn.scalar(
            sa.text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}))
    return await _admin(source_url, read)


def _moment_marker(name: str, cut: datetime, registration_cut: datetime) -> str:
    return f"nora-e6-verified-v1|{name}|{cut.isoformat()}|{registration_cut.isoformat()}|"


async def _vacuum_moment(url: str) -> float:
    started = time.monotonic()
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("VACUUM (ANALYZE)"))
    except DBAPIError as exc:
        raise EvidenceError(f"moment vacuum unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    return time.monotonic() - started


async def _seal_moment(source_url: str, name: str, marker: str) -> None:
    async def seal(conn: AsyncConnection) -> None:
        # Put the receipt in the server catalog so it survives a later run.
        # It counts as verification only after the database disallows connections.
        statement = await conn.scalar(sa.text(
            "SELECT format('COMMENT ON DATABASE %I IS %L', CAST(:name AS text), "
            "CAST(:marker AS text))"
        ), {"name": name, "marker": marker})
        quote = conn.dialect.identifier_preparer.quote_identifier
        await conn.execute(sa.text(statement))
        await conn.execute(sa.text(f"ALTER DATABASE {quote(name)} ALLOW_CONNECTIONS false"))
        if await conn.scalar(sa.text(
            "SELECT EXISTS (SELECT FROM pg_stat_activity WHERE datname = :name)"
        ), {"name": name}):
            await conn.execute(sa.text(f"COMMENT ON DATABASE {quote(name)} IS NULL"))
            raise EvidenceError("moment seal: database still has connections")
    await _admin(source_url, seal)


async def _rename(source_url: str, name: str, kept: str) -> None:
    async def rename(conn: AsyncConnection) -> None:
        quote = conn.dialect.identifier_preparer.quote_identifier
        await conn.execute(sa.text(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = :t AND pid <> pg_backend_pid()"
        ), {"t": name})
        await conn.execute(sa.text(f"ALTER DATABASE {quote(name)} RENAME TO {quote(kept)}"))
    await _admin(source_url, rename)


async def _drop(source_url: str, name: str) -> None:
    async def drop(conn: AsyncConnection) -> None:
        quote = conn.dialect.identifier_preparer.quote_identifier
        await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quote(name)}"))
    await _admin(source_url, drop)


async def kept_templates(source_url: str) -> tuple[str, ...]:
    """Kept registered templates for this source, by name."""
    async def read(conn: AsyncConnection) -> tuple[str, ...]:
        return tuple(await conn.scalars(sa.text(
            "SELECT datname FROM pg_database WHERE datname ~ :pattern ORDER BY datname"
        ), {"pattern": _kept_pattern(source_url)}))
    return await _admin(source_url, read)


async def drop_kept(source_url: str) -> tuple[str, ...]:
    """Drop every kept registered template for this source; a connected one fails loudly."""
    async def drop(conn: AsyncConnection) -> tuple[str, ...]:
        quote = conn.dialect.identifier_preparer.quote_identifier
        names = tuple(await conn.scalars(sa.text(
            "SELECT datname FROM pg_database WHERE datname ~ :pattern ORDER BY datname"
        ), {"pattern": _kept_pattern(source_url)}))
        for name in names:
            await conn.execute(sa.text(f"DROP DATABASE {quote(name)}"))
        return names
    return await _admin(source_url, drop)


def require_file_identity(backend: str) -> None:
    if backend == "managed":
        raise EvidenceError("cutover registration: identity.backend=managed is unsupported")


def _registration_inputs(
    policy: str, identity: str, channels: GuildChannels | None,
) -> tuple[Policy, Persons]:
    try:
        with TemporaryDirectory(prefix="nora-eval-registration-") as directory:
            policy_path = Path(directory) / "policy.toml"
            identity_path = Path(directory) / "identity.toml"
            policy_path.write_text(policy, encoding="utf-8")
            identity_path.write_text(identity, encoding="utf-8")
            loaded = memory_area.wire.load_registration_policy(
                policy_path, StaticChannelDirectory(channels=channels))
            return loaded, load_persons(identity_path)
    except memory_area.wire.MissingRegistrationGuildError:
        raise EvidenceError(
            "cutover registration: Discord channel snapshot is missing a guild",
        ) from None
    except Exception as exc:  # noqa: BLE001 -- policy and identity details are private
        raise EvidenceError(f"cutover registration failed ({type(exc).__name__})") from None


async def _register(
    url: str, cut: datetime, policy: Policy, persons: Persons, *, started: float,
    batch_size: int, before_batch: Callable[[], Awaitable[None]] | None,
    emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
) -> None:
    evidence = current()
    if evidence is None:
        raise EvidenceError("cutover registration requires a capturing run")
    engine = harness_engine(url)

    def progress(step: str, rows: int) -> None:
        evidence.record("build.progress", step=step, rows=rows,
                        seconds=round(time.monotonic() - started, 1))

    try:
        counts = await memory_area.wire.register_rows(
            engine, policy=policy, persons=persons, progress=progress,
            batch_size=batch_size, before_batch=before_batch,
        )
        progress("bootstrap_ready", 0)
        unavailable = await bootstrap_ready(engine, emission)
        async with engine.connect() as conn:
            rows = await conn.execute(sa.select(
                REGISTRY.c.kind, sa.func.count(),
            ).where(REGISTRY.c.kind.in_(("item", "aggregate"))).group_by(REGISTRY.c.kind))
            totals: dict[str, int] = dict(rows.all())
            messages_with_unit = await conn.scalar(
                sa.select(sa.func.count()).where(MESSAGES.c.unit.is_not(None)))
    except EvidenceError:
        raise
    except Exception as exc:  # noqa: BLE001 -- private SQL parameters and identity stay out of evidence
        raise EvidenceError(f"cutover registration failed ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    evidence.record(
        "registration.restored", cut=cut.isoformat(),
        registered={family: report.registered for family, report in counts.items()},
        items=totals.get("item", 0), aggregates=totals.get("aggregate", 0),
        messages_with_unit=messages_with_unit, seconds=time.monotonic() - started,
        replay_unavailable=unavailable,
    )


class RegisteredTemplates:
    """Cache through run teardown. Rename retained templates by key for reuse only on exact matches.
    They persist until drop_kept."""

    def __init__(
        self, stack: AsyncExitStack, *, source_cut: str = "", code_sha: str = "",
        keep: bool = False, revocation_authority_url: str | None = None,
        reuse_template: str | None = None, reuse_commits: tuple[str, ...] = (),
        reuse_moments: bool = False, registration_batch_size: int = 2000,
        before_registration_batch: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._stack = stack
        self._source_cut = source_cut
        self._code_sha = code_sha
        self._keep = keep
        self.reuse_template = reuse_template
        self._reuse_commits = reuse_commits
        self._reuse_moments = reuse_moments
        self._registration_batch_size = registration_batch_size
        self._before_registration_batch = before_registration_batch
        self.reused_template_commit: str | None = None
        self.reused_moment_commit: str | None = None
        self._revocation_authority_url = revocation_authority_url
        self._owner = uuid4().hex[:12]
        self._templates: dict[_Key, tuple[str, AsyncExitStack | None]] = {}
        self._sources: dict[str, str] = {}
        self._moments: dict[tuple[str, str, datetime], str] = {}
        self._slow_kept_gates: set[tuple[str, str, datetime, datetime]] = set()
        self._published: set[str] = set()
        self._revocations: dict[str, RestoreRevocations] = {}
        self._lock = asyncio.Lock()

    def database_name(self, source_url: str, *, registered: bool = False) -> str:
        kind = "template" if registered else "trial"
        return self._pending_name(source_url, kind)

    def _pending_name(self, source_url: str, kind: str) -> str:
        return f"nora_e6_{kind}_{_source_tag(source_url)}_{self._owner}_{uuid4().hex[:12]}"

    def kept_name(self, source_url: str, key: _Key) -> str:
        # The address, not the credentials: a rotated password still finds its templates.
        url = make_url(key[0])
        digest = _digest(json.dumps((url.host, url.port, url.database, *key[1:]), default=str))
        return f"nora_e6_kept_{_source_tag(source_url)}_{digest[:24]}"

    async def sweep(self, source_url: str, *, include_owner: bool = False) -> tuple[str, ...]:
        """Drop disconnected E6 databases for this source. While another run holds a live slot,
        its idle databases look abandoned, so only this owner's are dropped then."""
        alone = live_slots_held() <= 1
        source = _source_tag(source_url)
        pattern = f"^nora_e6_(template|trial|head)_{source}_[0-9a-f]{{12}}_[0-9a-f]{{12}}$"
        admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
        quote = admin.dialect.identifier_preparer.quote_identifier
        dropped = []
        try:
            async with admin.connect() as conn:
                names = await conn.scalars(sa.text(
                    "SELECT datname FROM pg_database WHERE datname ~ :pattern "
                    "AND NOT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE datname = pg_database.datname) ORDER BY datname"
                ), {"pattern": pattern})
                for name in names:
                    mine = name.rsplit("_", 2)[1] == self._owner
                    if (mine and not include_owner) or (not mine and not alone):
                        continue
                    try:
                        # Without FORCE, Postgres also refuses a connection that races the scan.
                        await conn.execute(sa.text(f"DROP DATABASE {quote(name)}"))
                    except DBAPIError as exc:
                        _LOG.warning("eval orphan drop failed (%s)", type(exc).__name__)
                    else:
                        dropped.append(name)
        finally:
            await admin.dispose()
        return tuple(dropped)

    async def discard_published(self, source_url: str) -> None:
        """Roll back kept names this build published before the watchdog stopped it."""
        for name in sorted(self._published):
            try:
                await _drop(source_url, name)
            except DBAPIError as exc:
                _LOG.warning("eval stopped build drop failed (%s)", type(exc).__name__)

    async def _publish(self, source_url: str, name: str, kept: str) -> None:
        # A concurrent run with the same key may publish first; its copy is the same template,
        # so this build's own copy is left to its owner's drop and never claimed as published.
        async with template_clone_lock_async(_sibling(source_url, kept)):
            if await _exists(source_url, kept):
                return
            # Track the name before the DDL: cancellation can race a committed rename.
            self._published.add(kept)
            await _rename(source_url, name, kept)

    async def _source_for(self, source_url: str) -> str:
        head = head_revision()
        url = make_url(source_url)
        key = (url.host, url.port or 5432, url.database, self._source_cut, self._code_sha, head)
        kept = f"nora_e6_head_{_source_tag(source_url)}_{_digest(json.dumps(key))[:24]}"
        if kept in self._sources:
            return _sibling(source_url, self._sources[kept])
        evidence = current()
        if self._keep and await _exists(source_url, kept):
            source_name = kept
            if evidence is not None:
                evidence.record("source_copy.reused", database=kept)
        else:
            name = self._pending_name(source_url, "head")
            async with AsyncExitStack() as pending:
                source = await pending.enter_async_context(
                    _same_schema_copy(source_url, name=name, migration_head=head))
                if source == source_url:
                    if url.database is not None:
                        self._sources[kept] = url.database
                    return source_url
                if self._keep:
                    await self._publish(source_url, name, kept)
                    source_name = kept
                else:
                    self._stack.push_async_callback(pending.pop_all().aclose)
                    source_name = name
            if evidence is not None:
                evidence.record("source_copy.built", database=source_name)
        self._sources[kept] = source_name
        return _sibling(source_url, source_name)

    async def get(
        self, source_url: str, cut: datetime, *, blank: str | None,
        policy: str, identity: str, channels: GuildChannels | None, model_id: str = _DEFAULT_MODEL,
        before_build: Callable[[], Awaitable[None]] | None = None,
        emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
    ) -> str:
        async with self._lock:
            loaded_policy, persons = _registration_inputs(policy, identity, channels)
            overlay = await self._overlay(source_url)
            key = self._key(source_url, cut, policy, identity, channels, overlay, model_id,
                            emission)
            if key not in self._templates:
                if self.reuse_template is not None:
                    await self._reuse(source_url, key, self.reuse_template)
                else:
                    await self._build(source_url, key, cut, blank, overlay, loaded_policy, persons,
                                      model_id=model_id, before_build=before_build,
                                      emission=emission)
            return self._templates[key][0]

    async def rewind_moments(
        self, source_url: str, root: str, cuts: Iterable[datetime],
    ) -> tuple[str, ...]:
        """Clone and rewind the plan's distinct moments from newest to oldest."""
        previous = root
        ordered = sorted(set(cuts), reverse=True)
        if not ordered:
            raise ValueError("moment templates require at least one cut")
        registration_cut = previous_cut = ordered[0]
        populated = 0
        trim_seconds = 0.0
        started = time.monotonic()
        async with self._lock:
            if all((source_url, root, cut) in self._moments for cut in ordered):
                return tuple(self._moments[source_url, root, cut] for cut in ordered)
            if self._reuse_moments and self.reuse_template == root:
                chain = await self._kept_moment_chain(source_url, root, ordered)
                if chain is not None:
                    self._moments.update(
                        ((source_url, root, cut), name)
                        for cut, name in zip(ordered, chain, strict=True)
                    )
                    return chain
            for cut in ordered:
                key = (source_url, root, cut)
                if key not in self._moments:
                    name, elapsed = await self._rewind_one(
                        source_url, root, previous, cut, previous_cut, registration_cut,
                    )
                    self._moments[key] = name
                    populated += 1
                    trim_seconds += elapsed
                previous, previous_cut = self._moments[key], cut
        if populated and (evidence := current()) is not None:
            evidence.record("moments.finished", count=len(ordered), trim_seconds=trim_seconds,
                            seconds=time.monotonic() - started)
        return tuple(self._moments[source_url, root, cut] for cut in ordered)

    @staticmethod
    def _moment_name(source_url: str, root: str, cut: datetime, sha: str) -> str:
        digest = _digest(json.dumps((root, cut.isoformat(), sha)))[:24]
        return f"nora_e6_moment_{_source_tag(source_url)}_{digest}"

    def moment_verified_at_build(
        self, source_url: str, name: str, cut: datetime, registration_cut: datetime,
    ) -> bool:
        return (source_url, name, cut, registration_cut) in self._slow_kept_gates

    def _remember_gate(
        self, source_url: str, name: str, cut: datetime, registration_cut: datetime, seconds: float,
    ) -> None:
        if seconds >= _TRIAL_GATE_SECONDS:
            self._slow_kept_gates.add((source_url, name, cut, registration_cut))

    async def _measure_and_seal(
        self, source_url: str, name: str, kept: str, cut: datetime, registration_cut: datetime,
    ) -> float:
        started = time.monotonic()
        await verify_trial_cut(_sibling(source_url, name), round(cut.timestamp() * 1000),
                               registration_cut)
        gate_seconds = time.monotonic() - started
        await _seal_moment(source_url, name, _moment_marker(kept, cut, registration_cut)
                           + str(gate_seconds))
        self._remember_gate(source_url, kept, cut, registration_cut, gate_seconds)
        return gate_seconds

    async def _ready_kept_moment(
        self, source_url: str, name: str, cut: datetime, registration_cut: datetime,
    ) -> None:
        async def read(conn: AsyncConnection) -> tuple[bool, str]:
            allowed, marker = (await conn.execute(sa.text(
                "SELECT datallowconn, shobj_description(oid, 'pg_database') "
                "FROM pg_database WHERE datname = :name"
            ), {"name": name})).one()
            return allowed, marker or ""

        # A concurrent run may be maintaining or cloning the same kept moment.
        async with template_clone_lock_async(_sibling(source_url, name)):
            allowed, marker = await _admin(source_url, read)
            if allowed:
                # Backfill the maintenance receipt for chains built before vacuuming.
                vacuum_seconds = await _vacuum_moment(_sibling(source_url, name))
                seconds = await self._measure_and_seal(
                    source_url, name, name, cut, registration_cut)
                if (evidence := current()) is not None:
                    evidence.record("moment.maintained", template=name, cut=cut.isoformat(),
                                    status="PASS", vacuum_seconds=vacuum_seconds,
                                    gate_seconds=seconds)
                return
        prefix = _moment_marker(name, cut, registration_cut)
        if marker.startswith(prefix):
            try:
                seconds = float(marker[len(prefix):])
            except ValueError:
                return
            if math.isfinite(seconds) and seconds >= 0:
                self._remember_gate(source_url, name, cut, registration_cut, seconds)

    async def _kept_moment_chain(
        self, source_url: str, root: str, cuts: list[datetime],
    ) -> tuple[str, ...] | None:
        """Reuse a complete chain from one commit, preparing older kept links once."""
        names = set(await kept_templates(source_url))
        for sha in dict.fromkeys((self._code_sha, *self._reuse_commits)):
            if self._moment_name(source_url, root, cuts[0], sha) not in names:
                continue
            chain = tuple(self._moment_name(source_url, root, cut, sha) for cut in cuts)
            if all(name in names for name in chain):
                for cut, name in zip(cuts, chain, strict=True):
                    await self._ready_kept_moment(source_url, name, cut, cuts[0])
                self.reused_moment_commit = sha
                if (evidence := current()) is not None:
                    for cut, name in zip(cuts, chain, strict=True):
                        evidence.record("moment.reused", cut=cut.isoformat(), template=name,
                                        template_commit=sha)
                return chain
        return None

    async def survey_moments(
        self, source_url: str, root: str, cuts: Iterable[datetime], results: list[MomentSurvey],
    ) -> None:
        """Walk the chain without reusing or publishing any moment template."""
        ordered = sorted(set(cuts), reverse=True)
        if not ordered or self.reuse_template != root:
            raise EvidenceError("moment survey requires case moments and a reusable root")
        previous, previous_cut = root, ordered[0]
        async with self._lock, AsyncExitStack() as previous_owner:
            for cut in ordered:
                async with AsyncExitStack() as next_owner:
                    previous, _ = await self._rewind_one(
                        source_url, root, previous, cut, previous_cut, ordered[0],
                        survey=results, owner=next_owner,
                    )
                    await previous_owner.aclose()
                    previous_owner.push_async_callback(next_owner.pop_all().aclose)
                previous_cut = cut

    @staticmethod
    async def _prepare_indexes(url: str) -> None:
        engine = harness_engine(url)
        try:
            async with engine.begin() as conn:
                await prepare_rewind_indexes(conn)
        except DBAPIError as exc:
            raise EvidenceError(f"rewind indexes unavailable ({type(exc).__name__})") from None
        finally:
            await engine.dispose()

    async def _rewind_one(
        self, source_url: str, root: str, previous: str, cut: datetime,
        previous_cut: datetime, registration_cut: datetime, *,
        survey: list[MomentSurvey] | None = None, owner: AsyncExitStack | None = None,
    ) -> tuple[str, float]:
        # The rewind implementation is part of the derived key when reusing
        # an older registered root across implementation commits.
        kept = self._moment_name(source_url, root, cut, self._code_sha)
        evidence = current()
        retain = survey is None and (self._keep or self.reuse_template is not None)
        if survey is None and await _exists(source_url, kept):
            await self._ready_kept_moment(source_url, kept, cut, registration_cut)
            if evidence is not None:
                evidence.record("moment.reused", cut=cut.isoformat(), template=kept)
            return kept, 0.0
        name = self.database_name(source_url, registered=True)
        steps: dict[str, float] = {}
        mobility_deleted: dict[str, int] = {}
        if previous == root and survey is None:
            if not re.fullmatch(r"(?:nora_e6_(?:kept|template)_[0-9a-f_]+|.+_sb_[0-9a-f]{12})",
                                root):
                raise EvidenceError("rewind indexes require a disposable registered root")
            started = time.monotonic()
            root_url = _sibling(source_url, root)
            async with template_clone_lock_async(root_url):
                await self._prepare_indexes(root_url)
            steps["root_indexes"] = time.monotonic() - started
        async with AsyncExitStack() as pending:
            started = time.monotonic()
            url = await pending.enter_async_context(
                sandbox_database(source_url, template=previous, name=name))
            steps["clone"] = time.monotonic() - started
            if survey is not None and previous == root:
                started = time.monotonic()
                await self._prepare_indexes(url)
                steps["survey_indexes"] = time.monotonic() - started
            seconds = await trim_trial(
                url, round(cut.timestamp() * 1000), previous_cut, registration_cut=registration_cut,
                indexed=True, steps=steps,
                mobility_deleted=mobility_deleted, survey=survey,
            )
            steps["vacuum"] = await _vacuum_moment(url)
            if retain:
                steps["vacuumed_gate"] = await self._measure_and_seal(
                    source_url, name, kept, cut, registration_cut,
                )
            started = time.monotonic()
            if retain:
                await self._publish(source_url, name, kept)
            else:
                (owner if owner is not None else self._stack).push_async_callback(
                    pending.pop_all().aclose,
                )
            steps["publish"] = time.monotonic() - started
        result = kept if retain else name
        if evidence is not None:
            evidence.record("moment.rewound", cut=cut.isoformat(), template=result,
                            trim_seconds=seconds, steps_seconds=steps,
                            vacuum_seconds=steps["vacuum"], mobility_deleted=mobility_deleted)
        return result, seconds

    async def _reuse(self, source_url: str, key: _Key, name: str) -> None:
        """Resolve the original commit from the unchanged kept-template key."""
        source, source_cut, cut, _, policy, identity, channels, overlay, embedding = key
        matches = [
            sha for sha in self._reuse_commits
            if self.kept_name(source_url, (
                source, source_cut, cut, sha, policy, identity, channels, overlay, embedding,
            )) == name
        ]
        if len(matches) != 1 or not await _exists(source_url, name):
            raise EvidenceError("reuse-template: existing kept template does not match run inputs")
        url = _sibling(source_url, name)
        async with template_clone_lock_async(url):
            current_rev = await asyncio.to_thread(current_revision, url)
        if current_rev != head_revision():
            raise EvidenceError("reuse-template: kept template schema differs from checkout")
        commit, = matches
        self.reused_template_commit = commit
        self._templates[key] = (name, None)
        if (evidence := current()) is not None:
            evidence.record("registration.reused", template=name, template_commit=commit,
                            cut=cut.isoformat(), explicit=True)

    async def prebuild(
        self, source_url: str, cuts: Iterable[datetime], *, blank: str | None,
        policy: str, identity: str, channels: GuildChannels | None, parallel: int = 1,
        model_id: str = _DEFAULT_MODEL,
        before_build: Callable[[], Awaitable[None]] | None = None,
    ) -> tuple[str, ...]:
        """Keep registered templates for the requested cuts.

        Registrations can run in parallel. Restores run one at a time and
        share a migrated source copy."""
        if not self._keep or parallel < 1:
            raise ValueError("prebuild keeps its templates and builds at least one at a time")
        loaded_policy, persons = _registration_inputs(policy, identity, channels)
        async with self._lock:
            overlay = await self._overlay(source_url)
        gate = asyncio.Semaphore(parallel)

        async def one(cut: datetime) -> str:
            key = self._key(source_url, cut, policy, identity, channels, overlay, model_id)
            async with gate:
                await self._build(source_url, key, cut, blank, overlay, loaded_policy, persons,
                                  model_id=model_id, restore=self._lock, before_build=before_build)
            return self._templates[key][0]

        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(cut)) for cut in sorted(set(cuts))]
        return tuple(task.result() for task in tasks)

    def _key(
        self, source_url: str, cut: datetime, policy: str, identity: str,
        channels: GuildChannels | None, overlay: RestoreRevocations, model_id: str,
        emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
    ) -> _Key:
        # Unconfigured emission keeps the names of templates already kept.
        policy += json.dumps(emission.rules, sort_keys=True) if emission.rules else ""
        snapshot = json.dumps(channels, sort_keys=True, separators=(",", ":"))
        return (source_url, self._source_cut, cut, self._code_sha,
                _digest(policy), _digest(identity), _digest(snapshot), overlay.digest,
                fingerprint(model_id))

    async def _overlay(
        self, source_url: str, *, acquisition: str = "registered_template",
    ) -> RestoreRevocations:
        authority = require_revocation_authority(self._revocation_authority_url)
        previous = self._revocations.get(authority)
        try:
            overlay = await capture_restore_revocations(authority, previous)
        except RevocationsUnavailableError as exc:
            await self._evict(source_url, changed=False)
            raise EvidenceError(str(exc)) from None
        if previous is not None and overlay != previous:
            await self._evict(source_url)
        self._revocations[authority] = overlay
        if (evidence := current()) is not None:
            evidence.record("revocation.acquired", acquisition=acquisition,
                            **overlay.mark.as_revocation_receipt())
        return overlay

    async def _build(
        self, source_url: str, key: _Key, cut: datetime, blank: str | None,
        overlay: RestoreRevocations, policy: Policy, persons: Persons,
        *, model_id: str, restore: asyncio.Lock | None = None,
        before_build: Callable[[], Awaitable[None]] | None = None,
        emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
    ) -> None:
        candidate = self.kept_name(source_url, key)
        if await _exists(source_url, candidate):
            self._templates[key] = (candidate, None)
            if (evidence := current()) is not None:
                evidence.record("registration.reused", cut=cut.isoformat(), template=candidate)
            return
        kept = candidate if self._keep else None
        try:
            started = time.monotonic()
            name = self.database_name(source_url, registered=True)
            async with AsyncExitStack() as pending:
                async with restore or contextlib.nullcontext():
                    if before_build is not None:
                        await before_build()
                    source = await self._source_for(source_url)
                    url, _ = await pending.enter_async_context(
                        sandbox_as_of(
                            source_url, cut, template=blank, name=name, revocations=overlay,
                            revocation_authority_url=self._revocation_authority_url,
                            migrated_source=source,
                        ))
                if (evidence := current()) is not None:
                    evidence.record("build.progress", step="restored", rows=0,
                                    seconds=round(time.monotonic() - started, 1))
                await _register(
                    url, cut, policy, persons, started=started,
                    batch_size=self._registration_batch_size,
                    before_batch=self._before_registration_batch, emission=emission,
                )
                if evidence is not None:
                    evidence.record("build.progress", step="index", rows=0,
                                    seconds=round(time.monotonic() - started, 1))
                await index_sandbox(
                    url, source_url=source, model_id=model_id, projection="initialize",
                    revocation_authority_url=self._revocation_authority_url, require_vectors=False,
                    draw=False,
                )
                if kept is not None:
                    # The build's own drop then finds nothing; only a complete template is kept.
                    await self._publish(source_url, name, kept)
                    self._templates[key] = (kept, None)
                    if (evidence := current()) is not None:
                        evidence.record("registration.kept", cut=cut.isoformat(), template=kept)
                    return
                owner = pending.pop_all()
                self._stack.push_async_callback(owner.aclose)
                self._templates[key] = (name, owner)
        except RevocationsUnavailableError as exc:
            await self._evict(source_url, changed=False)
            raise EvidenceError(str(exc)) from None

    async def refresh_trial_revocations(self, source_url: str, database_url: str) -> None:
        """Install the authority's current revocations into a disposable trial clone."""
        async with self._lock:
            overlay = await self._overlay(source_url, acquisition="saved_database_trial")
            target = harness_engine(database_url)
            try:
                async with target.begin() as conn:
                    await install_revocations_in(conn, overlay)
            except Exception as exc:  # noqa: BLE001 -- install failure fails closed
                raise EvidenceError(
                    f"trial revocation refresh failed ({type(exc).__name__})",
                ) from None
            finally:
                await target.dispose()
            if (evidence := current()) is not None:
                evidence.record(
                    "revocation.refreshed",
                    digest=overlay.digest,
                    count=overlay.mark.count,
                    revision=overlay.mark.revision,
                )

    async def verify_trial(self, source_url: str, database_url: str) -> None:
        async with self._lock:
            try:
                authority = require_revocation_authority(self._revocation_authority_url)
                await verify_restored_cut(authority, database_url, acquisition="registered_trial",
                                          previous=self._revocations.get(authority))
            except RevocationsUnavailableError as exc:
                await self._evict(source_url, changed=False)
                raise EvidenceError(str(exc)) from None

    async def _evict(self, source_url: str, *, changed: bool = True) -> None:
        self._slow_kept_gates = {key for key in self._slow_kept_gates if key[0] != source_url}
        # A kept template's key carries its overlay, so only a changed overlay drops it.
        for moment_key in tuple(self._moments):
            if moment_key[0] == source_url:
                self._moments.pop(moment_key)
        for key in tuple(self._templates):
            if key[0] == source_url:
                name, owner = self._templates.pop(key)
                if owner is not None:
                    await owner.aclose()
                elif changed and name != self.reuse_template and live_slots_held() <= 1:
                    # ponytail: a kept template another live run may clone stays until
                    # `templates drop`; its key names the old overlay, so no run reuses it.
                    await _drop(source_url, name)


async def verify_saved_database_revision(source_url: str, database: str) -> str:
    """Confirm a saved database exists and sits at the checkout's migration head."""
    name = database.strip()
    if not name or name != database:
        raise EvidenceError("saved database name must be non-empty")
    head = head_revision()
    url = _sibling(source_url, name)
    try:
        async with template_clone_lock_async(url):
            current_rev = await asyncio.to_thread(current_revision, url)
    except Exception as exc:  # noqa: BLE001 -- unreachable or unmigrated DB fails closed
        raise EvidenceError(f"saved database revision unavailable ({type(exc).__name__})") from None
    if current_rev != head:
        raise EvidenceError(
            f"saved database revision {current_rev!r} does not match head {head!r}"
        )
    return head
