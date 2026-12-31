"""Web tests for the `management` operation «end a session» on the public door:
`POST /v1/management/operations` and `GET /v1/management/operations/{id}`."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    complete,
    denied,
    unavailable,
)
from nora.obs.metrics import Metrics
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
PORTAL_ORIGIN = "https://portal.example"
OPERATIONS = "/v1/management/operations"
SESSIONS = "/v1/management/sessions"
TOKEN_A1 = "synthetic-end-session-token-a1"  # noqa: S105 — synthetic test fixture
TOKEN_A2 = "synthetic-end-session-token-a2"  # noqa: S105 — synthetic test fixture
TOKEN_A3 = "synthetic-end-session-token-a3"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-end-session-token-b1"  # noqa: S105 — synthetic test fixture


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class _Counting(FakeSessionAuthority):
    """Counts the ends sent. Can lose the list before the end or right after it, fail the
    end, claim an end it never made, or raise with a message."""

    def __init__(self) -> None:
        super().__init__()
        self.ends = 0
        self.list_down = False
        self.lost_after_end = False
        self.end_fails = False
        self.end_claims_only = False
        self.list_raises: str | None = None
        self.end_raises: str | None = None

    async def list_sessions(
        self, *, external_id: str,
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        if self.list_raises is not None:
            raise RuntimeError(self.list_raises)
        if self.list_down:
            return unavailable("down"), None
        return await super().list_sessions(external_id=external_id)

    async def end_session(self, *, external_id: str, session_id: str) -> Outcome:
        self.ends += 1
        if self.end_raises is not None:
            raise RuntimeError(self.end_raises)
        if self.end_fails:
            return unavailable("down")
        if self.end_claims_only:
            return complete()
        ended = await super().end_session(external_id=external_id, session_id=session_id)
        self.list_down = self.lost_after_end
        return ended


class _Journal(FakeBindingStore):
    """Can refuse journal writes without raising, as the file backend does, miss the
    record once, as a duplicate that read before another wrote, or raise with a message on
    the final write or on a read."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse_writes = False
        self.miss_once = False
        self.update_raises: str | None = None
        self.read_raises: str | None = None

    async def update_operation(self, record: OperationRecord) -> Outcome:
        if self.update_raises is not None:
            raise RuntimeError(self.update_raises)
        return await super().update_operation(record)

    async def record_operation(self, record: OperationRecord) -> Outcome:
        if self.refuse_writes:
            return denied("operator-maintained")
        return await super().record_operation(record)

    async def operation(self, operation_id: str) -> OperationRecord | None:
        # Not the records of what opened the session: without them nobody is identified.
        if operation_id.startswith(("authentication:", "passkey-session:")):
            return await super().operation(operation_id)
        if self.read_raises is not None:
            raise RuntimeError(self.read_raises)
        if self.miss_once:
            self.miss_once = False
            return None
        return await super().operation(operation_id)


async def _person(
    bindings: FakeBindingStore, sessions: FakeSessionAuthority, person_id: str,
    tokens: dict[str, str],
) -> None:
    await bindings.register(
        person=ManagedPerson(person_id, PersonLifecycle.ACTIVE, display_name=person_id),
        account=ManagedAccount(
            account_id=f"acct-{person_id}", person_id=person_id, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
            state=AccountState.BOUND,
        ),
    )
    for token, session_id in tokens.items():
        sessions.mint(token, PersonSession(
            session_id, person_id, NOW, NOW + timedelta(hours=24), ("code",)))


async def _door(
    aiohttp_client: Any, metrics: Metrics | None = None,
) -> tuple[Any, _Journal, _Counting]:
    bindings, sessions = _Journal(), _Counting()
    await _person(bindings, sessions, "alice", {
        TOKEN_A1: "sess-a1", TOKEN_A2: "sess-a2", TOKEN_A3: "sess-a3"})
    await _person(bindings, sessions, "bob", {TOKEN_B: "sess-b1"})
    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions),
        operations=public_operations(
            bindings=bindings, sessions=sessions,
            statements=FakeStatementRecord(), fresh_proof_seconds=300),
        metrics=metrics if metrics is not None else Metrics(),
        bindings=bindings,
        sessions=sessions,
        portal_origin=PORTAL_ORIGIN,
    )
    return await aiohttp_client(app), bindings, sessions


def _end(op_id: str, session_id: str) -> dict[str, str]:
    return {"id": op_id, "kind": "end_session", "subject": session_id}


