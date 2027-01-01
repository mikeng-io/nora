"""What an MCP client reaches on the public door (docs/design/api/clients.md «MCP»): the one table
of what is opened to it, that everything else is not found, and how what is opened leaves."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from typing import Any, Literal
from urllib.parse import unquote
from uuid import UUID, uuid4

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from pydantic import BaseModel

from nora.agent.egress import mask_coordinates
from nora.app.api import public_operations, public_routes
from nora.app.blobs_api import public_blobs
from nora.clients.contract import Contract
from nora.clients.mcp_tools import tools_of
from nora.domain.api import (
    PEOPLE,
    PEOPLE_AND_MCP,
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.blobs import PIECE_BYTES, HeldBlob
from nora.domain.computer_exports import file_names
from nora.web.v1 import (
    BlobPayload,
    BlobRoute,
    ChangesRoute,
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    SubCollectionRoute,
    build_door,
    open_to_mcp,
)
from nora.web.v1.outside import leaves_nothing_behind, no_mask
from scripts.api_contract import read_part
from tests.web.outside_door import LAT, LNG, OF_A_POINT, WHERE
from tests.web.test_portal_contract import _every_route

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
AUTH = {"Authorization": "Bearer generated"}
NOT_FOUND = (404, {"error": "not_found"})

#: Each route opened to an MCP client and, of an operation route, the kinds that are.
OPENED: dict[str, Any] = {
    **dict.fromkeys((
        "GET /v1/graph/claims", "GET /v1/graph/drafts", "GET /v1/graph/drafts/{id}",
        "GET /v1/graph/holdings", "GET /v1/graph/holdings/{id}", "GET /v1/graph/offers",
        "GET /v1/graph/offers/{id}", "GET /v1/graph/rooms", "GET /v1/graph/rooms/{id}",
        "GET /v1/graph/situations", "GET /v1/graph/situations/{id}", "POST /v1/graph/queries",
        "GET /v1/graph/threads", "GET /v1/graph/threads/{id}",
        "GET /v1/files/attachments", "GET /v1/files/attachments/{id}",
        "GET /v1/files/blobs/{key}", "GET /v1/files/documents", "GET /v1/files/documents/{id}",
        "GET /v1/files/documents/{id}/revisions", "GET /v1/files/documents/{id}/revisions/{n}",
        "GET /v1/files/exports", "GET /v1/files/exports/{id}", "GET /v1/files/media",
        "GET /v1/files/media/{id}", "POST /v1/files/queries", "GET /v1/files/operations/{id}",
        "GET /v1/intake/operations/{id}",
        "GET /v1/music/lists", "GET /v1/music/songs", "GET /v1/music/songs/{id}",
        "POST /v1/music/queries", "GET /v1/music/operations/{id}",
        "GET /v1/system/health", "GET /v1/system/health/{id}", "GET /v1/system/installations",
        "GET /v1/system/skills", "GET /v1/system/tools"), True),
    "POST /v1/files/operations": {"archive", "delete", "publish", "restore", "revise"},
    "POST /v1/intake/operations": {
        "dispute", "remove_place", "rename_place", "save_place", "stop"},
    "POST /v1/music/operations": {"add", "go_past", "pause", "put_next", "remove", "resume"},
}

#: Fields of an opened answer that are withheld, by the shape they are in.
WITHHELD: dict[str, set[str]] = {
    "AttachmentBlob": {"hash", "key"},
    "ClaimItem": {"from_direct_room"},
    "DraftItem": {"message"},
    "FoundHolding": {"before", "ending", "written_at"},
    "Holding": {"before", "ending", "written_at"},
    "InstallationItem": {"map_seconds", "notification_key"},
    "MediaItem": {"people"},
    "MediaDetail": {"caption", "faces_sought", "full", "people", "withheld"},
    "MusicEntry": {"picture"},
    "MusicListItem": {"player"},
    "MusicSongDetail": {"loudness", "picture"},
    "MusicSongItem": {"picture"},
    "OfferItem": {"can_pick"},
    "RecordedHealthPart": {"first_recorded_at", "last_event_at"},
    "SentWith": {"picture"},
    "ThreadItem": {"changed_by", "ended_at", "ending", "picture", "stopped"},
    "ThreadDetail": {"changed_by", "ended_at", "ending", "happened", "picture", "stopped"},
    "ThreadPlace": {"id", "point"},
}
#: Shapes nothing of which is told.
WHOLLY_WITHHELD = {
    "DirectSource", "HoldingBefore", "MusicPlayer", "PlacePoint", "ThreadClosed", "ThreadDeed"}
ALL_KINDS = frozenset(
    f"{path.split('/')[2]}.{kind}" for path, kinds in OPENED.items() if kinds is not True
    for kind in kinds)


def _entries(document: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for path, methods in document["paths"].items():
        for method, entry in methods.items():
            yield f"{method.upper()} {path}", entry


def test_what_is_opened_to_an_mcp_client_is_this_and_nothing_else() -> None:
    """A route, a kind or a field that opens or closes changes this table with it."""
    document = read_part("public-door")
    opened = {}
    for where, entry in _entries(document):
        said = entry.get("x-nora-mcp")
        assert (said is not None) == ("mcp" in entry.get("x-nora-callers", ())), where
        if said is not None:
            opened[where] = set(said) if isinstance(said, list) else said
        proof = entry.get("x-nora-fresh-proof", ())
        assert not set(proof) & (set(said) if isinstance(said, list) else set()), where
    assert opened == OPENED
    schemas = document["components"]["schemas"]
    for name, closed in WITHHELD.items():
        assert closed == {field for field, shape in schemas[name]["properties"].items()
                          if not shape.get("x-nora-mcp")}, name
    for name in WHOLLY_WITHHELD:
        assert not any(shape.get("x-nora-mcp") for shape in schemas[name]["properties"].values())


def _client(*kinds: str, person: str = "alice") -> Caller:
    return Caller(CallerKind.MCP, person_id=person, client_sign_in_id="sign-in-1",
                  kinds=frozenset(kinds))


def _as(caller: Caller) -> Any:
    async def identify(_token: str) -> Caller:
        return caller

    return identify


async def _nothing() -> None:
    return None


def _whole_door(caller: Caller) -> Any:
    """Every route the public door can have, over stores that say nothing."""
    return build_door(
        routes=_every_route(public_routes), operations=_every_route(public_operations),
        blobs=_every_route(public_blobs), identify=_as(caller),
        changes=ChangesRoute(
            hub=SimpleNamespace(shutdown=_nothing), start=_nothing, stop=_nothing),  # type: ignore[arg-type]
        record=lambda *_: None, trace_id=lambda: None, mask=mask_coordinates)


async def _said(response: Any) -> tuple[int, Any]:
    return response.status, await response.json()


async def test_every_other_path_method_and_kind_is_not_found(aiohttp_client: Any) -> None:
    client = await aiohttp_client(_whole_door(_client(*ALL_KINDS)))
    closed = 0
    for where, entry in _entries(read_part("public-door")):
        if where in OPENED or where == "GET /v1/contract" or entry["x-nora-kind"] in (
                "sign_in", "report", "line"):
            continue
        method, path = where.split(" ")
        path = path.replace("{id}", str(uuid4())).replace("{n}", "1").replace("{key}", "0" * 64)
        body = {"json": {}} if method == "POST" else {}
        # A page asked for by its body is refused for its body where some of the contract is open.
        assert await _said(await client.request(method, path, headers=AUTH, **body)) == (
            NOT_FOUND), where
        closed += 1
    assert closed > 60
    for method, path in (
            ("GET", "/v1/changes"), ("GET", "/v1/management/client-sign-ins"),
            ("GET", "/v1/presence/positions"), ("GET", "/v1/nothing"), ("GET", "/"),
            # Another method of a path that is open says no more than one of a path that is not.
            ("DELETE", "/v1/graph/claims"), ("POST", "/v1/graph/claims"),
            ("PUT", "/v1/files/operations"), ("POST", "/v1/contract"),
            ("GET", "/v1/files/operations"), ("GET", "/v1/system/health/model/interruptions")):
        assert await _said(await client.request(method, path, headers=AUTH)) == NOT_FOUND, path


async def test_the_contract_a_client_is_given_is_its_own(aiohttp_client: Any) -> None:
    granted = ("intake.stop", "files.publish", "management.end_session", "intake.message",
               "intake.forget", "music.play_on")
    client = await aiohttp_client(_whole_door(_client(*granted)))
    status, document = await _said(await client.get("/v1/contract", headers=AUTH))
    assert status == 200
    served = dict(_entries(document))
    kinds = {where: set(entry["x-nora-operation-kinds"]) for where, entry in served.items()
             if where.startswith("POST") and "x-nora-operation-kinds" in entry}
    assert kinds == {"POST /v1/intake/operations": {"stop"},
                     "POST /v1/files/operations": {"publish"}}
    # No music operation is granted, so neither is there where one would be read back.
    assert set(served) == set(OPENED) - {
        "POST /v1/music/operations", "GET /v1/music/operations/{id}"} | {"GET /v1/contract"}
    schemas = document["components"]["schemas"]
    for name, closed in WITHHELD.items():
        assert not closed & set(schemas[name]["properties"]), name
        assert not closed & set(schemas[name].get("required", ())), name
    whole = json.dumps(document)
    for word in ("management", "presence", "end_session", "play_on", "fresh_proof", "forget",
                 "intake.message", "refuse_name", "interruptions", "PlacePoint", "lat"):
        assert f'"{word}"' not in whole, word
    assert "person" not in {a["name"] for a in served["GET /v1/files/media"]["parameters"]}

    reads_alone = await aiohttp_client(_whole_door(_client()))
    _, document = await _said(await reads_alone.get("/v1/contract", headers=AUTH))
    assert not [where for where, _ in _entries(document) if "operations" in where]


async def test_the_tools_an_outside_model_gets_from_its_contract_are_those_opened_to_it(
    aiohttp_client: Any,
) -> None:
    """As `nora mcp` makes them: each opened way to read a collection, and each granted kind."""
    client = await aiohttp_client(_whole_door(_client("intake.stop", "files.publish")))
    _, document = await _said(await client.get("/v1/contract", headers=AUTH))
    tools = tools_of(Contract(document, caller="mcp"))
    assert {name for name, tool in tools.items() if tool.changes} == {
        "do_intake_stop", "do_files_publish"}
    read = {"attachments", "claims", "documents", "drafts", "health", "holdings", "media", "offers",
            "situations", "threads"}
    assert read <= {name.partition("_")[2].replace("graph_", "").replace("files_", "")
                    for name, tool in tools.items() if not tool.changes}, sorted(tools)
    assert "person" not in tools["list_media"].input_schema["properties"]


async def test_a_person_is_given_the_whole_contract(aiohttp_client: Any) -> None:
    client = await aiohttp_client(_whole_door(Caller(CallerKind.PERSON, person_id="alice")))
    _, document = await _said(await client.get("/v1/contract", headers=AUTH))
    assert "GET /v1/changes" in dict(_entries(document))
    assert "player" in document["components"]["schemas"]["MusicListItem"]["properties"]


@open_to_mcp("name")
class Inner(BaseModel):
    name: str
    closed: str = "inner-secret"


@open_to_mcp("id", "words", "inner", "more")
class Item(BaseModel):
    id: str
    words: str
    inner: Inner
    more: dict[str, list[Inner]]
    added_later: str = "added-later-secret"


@open_to_mcp("unit")
class Asked(BaseModel):
    unit: str | None = None
    person: str | None = None


class Do(BaseModel):
    id: UUID
    kind: Literal["do"]


class Prove(BaseModel):
    id: UUID
    kind: Literal["prove"]


class Close(BaseModel):
    id: UUID
    kind: Literal["close"]


@open_to_mcp("id", "kind", "note")
class Done(BaseModel):
    id: str
    kind: str
    note: str
    inside: str = "inside-secret"


WORDS = f"at {WHERE} now"
SECRETS = (*OF_A_POINT, "secret")


class Small:
    """One small door over plain answers."""

    def __init__(self) -> None:
        self.asked: list[Any] = []
        self.outcome = OperationOutcome.COMPLETE
        self.kind = "do"
        self.file = ("text/plain", b"plain words")
        self.named: dict[str, Any] = {}
        self.used: list[tuple[str | None, str, OperationOutcome]] = []

    def _read(self, payload: Any) -> Read[Any]:
        return Read(outcome=ReadOutcome.OK, payload=payload, observed_at=NOW, source="graph.rooms",
                    scope=Scope(kind=ScopeKind.SELF), complete=True)

    async def list(self, request: ReadRequest) -> Read[Page[Item]]:
        self.asked.append(request)
        inner = Inner(name=WORDS)
        return self._read(Page(items=(Item(
            id="1", words=WORDS, inner=inner, more={"all": [inner]}),), order="id"))

    async def lower(self, request: ReadRequest) -> Read[Page[Item]]:
        raise AssertionError("nothing below an item was opened")

    async def submit(self, request: OperationRequest[Any]) -> OperationAnswer[Done]:
        self.asked.append(request)
        if self.outcome is OperationOutcome.UNAVAILABLE:
            raise RuntimeError("the store is down")
        if self.outcome is OperationOutcome.UNCERTAIN:
            return OperationAnswer(
                outcome=self.outcome, payload=None, observed_at=NOW, source="graph",
                scope=Scope(kind=ScopeKind.SELF), failed_sources=("graph",), complete=False)
        return OperationAnswer(
            outcome=self.outcome, payload=Done(id=str(request.payload.id), kind="do", note=WORDS),
            observed_at=NOW, source="graph", scope=Scope(kind=ScopeKind.SELF))

    async def back(self, request: ReadRequest) -> Read[Done]:
        return self._read(Done(id=request.item_id or "", kind=self.kind, note=WORDS))

    async def blob(self, _caller: Caller, _key: str) -> Read[Any]:
        media_type, data = self.file
        return self._read(BlobPayload(
            media_type=media_type, content=Bytes(data), **self.named))  # type: ignore[arg-type]

    def operations(self) -> OperationRoute:
        async def proven(_caller: Caller) -> None:
            return None

        return OperationRoute(
            contract=ContractName.GRAPH, stable_name="thing_operations", result_type=Done,
            kinds=(OperationKindSpec("do", Do, callers=PEOPLE_AND_MCP),
                   OperationKindSpec("prove", Prove, callers=PEOPLE_AND_MCP, fresh_proof=True),
                   OperationKindSpec("close", Close)),
            callers=PEOPLE, submit_handler=self.submit, get_handler=self.back,
            fresh_proof=proven)

    def door(self, caller: Caller, **changed: Any) -> Any:
        return build_door(
            routes=(CollectionRoute(
                contract=ContractName.GRAPH, collection="rooms", stable_name="things",
                summary="List the things.",
                item_type=Item, callers=PEOPLE_AND_MCP, list_handler=self.list,
                item_handler=self.lower,
                query_type=Asked, sub_collection=SubCollectionRoute(
                    name="parts", stable_name="thing_parts", item_type=Item,
                    list_handler=self.lower)),),
            operations=(self.operations(),),
            blobs=(BlobRoute(
                contract=ContractName.FILES, stable_name="things_files", handler=self.blob,
                callers=PEOPLE_AND_MCP, media_types=(
                    "text/plain", "image/jpeg", "video/mp4", "application/pdf")),),
            identify=_as(caller), record=lambda *_: None, trace_id=lambda: None,
            **{"mask": mask_coordinates, "record_use": lambda c, kind, outcome: self.used.append(
                (c.client_sign_in_id, kind, outcome)), **changed})


class Bytes:
    """What a blob route streams, in pieces that part a mark of a camera's notes."""

    def __init__(self, data: bytes) -> None:
        self.data, self.size = data, len(data)
        self.sha256 = sha256(data).hexdigest()

    async def pieces(self, start: int, end: int) -> Any:
        for at in range(start, end, 7):
            yield self.data[at:min(at + 7, end)]


