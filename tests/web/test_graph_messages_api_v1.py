"""Web tests for `graph` `messages` (`GET /v1/graph/messages`) on Nora's public v1 API door.

The read itself is proved against Postgres in `tests/infra/test_direct_transcript.py`; this
module proves the door serves it to the signed-in person only, pages it, and masks location.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.app.api import build_public_door, public_routes
from nora.conversation import DirectScope
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.domain.transcript_history import RecordHit, RecordQuery
from nora.obs.metrics import Metrics
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TS = int(NOW.timestamp() * 1000) - 60_000
TOKEN = "synthetic-messages-token"  # noqa: S105 — synthetic test fixture
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
SCOPE = DirectScope(unit="u1", rooms=(("signal", "+85200000001"),),
                    aliases=frozenset({"+85200000001"}))


def _hit(row_id: int, body: str, *, nora: bool = False) -> RecordHit:
    return RecordHit("signal", "+85200000001", TranscriptRow(
        id=row_id, sender_id="nora" if nora else "+85200000001", sender_name=None,
        ts=TS + row_id, body=body, is_nora=nora, delivery_status=DeliveryStatus.SENT,
        raw_json=None, person_id=None if nora else "alice",
        media_json='[{"sha256": "' + "a" * 64 + '", "media_type": "image/png", "size": 3}]'
        if row_id == 1 else None,
    ))


class _Rows:
    def __init__(self, hits: tuple[RecordHit, ...]) -> None:
        self.hits = hits

    async def context_rows(self, q: RecordQuery, *, as_of_ms: int, unit: str | None = None,
                           wake_rooms: frozenset[str] | None = None, direct: bool = False):
        assert (q.rooms, unit, wake_rooms, direct) == (SCOPE.rooms, "u1", SCOPE.aliases, True)
        kept = sorted((h for h in self.hits if h.row.ts < q.end_ms),
                      key=lambda h: (h.row.ts, h.row.id), reverse=True)
        return tuple(reversed(kept[:q.limit])), len(kept) > q.limit, frozenset()


async def _door(aiohttp_client: Any, hits: tuple[RecordHit, ...]) -> Any:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    await bindings.register(
        person=ManagedPerson(person_id="alice", lifecycle=PersonLifecycle.ACTIVE,
                             display_name="Alice"),
        account=ManagedAccount(
            account_id="acct-alice", person_id="alice", platform="signal",
            identifiers=frozenset({Identifier("signal", "phone", "+85200000001")}),
            state=AccountState.BOUND,
        ),
    )
    sessions.mint(TOKEN, PersonSession(
        session_id="sess-alice", external_id="alice", authenticated_at=NOW,
        expires_at=NOW + timedelta(hours=1), methods=("code",),
    ))

    async def _scope(viewer: str) -> DirectScope | None:
        return SCOPE if viewer == "alice" else None

    routes = public_routes(bindings=bindings, sessions=sessions, direct_scope=_scope,
                           transcript=_Rows(hits), screen=lambda _text: None)
    return await aiohttp_client(build_public_door(
        routes=routes, metrics=Metrics(), bindings=bindings, sessions=sessions,
    ))


async def test_the_door_pages_the_signed_in_persons_direct_room(aiohttp_client: Any) -> None:
    client = await _door(aiohttp_client, (
        _hit(1, "photo"), _hit(2, "meet at 22.3193, 114.1694", nora=True), _hit(3, "thanks"),
    ))

    first = await client.get("/v1/graph/messages?limit=2", headers=HEADERS)
    body = (await first.json())["payload"]
    rest = await client.get(
        f"/v1/graph/messages?limit=2&cursor={body['next_cursor']}", headers=HEADERS)
    older = (await rest.json())["payload"]

    assert first.status == 200 and rest.status == 200
    assert [(i["text"], i["said_by"], i["person_id"]) for i in body["items"]] == [
        ("thanks", "person", "alice"),
        (body["items"][1]["text"], "nora", None),
    ]
    assert "22.3193" not in body["items"][1]["text"]
    assert [i["text"] for i in older["items"]] == ["photo"]
    assert older["items"][0]["attachments"] == [{"key": "a" * 64, "media_type": "image/png"}]
    assert older["next_cursor"] is None


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer someone-else"}])
async def test_the_door_refuses_a_caller_who_is_not_signed_in(
    aiohttp_client: Any, headers: dict[str, str],
) -> None:
    client = await _door(aiohttp_client, (_hit(1, "photo"),))

    resp = await client.get("/v1/graph/messages", headers=headers)

    assert resp.status == 401


async def test_a_malformed_cursor_is_a_bad_request(aiohttp_client: Any) -> None:
    client = await _door(aiohttp_client, (_hit(1, "photo"),))

    resp = await client.get("/v1/graph/messages?cursor=e30", headers=HEADERS)

    assert resp.status == 400


def test_partial_messages_wiring_is_refused() -> None:
    with pytest.raises(ValueError, match="provided together"):
        public_routes(bindings=FakeBindingStore(), sessions=FakeSessionAuthority(),
                      transcript=_Rows(()))