def _journal(bindings: FakeBindingStore) -> list[Any]:
    return [r for r in bindings.operations.values() if r.kind == "end_session"]


def _stable(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


async def test_ending_another_own_session_completes_reads_back_and_refuses_it_next(
    aiohttp_client: Any,
) -> None:
    client, _, _ = await _door(aiohttp_client)
    contract = await (await client.get("/v1/contract", headers=_bearer(TOKEN_A1))).json()
    assert contract["paths"][OPERATIONS]["post"]["x-nora-operation-kinds"] == [
        "end_session", "turn_off_recognition", "turn_on_recognition", "acknowledge_recognition",
        "turn_off_social_reading", "turn_on_social_reading", "profile", "link_code", "link",
        "approve_link", "refuse_link", "unlink", "await_account", "claim_account", "add_proof",
        "remove_proof", "grant", "retract", "add_unit", "add_room", "add_space", "change_resource",
        "move_resource", "remove_resource", "restore_resource", "register"]

    op_id = str(uuid4())
    resp = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    body = await resp.json()
    assert resp.status == 200 and body["outcome"] == "complete"
    record = {"id": op_id, "kind": "end_session", "subject": "sess-a2",
              "outcome": "complete", "reason": None, "link": None, "state": None,
              "code": None, "until": None, "proofs": None, "still": None, "revision": None,
              "effects": None, "reach": None, "makes_codes": None, "account": None,
              "recorded_at": body["payload"]["recorded_at"]}
    assert body["payload"] == record and record["recorded_at"] is not None

    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A2))).status == 401
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A1))).status == 200
    read = await client.get(f"{OPERATIONS}/{op_id}", headers=_bearer(TOKEN_A1))
    assert (await read.json())["payload"] == record
    other = await client.get(f"{OPERATIONS}/{op_id}", headers=_bearer(TOKEN_B))
    assert (await other.json())["outcome"] == "nothing_found"


async def test_ending_the_asking_session_answers_then_refuses_it(aiohttp_client: Any) -> None:
    client, _, _ = await _door(aiohttp_client)
    resp = await client.post(
        OPERATIONS, json=_end(str(uuid4()), "sess-a1"), headers=_bearer(TOKEN_A1))
    assert resp.status == 200 and (await resp.json())["outcome"] == "complete"
    assert SESSION_COOKIE_NAME not in resp.cookies  # it came without one
    gone = await client.get(SESSIONS, headers=_bearer(TOKEN_A1))
    live = await client.get(SESSIONS, headers=_bearer(TOKEN_A2))
    assert (gone.status, live.status) == (401, 200)
    assert {r.headers["Cache-Control"] for r in (resp, gone, live)} == {"no-store"}


async def test_only_signing_out_tells_the_browser_to_drop_its_cookie(aiohttp_client: Any) -> None:
    client, _, _ = await _door(aiohttp_client)
    headers = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN_A1}", "Origin": PORTAL_ORIGIN}

    other = await client.post(OPERATIONS, json=_end(str(uuid4()), "sess-a2"), headers=headers)
    own = await client.post(OPERATIONS, json=_end(str(uuid4()), "sess-a1"), headers=headers)

    assert (await other.json())["outcome"] == (await own.json())["outcome"] == "complete"
    assert "Set-Cookie" not in other.headers
    dropped = own.cookies[SESSION_COOKIE_NAME]
    # Without Secure and the root path a browser refuses to touch a `__Host-` cookie.
    assert dropped.value == "" and dropped["max-age"] == "0"
    assert dropped["path"] == "/" and dropped["secure"] and not dropped["domain"]


async def test_another_persons_session_and_an_invented_id_get_one_answer_and_end_nothing(
    aiohttp_client: Any,
) -> None:
    client, _, sessions = await _door(aiohttp_client)
    answers = []
    for target in ("sess-b1", "sess-invented"):
        resp = await client.post(
            OPERATIONS, json=_end(str(uuid4()), target), headers=_bearer(TOKEN_A1))
        assert resp.status == 200
        body = _stable(await resp.json())
        body["payload"] = {**body["payload"], "id": "-", "subject": "-"}
        answers.append(body)
    assert answers[0] == answers[1]
    assert answers[0]["outcome"] == "rejected"
    assert answers[0]["payload"]["reason"] == "no_such_session"
    assert sessions.ends == 0
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_B))).status == 200


