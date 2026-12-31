"""Integration tests: the public door as one function builds it, over real Postgres at head and
the pinned Ory stack, serving a person with a real Kratos session."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.app.public_door import SharedParts, open_door_parts, public_door
from nora.app.service_credentials import service_directory
from nora.config.api import ServiceConfig
from nora.documents.app.media import encode_blob_key
from nora.domain.access_contract import Action
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import CONFIG_REVISION, FACE_REFERENCE
from nora.instructions.reload import DirectoryWatcher
from nora.obs.health import serve
from nora.people import identify_operator, operator_token
from nora.policy import load_policy
from nora.web.v1.services import issue_service_credential
from tests.builders import override_config
from tests.integration.public_door_world import (
    PORTAL_ORIGIN,
    UNIT,
    door_config,
    door_world,
    ory,
    started,
)

pytestmark = pytest.mark.integration

__all__ = ["ory"]

CONTRACT = Path(__file__).resolve().parents[2] / "portal" / "contract" / "v1.json"
SERVICE_RECOGNISER_ENV = "NORA_SERVICE_GENERATED_DOOR"


async def test_the_composed_door_serves_a_person_their_reads_and_an_operation(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    # The skills lie beside the doctrine, and the copied example names a folder without them.
    cfg = override_config(door_config(example_config, tmp_path, ory),
                          {"doctrine.dir": CONTRACT.parents[2] / "nora" / "doctrine"})
    async with door_world(cfg, clean_pg_url) as world:
        status, sessions = await world.get("/v1/management/sessions", headers=world.headers)
        assert (status, sessions["outcome"], len(sessions["payload"]["items"])) == (200, "ok", 1)

        status, documents = await world.get("/v1/files/documents", headers=world.headers)
        assert (status, [d["title"] for d in documents["payload"]["items"]]) == (200, ["Plans"])

        status, threads = await world.get(f"/v1/graph/threads?unit={UNIT}",
                                          headers=world.headers)
        assert (status, [t["text"] for t in threads["payload"]["items"]]) == (
            200, ["Book the hall"])

        status, messages = await world.get("/v1/graph/messages?room=accounts",
                                           headers=world.headers)
        assert (status, [m["text"] for m in messages["payload"]["items"]]) == (
            200, ["hello back", "hello nora"])

        status, portal = await world.get("/v1/graph/messages?room=portal", headers=world.headers)
        assert (status, [(m["text"], m["answer"]) for m in portal["payload"]["items"]]) == (
            200, [("in the portal", {"state": "waiting", "step": None, "waits_for": None})])

        status, managed = await world.get("/v1/management/resources", headers=world.headers)
        assert (status, [r["name"] for r in managed["payload"]["items"]]) == (200, ["Family"])
        room = managed["payload"]["items"][0]["id"]
        status, standing = await world.get(f"/v1/management/statements?resource={room}",
                                           headers=world.headers)
        assert (status, [s["action"] for s in standing["payload"]["items"]]) == (200, ["view"])

        for collection in ("tools", "skills"):
            status, herself = await world.get(f"/v1/system/{collection}", headers=world.headers)
            assert (status, herself["outcome"]) == (200, "ok")
            assert herself["payload"]["items"], collection

        # The test stack runs no presence collector, so whose position may be shown is unknown.
        status, positions = await world.get("/v1/presence/positions", headers=world.headers)
        assert (status, positions["outcome"]) == (503, "unavailable")

        operation = {"id": str(uuid.uuid4()), "kind": "archive",
                     "subject": str(world.document), "observed_revision": 1}
        async with world.http.post(f"{world.base}/v1/files/operations", json=operation,
                                   headers=world.headers) as resp:
            assert (resp.status, (await resp.json())["outcome"]) == (200, "complete")


async def test_the_door_looks_at_the_doctrines_folder_once_and_guards_what_it_read(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looks: list[Path] = []
    look = DirectoryWatcher.fingerprint

    def _look(watcher: DirectoryWatcher[Any]) -> Any:
        looks.append(watcher._dir)
        return look(watcher)

    monkeypatch.setattr(DirectoryWatcher, "fingerprint", _look)
    folder = CONTRACT.parents[2] / "nora" / "doctrine"
    cfg = override_config(door_config(example_config, tmp_path, ory), {"doctrine.dir": folder})
    async with door_world(cfg, clean_pg_url) as world:
        parts = world.process.parts
        assert looks.count(folder) == 1  # the start's own, so the count above can see one
        status, threads = await world.get(f"/v1/graph/threads?unit={UNIT}",
                                          headers=world.headers)
        assert (status, len(threads["payload"]["items"])) == (200, 1)
        assert parts.screen(f"as told: {cfg.doctrine.canary}") == "canary"
        assert parts.screen("Book the hall") is None
        assert looks.count(folder) == 1


async def test_a_submission_on_a_shared_path_holds_its_identity_for_every_process(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    taken: list[str] = []

    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if statement.startswith("INSERT INTO work_hold"):
            taken.append(statement)

    async with door_world(door_config(example_config, tmp_path, ory), clean_pg_url) as world:
        sa.event.listen(sa.Engine, "before_cursor_execute", _record)
        try:
            dispute = {"id": str(uuid.uuid4()), "kind": "dispute", "unit": UNIT, "subject": "none"}
            async with world.http.post(f"{world.base}/v1/intake/operations", json=dispute,
                                       headers=world.headers) as resp:
                assert resp.status < 500, await resp.text()
        finally:
            sa.event.remove(sa.Engine, "before_cursor_execute", _record)
    assert len(taken) == 1


async def test_a_person_turns_their_recognition_off_and_what_was_learned_is_gone(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async def own(world: Any) -> tuple[str, str]:
        status, read = await world.get("/v1/management/identities", headers=world.headers)
        assert status == 200
        [person] = read["payload"]["items"]
        return read["outcome"], person["recognition"]["state"]

    engine = create_sql_engine(clean_pg_url)
    try:
        async with door_world(door_config(example_config, tmp_path, ory), clean_pg_url) as world:
            async with engine.begin() as conn:
                await conn.execute(sa.insert(FACE_REFERENCE).values(
                    id=uuid.uuid4(), unit=UNIT, person_id=world.person, vector=[0.0] * 128,
                    matcher="generated", picture_sha256="a" * 64, source="generated",
                    source_at=sa.func.now(), quality={}, confirmed=False))
            assert await own(world) == ("ok", "not_started")

            operation = {"id": str(uuid.uuid4()), "kind": "turn_off_recognition"}
            told = {"contract": "files", "collection": "references", "kind": "content_changed"}
            async with world.http.get(f"{world.base}/v1/changes", headers=world.headers) as page:
                assert page.status == 200
                async with world.http.post(f"{world.base}/v1/management/operations",
                                           json=operation, headers=world.headers) as resp:
                    assert (resp.status, (await resp.json())["outcome"]) == (200, "complete")
                async with asyncio.timeout(9):  # An open page hears that its list is empty now.
                    async for raw in page.content:
                        if raw.startswith(b"data:") and json.loads(raw[5:]) == told:
                            break
                    else:
                        pytest.fail("the page closed and never heard it")

            assert await own(world) == ("ok", "off")
        async with engine.connect() as conn:
            assert await conn.scalar(
                sa.select(sa.func.count()).select_from(FACE_REFERENCE)) == 0
    finally:
        await engine.dispose()


async def test_the_composed_door_tells_an_open_page_of_a_new_look_and_asks_access_once(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with door_world(door_config(example_config, tmp_path, ory), clean_pg_url) as world:
        grants = world.process.parts.shared.managed.grants
        asked, ask = [], grants.ask

        async def counted(questions: Any, registry: Any) -> Any:
            asked.append(len(questions))
            return await ask(questions, registry)

        grants.ask = counted
        async with world.http.get(f"{world.base}/v1/changes", headers=world.headers) as stream:
            assert stream.status == 200
            # One question for every part of the first check, beside the one about the own lines.
            assert len(asked) == 2 and min(asked) == 1, asked
            operation = {"id": str(uuid.uuid4()), "kind": "profile", "look": {
                "hue": 101.5, "shape": "hexagon", "eyes": "wink", "mouth": None}}
            async with world.http.post(f"{world.base}/v1/management/operations", json=operation,
                                       headers=world.headers) as resp:
                assert (resp.status, (await resp.json())["outcome"]) == (200, "complete")
            async with asyncio.timeout(9):  # before the next check could tell of anything
                async for raw in stream.content:
                    if raw.startswith(b"data:"):
                        break
            assert json.loads(raw[5:]) == {"contract": "management", "collection": "identities",
                                           "kind": "content_changed"}


async def test_the_composed_door_holds_the_callers_proofs_and_their_social_choice(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with door_world(door_config(example_config, tmp_path, ory), clean_pg_url) as world:
        async def do(**body: str) -> str:
            async with world.http.post(
                f"{world.base}/v1/management/operations", headers=world.headers,
                json={"id": str(uuid.uuid4()), **body},
            ) as resp:
                said = await resp.json()
                return str(said.get("outcome") or said.get("reason"))

        # Somebody who holds a management action and no strong proof is sent to the host first.
        assert await do(kind="remove_proof", subject="passkey:000000000000") == "set_up_at_host"
        statements = world.process.parts.shared.managed.statements
        manages = tuple(held for held in await statements.all_statements()
                        if held.action is Action.MANAGE_GRANTS)
        await statements.change(release=manages, operation_id=uuid.uuid4().hex)
        status, held = await world.get("/v1/management/proofs", headers=world.headers)
        assert (status, held["outcome"], held["payload"]["items"]) == (200, "ok", [])
        assert await do(kind="remove_proof", subject="passkey:000000000000") == "rejected"
        assert await do(kind="turn_off_social_reading") == "complete"
        _, read = await world.get("/v1/management/identities", headers=world.headers)
        assert read["payload"]["items"][0]["social_reading"] == {"state": "off", "since": None}
        # The test Kratos names another portal, so its passkeys could never work here.
        async with world.http.post(f"{world.base}/v1/sign-in/ways", json={},
                                   headers={"Origin": PORTAL_ORIGIN}) as resp:
            assert (resp.status, await resp.json()) == (
                200, {"code_platforms": [], "codes_unavailable": False, "passkey": False,
                      "providers": []})


async def test_removing_the_last_reference_at_the_door_takes_one_connection_of_its_pool(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = override_config(
        door_config(example_config, tmp_path, ory, pool_size=1, statement_timeout_seconds=20),
        {"media.recognition.enabled": True})
    engine, reference = create_sql_engine(clean_pg_url), uuid.uuid4()
    try:
        async with asyncio.timeout(60), door_world(cfg, clean_pg_url) as world:
            async with engine.begin() as conn:  # The second is in a unit the policy does not name.
                await conn.execute(sa.insert(FACE_REFERENCE), [{
                    "id": id_, "unit": unit, "person_id": world.person, "vector": [0.0] * 128,
                    "matcher": "generated", "picture_sha256": picture * 64, "source": "generated",
                    "source_at": datetime.now(UTC), "quality": {}, "confirmed": False}
                    for id_, unit, picture in (
                        (reference, UNIT, "a"), (uuid.uuid4(), "unit-that-is-off", "b"))])
            for subject, came_to in ((uuid.uuid4(), ("rejected", False)),
                                     (reference, ("complete", True))):
                async with asyncio.timeout(10), world.http.post(
                    f"{world.base}/v1/intake/operations", headers=world.headers, json={
                        "id": str(uuid.uuid4()), "kind": "remove_reference",
                        "subject": str(subject)}) as resp:
                    body = await resp.json()
                assert (body["outcome"], (body["payload"] or {}).get("turned_off")) == came_to
        async with engine.connect() as conn:
            assert await conn.scalar(
                sa.select(sa.func.count()).select_from(FACE_REFERENCE)) == 0
    finally:
        await engine.dispose()


async def test_only_a_person_is_a_caller_and_the_sign_in_steps_say_unavailable(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    operator = "generated-operator-token-81"
    service, recogniser = issue_service_credential()
    monkeypatch.setenv("NORA_OPERATOR_TOKEN", operator)
    monkeypatch.setenv(SERVICE_RECOGNISER_ENV, recogniser)
    cfg = override_config(door_config(example_config, tmp_path, ory), {"api.services": {
        "generated-door-service": ServiceConfig(contracts=("files",),
                                                recogniser_env=SERVICE_RECOGNISER_ENV),
    }})
    # Both are real: the private door takes the operator's, and the service's, registered under
    # [api.services].
    private = identify_operator(f"Bearer {operator}",
                                token=operator_token(tmp_path / "secret.toml"))
    assert private is not None and private.kind.value == "operator"
    registered = service_directory(cfg).identify(f"Bearer {service}")
    assert registered is not None and registered.kind.value == "service"
    async with door_world(cfg, clean_pg_url) as world:
        for token in (operator, service):
            status, _ = await world.get("/v1/files/documents",
                                        headers={"Authorization": f"Bearer {token}"})
            assert status == 401, token
        assert (await world.get("/v1/files/documents"))[0] == 401
        assert (await world.get("/v1/contract"))[0] == 401

        # [otp] is off in this configuration.
        async with world.http.post(
            f"{world.base}/v1/sign-in/code", json={"platform": "signal", "account": "+85200000000"},
            headers={"Origin": PORTAL_ORIGIN},
        ) as resp:
            assert resp.status == 503
        async with world.http.post(
            f"{world.base}/v1/sign-in/session", json={"challenge_id": "x", "code": "123456"},
            headers={"Origin": PORTAL_ORIGIN},
        ) as resp:
            assert resp.status == 503


@pytest.mark.parametrize("refused", [False, True], ids=["recorded", "its record refused"])
async def test_circles_are_recorded_before_the_door_serves_them(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, aiohttp_server: Any,
    monkeypatch: pytest.MonkeyPatch, refused: bool,
) -> None:
    circle = "generated-circle-1"

    async def _memberships(_request: web.Request) -> web.Response:
        return web.json_response({"circles": [{"circle_id": circle,
                                               "member_ids": ["generated-member-1"],
                                               "observed_ms": int(time.time() * 1000)}]})

    collector = web.Application()
    collector.router.add_get("/memberships", _memberships)
    server = await aiohttp_server(collector)
    monkeypatch.setenv("NORA_PRESENCE_DIRECTORY_KEY", "generated-directory-key")
    cfg = override_config(door_config(example_config, tmp_path, ory), {
        "presence.enabled": True, "presence.managed_circle_ids": (circle,),
        "presence.refresh_url": str(server.make_url("")).rstrip("/")})
    engine = create_sql_engine(clean_pg_url)
    try:
        if refused:
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "CREATE FUNCTION generated_refuse_circles() RETURNS trigger LANGUAGE plpgsql"
                    " AS $$ BEGIN RAISE EXCEPTION 'generated refusal'; END $$"))
                await conn.execute(sa.text(
                    "CREATE TRIGGER generated_refuse_circles BEFORE INSERT ON config_revision "
                    "FOR EACH ROW WHEN (NEW.file = 'circles') "
                    "EXECUTE FUNCTION generated_refuse_circles()"))
        async with door_world(cfg, clean_pg_url) as world:
            status, body = await world.get("/v1/presence/positions", headers=world.headers)
        async with engine.begin() as conn:
            recorded = (await conn.execute(sa.select(sa.func.count()).select_from(
                CONFIG_REVISION).where(CONFIG_REVISION.c.file == "circles"))).scalar_one()
            if refused:
                await conn.execute(sa.text(
                    "DROP TRIGGER generated_refuse_circles ON config_revision"))
                await conn.execute(sa.text("DROP FUNCTION generated_refuse_circles()"))
    finally:
        await engine.dispose()

    # Served only once its circles are recorded; a record that cannot be made serves nothing.
    if refused:
        assert (status, body["outcome"], recorded) == (503, "unavailable", 0)
    else:
        assert (status, body["outcome"], recorded) == (200, "ok", 1)


async def test_the_contract_the_door_serves_is_the_portals_copy(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        status, served = await world.get("/v1/contract", headers=world.headers)

    assert status == 200
    assert served == json.loads(CONTRACT.read_text())


async def test_parts_handed_in_outlive_the_door_and_parts_it_built_are_closed(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with started(cfg) as own:
        built = own.parts.shared
    assert built.session.closed
    assert built.managed.access.acquaintance_links is not None, "else it is closed to everybody"

    policy = load_policy(cfg.policy_file)
    engine = create_sql_engine(clean_pg_url)
    disposed: list[object] = []
    sa.event.listen(engine.sync_engine, "engine_disposed", disposed.append)
    try:
        async with aiohttp.ClientSession() as session:
            from nora.people import managed_services

            managed = managed_services(managed=cfg.identity.managed, session=session,
                                       policy=policy, engine=engine, credentials={})
            shared = SharedParts(managed=managed, doctrine=built.doctrine, blobs=None,
                                 metrics=built.metrics, session=session, ory=session)
            parts = await open_door_parts(cfg, engine, policy=policy,
                                          database_url=clean_pg_url, shared=shared)
            runner = await serve(public_door(parts), 0, host="127.0.0.1")
            await runner.cleanup()
            await parts.aclose()

            assert not session.closed
            assert disposed == []
            async with engine.connect() as conn:
                assert (await conn.execute(sa.text("SELECT 1"))).scalar() == 1
            assert await managed.registry.reachable()
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("rustfs", "key"), [
    ({}, False),
    ({"enabled": True, "endpoint": "http://127.0.0.1:9"}, True),
    ({}, True),
], ids=["no media key", "rustfs without its keys", "a media folder"])
async def test_files_bytes_without_their_store_are_unavailable_and_no_folder_is_touched(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch, rustfs: dict[str, Any], key: bool,
) -> None:
    if key:
        monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", "A" * 43 + "=")
    else:
        monkeypatch.delenv("MEDIA_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("RUSTFS_ROOT_USER", raising=False)
    monkeypatch.delenv("RUSTFS_ROOT_PASSWORD", raising=False)
    media = tmp_path / "data" / "media"
    aside = media / "ab" / f".ab{'c' * 62}.deleting"
    if key and not rustfs:
        # A file Nora set aside while deleting it: a folder store's first read would put it back.
        aside.parent.mkdir(parents=True)
        aside.write_bytes(b"sealed")
    cfg = door_config(example_config, tmp_path, ory)
    cfg = override_config(cfg, {"media.enabled": True,
                                "media.rustfs": cfg.media.rustfs.model_copy(update=rustfs)})
    async with door_world(cfg, clean_pg_url) as world:
        blob = encode_blob_key(world.document, "a" * 64)
        status, body = await world.get(f"/v1/files/blobs/{blob}", headers=world.headers)

    assert (status, body["outcome"]) == (503, "unavailable")
    if key and not rustfs:
        assert {p.name for p in media.rglob("*")} == {"ab", aside.name}
    else:
        assert not media.exists()