async def _submit(client: Any, kind: str) -> tuple[int, Any]:
    return await _said(await client.post(
        "/v1/graph/operations", headers=AUTH, json={"id": str(uuid4()), "kind": kind}))


async def test_only_opened_fields_leave_and_no_coordinate_in_their_words(
    aiohttp_client: Any,
) -> None:
    small = Small()
    client = await aiohttp_client(small.door(_client("graph.do")))
    status, body = await _said(await client.get("/v1/graph/rooms?unit=u", headers=AUTH))
    [item] = body["payload"]["items"]
    assert (status, set(item), set(item["inner"]), [set(one) for one in item["more"]["all"]]) == (
        200, {"id", "words", "inner", "more"}, {"name"}, [{"name"}])
    status, done = await _submit(client, "do")
    assert (status, set(done["payload"])) == (200, {"id", "kind", "note"})
    _, back = await _said(await client.get(f"/v1/graph/operations/{uuid4()}", headers=AUTH))
    for told in (body, done, back):
        assert not [word for word in SECRETS if word in json.dumps(told)], told
    # The same person, by their own session, is told all of it.
    own = await aiohttp_client(small.door(Caller(CallerKind.PERSON, person_id="alice")))
    _, whole = await _said(await own.get("/v1/graph/rooms?person=bob", headers=AUTH))
    assert all(word in json.dumps(whole) for word in SECRETS)