async def test_one_operation_id_ends_once_and_naming_another_session_changes_nothing(
    aiohttp_client: Any,
) -> None:
    client, _, sessions = await _door(aiohttp_client)
    op_id = str(uuid4())
    first = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    again = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    assert _stable(await first.json()) == _stable(await again.json())
    assert sessions.ends == 1

    other = await client.post(OPERATIONS, json=_end(op_id, "sess-a3"), headers=_bearer(TOKEN_A1))
    refused = await other.json()
    assert refused["outcome"] == "rejected"
    assert refused["payload"]["reason"] == "operation_conflict"
    assert sessions.ends == 1
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A3))).status == 200
    read = await client.get(f"{OPERATIONS}/{op_id}", headers=_bearer(TOKEN_A1))
    payload = (await read.json())["payload"]
    assert (payload["subject"], payload["outcome"]) == ("sess-a2", "complete")


async def test_kratos_out_of_reach_before_the_end_is_unavailable_and_records_nothing(
    aiohttp_client: Any,
) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    sessions.list_down = True
    op_id = str(uuid4())
    resp = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    assert resp.status == 503 and (await resp.json())["outcome"] == "unavailable"
    assert sessions.ends == 0 and _journal(bindings) == []
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A2))).status != 401


async def test_kratos_lost_after_the_end_was_sent_is_uncertain_never_complete(
    aiohttp_client: Any,
) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    sessions.lost_after_end = True
    op_id = str(uuid4())
    for _ in range(2):  # sending it again never resends the end, and never turns complete
        resp = await client.post(
            OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
        assert resp.status == 503 and (await resp.json())["outcome"] == "uncertain"
    assert sessions.ends == 1
    assert [r.outcome for r in _journal(bindings)] == [""]
    read = await client.get(f"{OPERATIONS}/{op_id}", headers=_bearer(TOKEN_A1))
    assert (await read.json())["payload"]["outcome"] == "uncertain"


@pytest.mark.parametrize("origin", [None, "https://evil.example"])
async def test_the_cookie_without_the_portals_origin_is_refused_and_the_session_lives(
    aiohttp_client: Any, origin: str | None,
) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    headers = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN_A1}"}
    if origin is not None:
        headers["Origin"] = origin
    resp = await client.post(OPERATIONS, json=_end(str(uuid4()), "sess-a2"), headers=headers)
    assert resp.status == 403
    assert sessions.ends == 0 and _journal(bindings) == []
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A2))).status == 200

    headers["Origin"] = PORTAL_ORIGIN
    resp = await client.post(OPERATIONS, json=_end(str(uuid4()), "sess-a2"), headers=headers)
    assert resp.status == 200 and (await resp.json())["outcome"] == "complete"


async def test_a_planted_session_id_and_token_appear_in_no_log_or_metric(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    metrics = Metrics()
    client, bindings, sessions = await _door(aiohttp_client, metrics)
    token, planted = "planted-token-canary-8d2f", "planted-session-id-canary-5c1e"
    await _person(bindings, sessions, "carol", {token: "carol-asking", "other": planted})
    outcomes, answers = [], []
    with caplog.at_level(logging.DEBUG):
        for list_down, lost_after_end in ((True, False), (False, True), (False, False)):
            sessions.list_down, sessions.lost_after_end = list_down, lost_after_end
            resp = await client.post(
                OPERATIONS, json=_end(str(uuid4()), planted), headers=_bearer(token))
            answers.append(await resp.text())
            outcomes.append((await resp.json())["outcome"])
    assert outcomes == ["unavailable", "uncertain", "rejected"]
    for canary in (planted, token):
        assert canary not in caplog.text
        assert canary not in metrics.render()
    assert all(token not in answer for answer in answers)


async def test_a_journal_that_refuses_the_write_ends_nothing(aiohttp_client: Any) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    bindings.refuse_writes = True
    for target in ("sess-a2", "sess-invented"):
        resp = await client.post(
            OPERATIONS, json=_end(str(uuid4()), target), headers=_bearer(TOKEN_A1))
        assert resp.status == 503 and (await resp.json())["outcome"] == "unavailable"
    assert sessions.ends == 0
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A2))).status == 200


async def test_an_end_that_fails_while_the_list_answers_is_uncertain_and_the_session_lives(
    aiohttp_client: Any,
) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    sessions.end_fails = True
    resp = await client.post(
        OPERATIONS, json=_end(str(uuid4()), "sess-a2"), headers=_bearer(TOKEN_A1))
    assert resp.status == 503 and (await resp.json())["outcome"] == "uncertain"
    assert [r.outcome for r in _journal(bindings)] == [""]
    assert (await client.get(SESSIONS, headers=_bearer(TOKEN_A2))).status == 200


