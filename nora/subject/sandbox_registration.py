"""Run-owned Postgres templates containing the cutover graph at each restored cut."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from nora import memory as memory_area
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationsUnavailableError,
    authority_url,
    capture_restore_revocations,
)
from nora.infra.sql.schema import MESSAGES
from nora.persons import Persons, load_persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy
from nora.subject.bridge_stubs import GuildChannels
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.sandbox import _maintenance, sandbox_as_of
from nora.subject.sandbox_restore import verify_restored_cut

_LOG = logging.getLogger(__name__)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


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


async def _register(url: str, cut: datetime, policy: Policy, persons: Persons,
                    *, started: float) -> None:
    evidence = current()
    if evidence is None:
        raise EvidenceError("cutover registration requires a capturing run")
    engine = create_sql_engine(url)
    try:
        counts = await memory_area.wire.register_rows(engine, policy=policy, persons=persons)
        unavailable = await bootstrap_ready(engine)
        async with engine.connect() as conn:
            rows = await conn.execute(sa.select(
                REGISTRY.c.kind, sa.func.count(),
            ).where(REGISTRY.c.kind.in_(("item", "aggregate"))).group_by(REGISTRY.c.kind))
            totals: dict[str, int] = dict(rows.all())
            messages_with_unit = await conn.scalar(
                sa.select(sa.func.count()).where(MESSAGES.c.unit.is_not(None)))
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
    """Cache completed templates until the owning run closes its exit stack."""

    def __init__(
        self, stack: AsyncExitStack, *, source_cut: str = "", code_sha: str = "",
    ) -> None:
        self._stack = stack
        self._source_cut = source_cut
        self._code_sha = code_sha
        self._owner = uuid4().hex[:12]
        self._templates: dict[
            tuple[str, str, datetime, str, str, str, str, str], tuple[str, AsyncExitStack]
        ] = {}
        self._revocations: dict[str, RestoreRevocations] = {}
        self._lock = asyncio.Lock()

    def database_name(self, source_url: str, *, registered: bool = False) -> str:
        kind = "template" if registered else "trial"
        source = _digest(make_url(source_url).database or "")[:12]
        return f"nora_e6_{kind}_{source}_{self._owner}_{uuid4().hex[:12]}"

    async def sweep(self, source_url: str) -> tuple[str, ...]:
        """Drop disconnected E6 databases for this source under the eval host lock."""
        source = _digest(make_url(source_url).database or "")[:12]
        pattern = f"^nora_e6_(template|trial)_{source}_[0-9a-f]{{12}}_[0-9a-f]{{12}}$"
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
                    if name.rsplit("_", 2)[1] == self._owner:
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

    async def get(
        self, source_url: str, cut: datetime, *, blank: str | None,
        policy: str, identity: str, channels: GuildChannels | None,
    ) -> str:
        snapshot = json.dumps(channels, sort_keys=True, separators=(",", ":"))
        async with self._lock:
            loaded_policy, persons = _registration_inputs(policy, identity, channels)
            authority = authority_url(source_url)
            previous = self._revocations.get(authority)
            try:
                overlay = await capture_restore_revocations(authority, previous)
            except RevocationsUnavailableError as exc:
                await self._evict(source_url)
                raise EvidenceError(str(exc)) from None
            if previous is not None and overlay != previous:
                await self._evict(source_url)
            self._revocations[authority] = overlay
            if (evidence := current()) is not None:
                evidence.record("revocation.acquired", acquisition="registered_template",
                                **overlay.mark.as_revocation_receipt())
            key = (source_url, self._source_cut, cut, self._code_sha,
                   _digest(policy), _digest(identity), _digest(snapshot), overlay.digest)
            if key not in self._templates:
                try:
                    started = time.monotonic()
                    name = self.database_name(source_url, registered=True)
                    async with AsyncExitStack() as pending:
                        url, _ = await pending.enter_async_context(
                            sandbox_as_of(
                                source_url, cut, template=blank, name=name, revocations=overlay,
                            ))
                        await _register(url, cut, loaded_policy, persons, started=started)
                        owner = pending.pop_all()
                        self._stack.push_async_callback(owner.aclose)
                        self._templates[key] = (name, owner)
                except RevocationsUnavailableError as exc:
                    await self._evict(source_url)
                    raise EvidenceError(str(exc)) from None
            return self._templates[key][0]

    async def verify_trial(self, source_url: str, database_url: str) -> None:
        async with self._lock:
            try:
                await verify_restored_cut(source_url, database_url, acquisition="registered_trial",
                                          previous=self._revocations.get(authority_url(source_url)))
            except RevocationsUnavailableError as exc:
                await self._evict(source_url)
                raise EvidenceError(str(exc)) from None

    async def _evict(self, source_url: str) -> None:
        for key in tuple(self._templates):
            if key[0] == source_url:
                _, owner = self._templates.pop(key)
                await owner.aclose()
