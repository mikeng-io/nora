"""Change notices a database role can forge: any role that can log in may NOTIFY, whatever its
table rights. A payload outside its contract's closed shape is unreadable and closes the streams;
a well-formed one for a real room only makes its people read again. Logs carry neither the
payload nor the listener's address."""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from nora.domain.api import ContractName
from nora.domain.changes import CHANGES_CHANNEL, ChangeKind
from nora.domain.documents import WRITTEN_COLLECTIONS
from nora.infra.sql.changes import ChangeListener
from nora.infra.sql.engine import listen_dsn
from nora.web.v1 import ChangeHub
from nora.web.v1.changes import notice_frame
from tests.infra.test_live_changes_pg import ROOM_A, TIMINGS, Live, _Heard, _stream, live

CONTENT = ChangeKind.CONTENT_CHANGED

pytestmark = pytest.mark.integration
__all__ = ["live"]

PLANTED = "planted-forgery-6d1c"
FORGED = {
    "a collection outside the contract": {"contract": "files", "collections": [PLANTED],
                                          "scope": list(ROOM_A)},
    "an extra collection": {"contract": "files", "collections": ["documents", PLANTED],
                            "scope": list(ROOM_A)},
    "a contract that publishes nothing": {"contract": "graph", "collections": ["documents"],
                                          "scope": list(ROOM_A)},
    "a scope too long": {"contract": "files", "collections": ["documents"],
                         "scope": [*ROOM_A, PLANTED]},
    "a scope too short": {"contract": "files", "collections": ["documents"],
                          "scope": [ROOM_A[0]]},
    "an unknown key": {"contract": "files", "collections": ["documents"],
                       "scope": list(ROOM_A), PLANTED: 1},
    "a loss on a feed that sends only content": {
        "contract": "files", "collections": ["documents"], "scope": list(ROOM_A),
        "kind": "access_changed"},
}


async def _forger(live: Live) -> asyncpg.Connection:
    """A fresh login role with no rights on any of Nora's tables."""
    admin = await asyncpg.connect(listen_dsn(live.url))
    name, password = f"forger_{uuid4().hex[:10]}", uuid4().hex
    try:
        await admin.execute(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
    finally:
        await admin.close()
    dsn = make_url(listen_dsn(live.url)).set(username=name, password=password)
    conn = await asyncpg.connect(dsn.render_as_string(hide_password=False))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await conn.fetch("SELECT 1 FROM documents")
    return conn


@pytest.mark.parametrize("case", list(FORGED))
async def test_a_payload_outside_its_contract_shape_is_unreadable_and_sends_nothing(
    live: Live, case: str, caplog: pytest.LogCaptureFixture,
) -> None:
    forger = await _forger(live)
    try:
        _, task, frames = await _stream(live, "alice")
        with caplog.at_level(logging.DEBUG):
            await forger.execute("SELECT pg_notify($1, $2)", CHANGES_CHANNEL,
                                 json.dumps(FORGED[case]))
            assert await live.until_marker() == ["missed"]
            await asyncio.wait_for(task, 15)
        assert frames == []
        assert PLANTED not in caplog.text and "unreadable" in caplog.text
    finally:
        await forger.close()


async def test_a_well_formed_forgery_for_a_real_room_only_makes_its_people_read_again(
    live: Live,
) -> None:
    forger = await _forger(live)
    try:
        sent: asyncio.Queue[bytes] = asyncio.Queue()
        _, task, _ = await _stream(live, "alice", sent=sent)
        payload = {"contract": "files", "collections": list(WRITTEN_COLLECTIONS),
                   "scope": list(ROOM_A)}
        await forger.execute("SELECT pg_notify($1, $2)", CHANGES_CHANNEL, json.dumps(payload))
        both = b"".join(
            notice_frame(ContractName.FILES, c, CONTENT) for c in WRITTEN_COLLECTIONS)
        assert await asyncio.wait_for(sent.get(), 15) == both  # the accepted case: a read
        assert not task.done()
    finally:
        await forger.close()


async def test_no_log_line_carries_the_listeners_address(
    clean_pg_url: str, caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "planted-dsn-password-41e0"  # noqa: S105 — synthetic test fixture
    dsn = make_url(listen_dsn(clean_pg_url)).set(password=secret, port=1)
    heard = _Heard(ChangeHub({}, TIMINGS))
    listener = ChangeListener(dsn.render_as_string(hide_password=False), heard,
                              health_interval=0.2, health_timeout=1.0, backoff=(0.05,))
    with caplog.at_level(logging.DEBUG):
        await listener.start()  # returns once the first attempt has failed
        await listener.close()
    assert "change listener connection lost" in caplog.text  # the failure was logged
    assert secret not in caplog.text