async def test_kratos_saying_ended_while_the_session_reads_back_live_is_uncertain(
    aiohttp_client: Any,
) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    sessions.end_claims_only = True
    resp = await client.post(OPERATIONS, json=_end(str(uuid4()), "sess-a1"), headers={
        "Cookie": f"{SESSION_COOKIE_NAME}={TOKEN_A1}", "Origin": PORTAL_ORIGIN})
    assert resp.status == 503 and (await resp.json())["outcome"] == "uncertain"
    assert "Set-Cookie" not in resp.headers  # it may still be the way back in
    assert [r.outcome for r in _journal(bindings)] == [""]


async def test_two_people_minting_one_operation_id_are_independent(aiohttp_client: Any) -> None:
    client, _, sessions = await _door(aiohttp_client)
    op_id = str(uuid4())
    alice = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    bob = await client.post(OPERATIONS, json=_end(op_id, "sess-b1"), headers=_bearer(TOKEN_B))
    assert (await alice.json())["outcome"] == "complete"
    assert (await bob.json())["outcome"] == "complete"
    assert sessions.ends == 2
    read = await client.get(f"{OPERATIONS}/{op_id}", headers=_bearer(TOKEN_A1))
    assert (await read.json())["payload"]["subject"] == "sess-a2"


async def test_an_exception_message_reaches_no_log_line(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, sessions = await _door(aiohttp_client)
    canary = "exception-message-canary-3a7b"
    outcomes = []
    with caplog.at_level(logging.DEBUG):
        for attribute in ("list_raises", "end_raises"):
            sessions.list_raises = sessions.end_raises = None
            setattr(sessions, attribute, canary)
            resp = await client.post(
                OPERATIONS, json=_end(str(uuid4()), "sess-a2"), headers=_bearer(TOKEN_A1))
            outcomes.append((await resp.json())["outcome"])
    assert outcomes == ["unavailable", "uncertain"]
    assert canary not in caplog.text
    assert "RuntimeError" in caplog.text


async def test_a_duplicate_that_read_before_the_record_answers_from_the_stored_one(
    aiohttp_client: Any,
) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    op_id = str(uuid4())
    first = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    bindings.miss_once = True  # the duplicate finds no record, then finds sess-a2 gone
    late = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    assert _stable(await late.json()) == _stable(await first.json())
    assert (await late.json())["outcome"] == "complete"
    assert sessions.ends == 1


async def test_a_final_write_that_fails_is_uncertain_and_its_message_is_not_logged(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    client, bindings, _ = await _door(aiohttp_client)
    canary = "final-write-canary-6e0d"
    bindings.update_raises = canary
    with caplog.at_level(logging.DEBUG):
        resp = await client.post(
            OPERATIONS, json=_end(str(uuid4()), "sess-a2"), headers=_bearer(TOKEN_A1))
    assert resp.status == 503 and (await resp.json())["outcome"] == "uncertain"
    assert canary not in caplog.text
    assert "RuntimeError" in caplog.text


async def test_an_uncertain_record_read_late_is_never_ended_again(aiohttp_client: Any) -> None:
    client, bindings, sessions = await _door(aiohttp_client)
    op_id = str(uuid4())
    sessions.lost_after_end = True
    first = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    assert (await first.json())["outcome"] == "uncertain"
    sessions.list_down = sessions.lost_after_end = False
    bindings.miss_once = True  # the late duplicate finds no record, then finds sess-a2 gone
    late = await client.post(OPERATIONS, json=_end(op_id, "sess-a2"), headers=_bearer(TOKEN_A1))
    assert (await late.json())["outcome"] == "uncertain"
    assert sessions.ends == 1


async def test_a_failed_record_read_is_unavailable_and_its_message_is_not_logged(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    client, bindings, _ = await _door(aiohttp_client)
    canary = "record-read-canary-2b9c"
    bindings.read_raises = canary
    with caplog.at_level(logging.DEBUG):
        resp = await client.get(f"{OPERATIONS}/{uuid4()}", headers=_bearer(TOKEN_A1))
    assert resp.status == 503 and (await resp.json())["outcome"] == "unavailable"
    assert canary not in caplog.text
    assert "RuntimeError" in caplog.text