async def test_a_closed_filter_is_refused_and_what_lies_below_an_item_is_closed(
    aiohttp_client: Any,
) -> None:
    small = Small()
    client = await aiohttp_client(small.door(_client()))
    response = await client.get("/v1/graph/rooms?person=bob", headers=AUTH)
    assert await _said(response) == (400, {"error": "bad_request"})
    assert await _said(await client.get("/v1/graph/rooms/1/parts", headers=AUTH)) == NOT_FOUND
    assert small.asked == []


async def test_a_door_without_a_mask_tells_an_mcp_client_nothing(aiohttp_client: Any) -> None:
    small = Small()
    client = await aiohttp_client(small.door(_client("graph.do"), mask=no_mask))
    status, body = await _said(await client.get("/v1/graph/rooms", headers=AUTH))
    assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)


@pytest.mark.parametrize(("kind", "granted"), [
    ("do", ()), ("prove", ("graph.prove",)), ("close", ("graph.close",))])
async def test_a_kind_that_is_not_granted_not_opened_or_wants_fresh_proof_is_not_found(
    aiohttp_client: Any, kind: str, granted: tuple[str, ...],
) -> None:
    small = Small()
    client = await aiohttp_client(small.door(_client("graph.other", *granted)))
    assert await _submit(client, kind) == NOT_FOUND
    assert (small.asked, small.used) == ([], [])


