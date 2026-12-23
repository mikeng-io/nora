"""Web tests for `graph` `messages` (`GET /v1/graph/messages`) on Nora's public v1 API door.

The door serves the read to the signed-in person only, pages it, and masks location.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.app.api import build_public_door, public_routes
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.transcript_history import RecordHit
from nora.obs.metrics import Metrics
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from tests.unit.test_direct_transcript_reads import (
    PNG,
    FakeDirectAccess,
    FakeTranscriptRows,
    hit,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TOKEN = "synthetic-messages-token"  # noqa: S105 — synthetic test fixture
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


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

    routes = public_routes(bindings=bindings, sessions=sessions, direct_access=FakeDirectAccess(),
                           primary_unit=lambda: "u1", transcript=FakeTranscriptRows(hits),
                           screen=lambda _text: None)
    return await aiohttp_client(build_public_door(
        routes=routes, metrics=Metrics(), bindings=bindings, sessions=sessions,
    ))


async def test_the_door_pages_the_signed_in_persons_direct_room(aiohttp_client: Any) -> None:
    client = await _door(aiohttp_client, (
        hit(1, "photo", media_json=PNG),
        hit(2, "meet at 22.3193, 114.1694", nora=True),
        hit(3, "thanks"),
    ))

    first = await client.get("/v1/graph/messages?room=accounts&limit=2", headers=HEADERS)
    body = (await first.json())["payload"]
    rest = await client.get(
        f"/v1/graph/messages?room=accounts&limit=2&cursor={body['next_cursor']}", headers=HEADERS)
    older = (await rest.json())["payload"]

    assert first.status == 200 and rest.status == 200
    assert [(i["text"], i["said_by"], i["person_id"]) for i in body["items"]] == [
        ("thanks", "person", "alice"),
        (body["items"][1]["text"], "nora", None),
    ]
    assert "22.3193" not in body["items"][1]["text"]
    assert [i["text"] for i in older["items"]] == ["photo"]
    [file] = older["items"][0]["attachments"]
    blob = file.pop("blob")
    assert (file.pop("id"), file.pop("sent_at")) and file == {
        "name": None, "kind": "image", "media_type": "image/png", "size": 3}
    assert blob.pop("key") != "a" * 64 and blob == {
        "hash": "a" * 64, "media_type": "image/png", "size": 3, "width": None, "height": None}
    assert older["next_cursor"] is None


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer someone-else"}])
async def test_the_door_refuses_a_caller_who_is_not_signed_in(
    aiohttp_client: Any, headers: dict[str, str],
) -> None:
    client = await _door(aiohttp_client, (hit(1, "photo", media_json=PNG),))

    resp = await client.get("/v1/graph/messages?room=accounts", headers=headers)

    assert resp.status == 401


async def test_a_malformed_cursor_is_a_bad_request(aiohttp_client: Any) -> None:
    client = await _door(aiohttp_client, (hit(1, "photo", media_json=PNG),))

    resp = await client.get("/v1/graph/messages?room=accounts&cursor=e30", headers=HEADERS)

    assert resp.status == 400


@pytest.mark.parametrize("query", ["", "?room=", "?room=group", "?room=portal&room=accounts"])
async def test_a_reader_names_one_of_their_two_direct_rooms(
    aiohttp_client: Any, query: str,
) -> None:
    client = await _door(aiohttp_client, (hit(1, "photo", media_json=PNG),))

    assert (await client.get(f"/v1/graph/messages{query}", headers=HEADERS)).status == 400


def test_partial_messages_wiring_is_refused() -> None:
    with pytest.raises(ValueError, match="provided together"):
        public_routes(bindings=FakeBindingStore(), sessions=FakeSessionAuthority(),
                      transcript=FakeTranscriptRows(()))
