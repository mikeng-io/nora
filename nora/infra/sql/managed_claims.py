"""The part of `SqlBindingStore` that claims an identity's first account."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.audience import NOTICE_AUDIENCES
from nora.domain.changes import management_notice
from nora.domain.first_account import CLAIM_FIRST_ACCOUNT, PrivateChat
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    complete,
    denied,
)
from nora.infra.sql.changes import publish
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.managed_registration import is_unique_violation
from nora.infra.sql.managed_rows import _accounts_from, _operation_from
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_managed import (
    MANAGED_ACCOUNT,
    MANAGED_IDENTIFIER,
    MANAGED_OPERATION,
    MANAGED_PERSON,
)


class _ClaimRefusedError(Exception):
    """Undoes the whole claim; its text is the refusal."""


def _named_by(identifiers: Collection[Identifier]) -> sa.ColumnElement[bool]:
    held = MANAGED_IDENTIFIER.c
    return sa.tuple_(held.platform, held.kind, held.value).in_(
        sorted((i.platform, i.kind, i.value) for i in identifiers))


class SqlFirstAccounts:
    """`FirstAccountStore` over the binding store's own tables."""

    _engine: AsyncEngine
    _reads: AsyncEngine

    async def accounts_naming(
        self, identifiers: Collection[Identifier],
    ) -> tuple[ManagedAccount, ...]:
        if not identifiers:
            return ()
        account, held = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c
        named = sa.select(held.account_id).where(_named_by(identifiers))
        async with self._reads.connect() as conn:
            return _accounts_from((await conn.execute(
                sa.select(MANAGED_ACCOUNT, held.platform.label("on"), held.kind, held.value)
                .select_from(MANAGED_ACCOUNT.join(
                    MANAGED_IDENTIFIER, held.account_id == account.account_id))
                .where(account.account_id.in_(named)).order_by(account.account_id))).all())

    async def known_otherwise(self, account: ManagedAccount) -> bool:
        one, held = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c
        async with self._reads.connect() as conn:
            return bool(await conn.scalar(sa.select(sa.exists().where(
                one.platform == account.platform, one.account_id != account.account_id,
                ~sa.exists().where(
                    held.account_id == one.account_id,
                    held.kind.in_(sorted({i.kind for i in account.identifiers})))))))

    async def arrivals_of(self, person_id: str) -> tuple[OperationRecord, ...]:
        said = MANAGED_OPERATION.c
        # ponytail: walks the journal, once for each right code that is typed; index it if it shows.
        async with self._reads.connect() as conn:
            rows = (await conn.execute(
                sa.select(MANAGED_OPERATION).where(sa.or_(
                    sa.and_(said.kind == "observe_account", said.detail == person_id),
                    sa.and_(said.kind == "register_account",
                            said.snapshot["person_id"].astext == person_id),
                    sa.and_(said.kind == "authentication-session",
                            said.snapshot["binding"]["person_id"].astext == person_id)))
                .order_by(said.created_at, said.operation_id))).all()
        return tuple(_operation_from(row) for row in rows)

    async def claims(self) -> tuple[OperationRecord, ...]:
        said = MANAGED_OPERATION.c
        async with self._reads.connect() as conn:
            rows = (await conn.execute(
                sa.select(MANAGED_OPERATION).where(said.kind == CLAIM_FIRST_ACCOUNT)
                .order_by(said.created_at, said.operation_id))).all()
        return tuple(_operation_from(row) for row in rows)

    async def claim_account(
        self, *, person_id: str, account: ManagedAccount, record: OperationRecord,
    ) -> Outcome:
        try:
            async with self._engine.begin() as conn:
                if not await record_once(conn, record):
                    return complete()
                former = await _claim(conn, person_id, account)
                for holder in {person_id, former}:
                    await publish(conn, management_notice("accounts", "links", person=holder))
        except _ClaimRefusedError as refused:
            return denied(str(refused))
        except IntegrityError as error:
            if is_unique_violation(error):  # somebody bound one of them this moment
                return denied("account-changed")
            raise
        return complete()