@pytest.mark.parametrize("kind", ["close", "prove", "gone_since"])
async def test_an_operation_of_another_kind_is_not_read_back(
    aiohttp_client: Any, kind: str,
) -> None:
    small = Small()
    small.kind = kind
    client = await aiohttp_client(small.door(_client("graph.do", "graph.close", "graph.prove")))
    status, body = await _said(await client.get(f"/v1/graph/operations/{uuid4()}", headers=AUTH))
    assert (status, body["outcome"], body["payload"]) == (200, "nothing_found", None)


@pytest.mark.parametrize("outcome", list(OperationOutcome))
async def test_what_a_client_does_is_recorded_however_it_ends(
    aiohttp_client: Any, outcome: OperationOutcome,
) -> None:
    small = Small()
    small.outcome = outcome
    await _submit(await aiohttp_client(small.door(_client("graph.do"))), "do")
    assert small.used == [("sign-in-1", "graph.do", outcome)]
    # What a person does by their own session is not theirs through a client.
    await _submit(await aiohttp_client(
        small.door(Caller(CallerKind.PERSON, person_id="alice"))), "do")
    assert len(small.used) == 1


def _drawn() -> bytes:
    out = BytesIO()
    Image.new("RGB", (8, 8), "white").save(out, "JPEG")
    return out.getvalue()


