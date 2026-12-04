"""Run-owned Postgres templates containing the cutover graph at each restored cut."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora import memory as memory_area
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.persons import load_persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.subject.bridge_stubs import GuildChannels
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.sandbox import sandbox_as_of


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def _register(
    url: str, cut: datetime, policy: str, identity: str, channels: GuildChannels | None,
    *, started: float,
) -> None:
    evidence = current()
    if evidence is None:
        raise EvidenceError("cutover registration requires a capturing run")
    engine = create_sql_engine(url)
    try:
        with TemporaryDirectory(prefix="nora-eval-registration-") as directory:
            policy_path = Path(directory) / "policy.toml"
            identity_path = Path(directory) / "identity.toml"
            policy_path.write_text(policy, encoding="utf-8")
            identity_path.write_text(identity, encoding="utf-8")
            counts = await memory_area.wire.register_with_policy(
                engine, policy_path=policy_path, persons=load_persons(identity_path),
                channel_directory=StaticChannelDirectory(channels=channels),
            )
        async with engine.connect() as conn:
            rows = await conn.execute(sa.select(
                REGISTRY.c.kind, sa.func.count(),
            ).where(REGISTRY.c.kind.in_(("item", "aggregate"))).group_by(REGISTRY.c.kind))
            totals: dict[str, int] = dict(rows.all())
            messages_with_unit = await conn.scalar(
                sa.select(sa.func.count()).where(MESSAGES.c.unit.is_not(None)))
    except SystemExit:
        # The cutover command's missing-guild refusal carries private guild IDs.
        raise EvidenceError(
            "cutover registration: Discord channel snapshot is missing a guild",
        ) from None
    except Exception as exc:  # noqa: BLE001 -- private SQL parameters and identity stay out of evidence
        raise EvidenceError(f"cutover registration failed ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    evidence.record(
        "registration.restored", cut=cut.isoformat(),
        registered={family: report.registered for family, report in counts.items()},
        items=totals.get("item", 0), aggregates=totals.get("aggregate", 0),
        messages_with_unit=messages_with_unit, seconds=time.monotonic() - started,
    )


class RegisteredTemplates:
    """Cache completed templates until the owning run closes its exit stack."""

    def __init__(
        self, stack: AsyncExitStack, *, source_cut: str = "", code_sha: str = "",
    ) -> None:
        self._stack = stack
        self._source_cut = source_cut
        self._code_sha = code_sha
        self._templates: dict[tuple[str, str, datetime, str, str, str, str], str] = {}
        self._lock = asyncio.Lock()

    async def get(
        self, source_url: str, cut: datetime, *, blank: str | None,
        policy: str, identity: str, channels: GuildChannels | None,
    ) -> str:
        snapshot = json.dumps(channels, sort_keys=True, separators=(",", ":"))
        key = (source_url, self._source_cut, cut, self._code_sha,
               _digest(policy), _digest(identity), _digest(snapshot))
        async with self._lock:
            if key not in self._templates:
                started = time.monotonic()
                async with AsyncExitStack() as pending:
                    url, _ = await pending.enter_async_context(
                        sandbox_as_of(source_url, cut, template=blank))
                    await _register(url, cut, policy, identity, channels, started=started)
                    name = make_url(url).database
                    if name is None:
                        raise EvidenceError("cutover registration: template database name missing")
                    self._stack.push_async_callback(pending.pop_all().aclose)
                    self._templates[key] = name
            return self._templates[key]