async def first_account_door(
    engine: AsyncEngine, platform: str,
) -> tuple[datetime | None, tuple[str, ...]]:
    """Until when somebody waits for a first account, and the ids of the claimed accounts on one
    platform: all that the bridges' access list may know of the journal."""
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.text(
            "SELECT waits_until, value FROM first_account_door "
            "WHERE platform = :platform OR platform IS NULL"), {"platform": platform})).all()
    waits = [datetime.fromisoformat(row.waits_until) for row in rows if row.waits_until]
    return max(waits, default=None), tuple(sorted(row.value for row in rows if row.value))


async def talked_privately(
    engine: AsyncEngine, chat: PrivateChat, holder: Collection[str], own: Collection[str],
) -> bool:
    """Whether a private line on record was said in this chat or with its account's `holder`, and
    not with one of `own`. A fixed notice, as a code is, is no word with anybody."""
    said = MESSAGES.c
    notice = sa.and_(said.is_nora == 1, sa.or_(*(
        sa.func.coalesce(said.raw_json, "").contains(f'"source": "{audience}"', autoescape=True)
        for audience in NOTICE_AUDIENCES)))
    rooms = {chat.conversation_id, *(one.value for one in chat.identifiers)}
    async with engine.connect() as conn:
        line = await conn.scalar(sa.select(said.id).where(
            said.platform == chat.platform, said.conversation_type == "dm",
            sa.or_(said.conversation_id.in_(sorted(rooms)),
                   said.direct_owner.in_(sorted(holder))),
            sa.func.coalesce(said.direct_owner, "").not_in(sorted(own)),
            sa.not_(notice), graph_visible(MESSAGES)).limit(1))
    return line is not None


async def _claim(conn: AsyncConnection, person_id: str, account: ManagedAccount) -> str:
    """Move or insert the binding, and say who held it before: the claimer where nobody did."""
    held = MANAGED_ACCOUNT.c
    claimer = (await conn.execute(
        sa.select(MANAGED_PERSON.c.lifecycle).where(MANAGED_PERSON.c.person_id == person_id)
        .with_for_update())).one_or_none()
    if claimer is None or claimer.lifecycle != PersonLifecycle.ACTIVE.value:
        raise _ClaimRefusedError("person-changed")
    if await conn.scalar(sa.select(sa.exists().where(
            held.person_id == person_id, held.state == AccountState.BOUND.value))):
        raise _ClaimRefusedError("account-held")
    owned = (await conn.execute(sa.select(MANAGED_IDENTIFIER).where(
        _named_by(account.identifiers)))).all()
    if {str(row.account_id) for row in owned} - {account.account_id}:
        raise _ClaimRefusedError("account-changed")
    now = (await conn.execute(
        sa.select(held.person_id, held.revision).where(held.account_id == account.account_id)
        .with_for_update())).one_or_none()
    if now is None:
        await conn.execute(sa.insert(MANAGED_ACCOUNT).values(
            account_id=account.account_id, person_id=person_id, platform=account.platform,
            label=account.label, state=AccountState.BOUND.value))
    elif now.revision != account.revision or now.person_id != account.person_id:
        raise _ClaimRefusedError("account-changed")
    else:
        await conn.execute(
            sa.update(MANAGED_ACCOUNT).where(held.account_id == account.account_id).values(
                person_id=person_id, state=AccountState.BOUND.value, revoked_at=None,
                label=account.label, revision=held.revision + 1))
    known = {Identifier(row.platform, row.kind, row.value) for row in owned}
    for new in account.identifiers - known:
        await conn.execute(sa.insert(MANAGED_IDENTIFIER).values(
            platform=new.platform, kind=new.kind, value=new.value,
            account_id=account.account_id))
    return person_id if now is None else str(now.person_id)