PICTURE = _drawn()
EXIF = b"\xff\xd8\xff\xe1\x00\x20Exif\x00\x00GPS" + b"\x00" * 40


@pytest.mark.parametrize(("media_type", "data", "leaves"), [
    ("text/plain", b"plain words", True),
    ("text/plain", WORDS.encode(), False),
    ("text/plain", b"\xff\xfe not words", False),
    ("text/plain", b"a" * (1024 * 1024 + 1), False),
    ("image/jpeg", PICTURE, True),
    ("image/jpeg", EXIF, False),
    ("video/mp4", b"\x00" * 60, False),
    ("application/pdf", b"%PDF-1.7 " + b"\x00" * 60, False),
], ids=["words", "a coordinate", "not words", "too long", "a picture", "a camera's notes", "video",
        "another file"])
async def test_a_file_leaves_only_where_nothing_in_it_tells_where_it_is_from(
    aiohttp_client: Any, media_type: str, data: bytes, leaves: bool,
) -> None:
    small = Small()
    small.file = (media_type, data)
    path = f"/v1/files/blobs/{'0' * 64}"
    client = await aiohttp_client(small.door(_client()))
    async with client.get(path, headers=AUTH) as response:
        body = await response.read()
    assert (body == data) is leaves
    if not leaves:
        assert (response.status, json.loads(body)["outcome"]) == (404, "nothing_found")
    own = await aiohttp_client(small.door(Caller(CallerKind.PERSON, person_id="alice")))
    async with own.get(path, headers=AUTH) as response:
        assert await response.read() == data


def _picture(kind: str, **how: Any) -> bytes:
    out = BytesIO()
    frames = [Image.effect_noise((64, 64), 90 + n).convert("P" if kind == "GIF" else "RGB")
              for n in range(3)]
    more = {"save_all": True, "append_images": frames[1:]} if kind == "GIF" else {}
    frames[0].save(out, kind, **more, **how)
    return out.getvalue()


def _words(kind: str) -> PngInfo:
    said = PngInfo()
    said.add_text("Comment", "Taken at the pier", zip=kind == "zTXt")
    if kind == "iTXt":
        said = PngInfo()
        said.add_itxt("Comment", "Taken at the pier")
    return said


@pytest.mark.parametrize(("media_type", "data", "leaves"), [
    ("image/png", _picture("PNG"), True),
    *(("image/png", _picture("PNG", pnginfo=_words(kind)), False)
      for kind in ("tEXt", "zTXt", "iTXt")),
    ("image/jpeg", _picture("JPEG", quality=95), True),
    ("image/jpeg", _picture("JPEG", progressive=True), True),
    ("image/jpeg", _picture("JPEG", comment=b"Taken at the pier"), False),
    ("image/gif", _picture("GIF"), True),
    ("image/gif", _picture("GIF", comment=b"Taken at the pier"), False),
    ("image/webp", _picture("WEBP"), True),
    ("image/gif", _picture("GIF")[:-40], False),
    ("image/png", _picture("PNG")[:-40], False),
    ("image/jpeg", b"\xff\xd8\xff\xdb" + b"\x00" * 60, False),
], ids=["png", "tEXt", "zTXt", "iTXt", "jpeg", "progressive jpeg", "jpeg comment", "gif",
        "gif comment", "webp", "cut gif", "cut png", "no jpeg"])
async def test_a_picture_with_words_written_into_it_does_not_leave(
    media_type: str, data: bytes, leaves: bool,
) -> None:
    assert await leaves_nothing_behind(media_type, Bytes(data), mask_coordinates) is leaves


class Copied(bytes):
    """Bytes that count how many of them were copied, in themselves and in all made of them."""

    count = 0

    def __getitem__(self, at: Any) -> Any:
        return self._made(super().__getitem__(at)) if isinstance(at, slice) else (
            super().__getitem__(at))

    def __add__(self, more: Any) -> Copied:
        return self._made(super().__add__(more))

    def __radd__(self, before: bytes) -> Copied:
        return self._made(bytes(before) + bytes(self))

    @classmethod
    def _made(cls, data: bytes) -> Copied:
        cls.count += len(data)
        return cls(data)


@pytest.mark.parametrize(("media_type", "start", "part", "end"), [
    ("image/gif", b"GIF89a" + bytes(7) + b"\x21\xf9", b"\x01\x00", b"\x00\x3b"),
    ("image/jpeg", b"\xff\xd8\xff\xda\x00\x02", b"\xff\x00", b"\xff\xd9"),
    ("image/jpeg", b"\xff\xd8", b"\xff\xe0\x00\x02", b"\xff\xd9"),
], ids=["gif blocks", "jpeg pixels", "jpeg parts"])
async def test_a_picture_made_of_tiny_parts_is_not_copied_at_each_of_them(
    monkeypatch: pytest.MonkeyPatch, media_type: str, start: bytes, part: bytes, end: bytes,
) -> None:
    data = start + part * ((PIECE_BYTES - len(start + end)) // len(part)) + end
    picture = HeldBlob.checked(sha256(data).hexdigest(), Copied(data))
    monkeypatch.setattr(Copied, "count", 0)
    assert await leaves_nothing_behind(media_type, picture, mask_coordinates)
    assert len(data) <= Copied.count <= 8 * len(data)


@pytest.mark.parametrize("title", [
    f"{LAT:.4f}_{LNG:.4f}.png", f"{LAT:.4f}-{LNG:.4f}.png", f"{WHERE}.png",
    f"碼頭 {LAT:.4f}_{LNG:.4f}", f"碼頭_{WHERE}", f"-{LAT:.4f}_-{LNG:.4f}"])
async def test_neither_name_of_an_export_tells_where_it_is_from(
    aiohttp_client: Any, title: str,
) -> None:
    small = Small()
    filename, name = file_names(title, "/out/map.png")
    small.named = {"filename": filename, "name": name, "attachment": True}
    said = {}
    for whose, caller in (("own", Caller(CallerKind.PERSON, person_id="alice")),
                          ("client", _client())):
        client = await aiohttp_client(small.door(caller))
        async with client.get(f"/v1/files/blobs/{'0' * 64}", headers=AUTH) as response:
            said[whose] = unquote(response.headers["Content-Disposition"])
    for number in (f"{LAT:.4f}", f"{LNG:.4f}"):
        assert number in said["own"]
        assert number not in said["client"]
    assert 'filename="file.png"' in said["client"]


@pytest.mark.parametrize(("filename", "name", "told"), [
    ("a.txt", None, 'attachment; filename="a.txt"'),
    ("trip.txt", f"{WHERE}.txt",
     "attachment; filename=\"file.txt\"; filename*=UTF-8''%5Blocation%20withheld%5D.txt"),
    (f"{WHERE}.txt".replace(", ", "_"), None, 'attachment; filename="file.txt"'),
    ("2026-12-20_plan.txt", "2026-12-20 plan.txt",
     "attachment; filename=\"2026-12-20_plan.txt\"; filename*=UTF-8''2026-12-20%20plan.txt"),
])
async def test_the_name_a_file_is_sent_under_tells_no_coordinate(
    aiohttp_client: Any, filename: str, name: str | None, told: str,
) -> None:
    small = Small()
    small.named = {"filename": filename, "name": name, "attachment": True}
    path = f"/v1/files/blobs/{'0' * 64}"
    client = await aiohttp_client(small.door(_client()))
    async with client.get(path, headers=AUTH) as response:
        assert (response.status, response.headers["Content-Disposition"]) == (200, told)
    own = await aiohttp_client(small.door(Caller(CallerKind.PERSON, person_id="alice")))
    async with own.get(path, headers=AUTH) as response:
        assert filename in response.headers["Content-Disposition"]
