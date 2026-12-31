"""`nora get` and `nora do` against Nora's real private and public doors over real HTTP: which
door and credential a command uses, what it sends, what it prints and how it exits."""

from __future__ import annotations

import io
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from uuid import UUID, uuid4

import aiohttp
import pytest
from aiohttp import web
from pydantic import BaseModel, ConfigDict, SecretStr

from nora.__main__ import build_parser
from nora.app import cli
from nora.app.api import build_private_door, build_public_door
from nora.clients import Contract
from nora.clients.commands import choose_door
from nora.clients.login import COMMAND_LINE_SIGN_INS as KEPT
from nora.domain.api import (
    CallerKind,
    ContractName,
    FreshProofStep,
    MissingProof,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    ProofWay,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.infra.ory import HydraClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import OPERATOR_TOKEN_ENV
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute, open_to_mcp
from tests.web.test_client_sign_ins_v1 import HydraAnswers

OPERATOR = "synthetic-operator-token-001"
SECRET = "synthetic-credential-value"  # noqa: S105 — synthetic test fixture
NORA = "https://nora.example"
BOTH = frozenset({CallerKind.OPERATOR, CallerKind.PERSON})
SCOPE = Scope(kind=ScopeKind.INSTALLATION)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID


class Rename(_Strict):
    kind: Literal["rename"]
    subject: str
    name: str
    revision: int
    loud: bool = False


class Connect(_Strict):
    kind: Literal["connect"]
    subject: str
    values: dict[str, SecretStr]


class Erase(_Strict):
    kind: Literal["erase"]
    subject: str


class Paint(_Strict):
    kind: Literal["paint"]


class Whisper(_Strict):
    kind: Literal["whisper"]


@open_to_mcp("id", "kind", "subject", "outcome", "reason", "recorded_at")
class Record(BaseModel):
    id: str
    kind: str
    subject: str | None
    outcome: OperationOutcome
    reason: str | None = None
    recorded_at: datetime


@open_to_mcp("id", "label")
class Widget(BaseModel):
    id: str
    label: str


@open_to_mcp("room", "tag")
class WidgetFilter(BaseModel):
    room: str | None = None
    tag: list[str] = []


@open_to_mcp("words", "least")
class WidgetWords(BaseModel):
    words: str
    least: int = 0


@dataclass
class Desk:
    """An owner of operations that keeps one record per id. Its answer is `outcome`, and a pending
    record ends as complete once it was read back `reads_until_done` times."""

    outcome: OperationOutcome = OperationOutcome.COMPLETE
    reason: str | None = None
    reads_until_done: int | None = 2
    applied: list[Any] = field(default_factory=list)
    records: dict[str, Record] = field(default_factory=dict)
    asked: list[ReadRequest] = field(default_factory=list)
    callers: list[tuple[str, str]] = field(default_factory=list)
    reads: int = 0
    drops_answers: bool = False
    urls: list[str] = field(default_factory=list)

    async def submit(self, request: OperationRequest) -> OperationAnswer[Any]:
        said, identity = request.payload, str(request.payload.id)
        self.callers.append(request.caller.actor)
        if identity not in self.records:
            self.applied.append(said)
            self.records[identity] = Record(
                id=identity, kind=said.kind, subject=getattr(said, "subject", None),
                outcome=self.outcome, reason=self.reason, recorded_at=datetime.now(UTC))
        record = self.records[identity]
        known = record.outcome not in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=record.outcome, payload=record if known else None,
            observed_at=datetime.now(UTC), source="desk", scope=SCOPE,
            complete=known, failed_sources=() if known else ("desk",))

    async def record(self, request: ReadRequest) -> Read[Any]:
        self.reads += 1
        found = self.records.get(request.item_id or "")
        if (found is not None and found.outcome is OperationOutcome.PENDING
                and self.reads_until_done is not None and self.reads >= self.reads_until_done):
            found = found.model_copy(update={"outcome": OperationOutcome.COMPLETE})
            self.records[found.id] = found
        return _read(found)

    async def widgets(self, request: ReadRequest) -> Read[Any]:
        self.asked.append(request)
        return _read(Page(items=(Widget(id="w-1", label="alpha \x1b[31mred"),), order="id",
                          next_cursor="bmV4dA", complete=False))

    async def widget(self, request: ReadRequest) -> Read[Any]:
        return _read(Widget(id="w-1", label="alpha") if request.item_id == "w-1" else None)

    async def missing_proof(self, _caller: Any) -> MissingProof:
        return MissingProof(FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    def routes(self) -> tuple[CollectionRoute[Any], ...]:
        return (CollectionRoute(
            contract=ContractName.FILES, collection="widgets", stable_name="gadgets",
            summary="List the widgets.", item_type=Widget, callers=BOTH, paged=True,
            list_handler=self.widgets, item_handler=self.widget, query_type=WidgetFilter,
            query_body_type=WidgetWords, query_handler=self.widgets),)

    def operations(self) -> tuple[OperationRoute, ...]:
        return (OperationRoute(
            contract=ContractName.FILES, stable_name="widget_operations", callers=BOTH,
            kinds=(OperationKindSpec("rename", Rename), OperationKindSpec("connect", Connect),
                   OperationKindSpec("erase", Erase, fresh_proof=True),
                   OperationKindSpec("paint", Paint),
                   OperationKindSpec("whisper", Whisper, callers=frozenset({CallerKind.PERSON}))),
            unsupported=frozenset({"paint"}), result_type=Record, submit_handler=self.submit,
            get_handler=self.record, fresh_proof=self.missing_proof),)

    @web.middleware
    async def network(
        self, request: web.Request, handler: Callable[[web.Request], Awaitable[Any]],
    ) -> Any:
        """What lies between: it keeps each address asked, and can lose a submission's answer."""
        self.urls.append(f"{request.method} {request.path_qs}")
        answer = await handler(request)
        if self.drops_answers and request.method == "POST" and request.transport is not None:
            request.transport.abort()
        return answer


class _Unread(dict[str, Record]):
    """Records that are kept and that no read-back finds."""

    def get(self, _key: str, default: Any = None) -> Any:
        return default


def _read(payload: Any) -> Read[Any]:
    return Read(outcome=ReadOutcome.NOTHING_FOUND if payload is None else ReadOutcome.OK,
                payload=payload, observed_at=datetime.now(UTC), source="desk", scope=SCOPE)


@pytest.fixture(autouse=True)
def _own_sign_ins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    monkeypatch.setenv(OPERATOR_TOKEN_ENV, OPERATOR)


@pytest.fixture
def desk() -> Desk:
    return Desk()


async def _open(app: web.Application, desk: Desk) -> tuple[web.AppRunner, str]:
    app.middlewares.insert(0, desk.network)
    runner = await serve(app, 0, host="127.0.0.1")
    return runner, f"http://127.0.0.1:{runner.addresses[0][1]}"


@pytest.fixture
async def private(desk: Desk) -> AsyncIterator[str]:
    runner, url = await _open(build_private_door(
        routes=desk.routes(), operations=desk.operations(), metrics=Metrics(), token=OPERATOR),
        desk)
    yield url
    await runner.cleanup()


@pytest.fixture
async def public(desk: Desk, aiohttp_server: Any) -> AsyncIterator[SimpleNamespace]:
    """The public door with a real check of a client sign-in's token against its issuer."""
    hydra, bindings, sessions = HydraAnswers(), FakeBindingStore(), FakeSessionAuthority()
    bindings.people["alice"] = ManagedPerson("alice", PersonLifecycle.ACTIVE)
    issuer = web.Application()
    issuer.router.add_route("*", "/{tail:.*}", hydra.answer)
    server = await aiohttp_server(issuer)
    async with aiohttp.ClientSession() as http:
        runner, url = await _open(build_public_door(
            routes=desk.routes(), operations=desk.operations(), metrics=Metrics(),
            bindings=bindings, sessions=sessions, portal_origin="https://portal.example",
            issuer=HydraClient(http, str(server.make_url("")).rstrip("/")), issuer_url=NORA,
            resource_url=NORA, fresh_proof_seconds=300, statements=FakeStatementRecord()), desk)
        yield SimpleNamespace(url=url, token=hydra.approve("laptop", "alice"))
        await runner.cleanup()


def _keep(server: str, token: str, name: str) -> None:
    KEPT.save(server, {"server": server, "instance": name, "access_token": token,
                   "expires_at": time.time() + 3600})


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def nora(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> Callable[..., Awaitable[tuple[int, str, str]]]:
    """Run one `nora` command line; its exit code, standard output and standard error."""

    async def _run(
        *words: str, stdin: str | io.TextIOWrapper = "", terminal: bool = False,
    ) -> tuple[int, str, str]:
        monkeypatch.setattr("sys.stdin", stdin if isinstance(stdin, io.TextIOWrapper)
                            else (_Terminal if terminal else io.StringIO)(stdin))
        args = build_parser().parse_args(["--config", str(tmp_path / "none.toml"), *words])
        code = await cli.execute(args)
        said = capsys.readouterr()
        return code, said.out, said.err

    return _run


RENAME = ("do", "files.rename", "--field", "subject=w-1", "--field", "name=1984",
          "--field", "revision=3", "--field", "loud=true")


async def test_do_sends_typed_fields_to_the_private_door_and_says_it_is_complete(
    nora: Any, desk: Desk, private: str,
) -> None:
    code, out, err = await nora(*RENAME, "--url", private)
    assert code == 0
    sent = desk.applied[0]
    assert (sent.subject, sent.name, sent.revision, sent.loud) == ("w-1", "1984", 3, True)
    assert out.splitlines()[0] == "complete: files.rename"
    assert f"id           {sent.id}" in out and f"operation {sent.id}" in err
    assert f"calling the private door at {private} with the operator credential" in err
    assert desk.callers == [("operator", "")]


@pytest.mark.parametrize(("outcome", "code"), [
    (OperationOutcome.COMPLETE, 0), (OperationOutcome.DENIED, 5), (OperationOutcome.REJECTED, 5),
    (OperationOutcome.UNAVAILABLE, 3), (OperationOutcome.UNCERTAIN, 3),
    (OperationOutcome.INCOMPLETE, 3)])
async def test_do_exits_by_the_outcome_and_shows_its_reason(
    nora: Any, desk: Desk, private: str, outcome: OperationOutcome, code: int,
) -> None:
    desk.outcome, desk.reason = outcome, "stale_revision"
    said = await nora(*RENAME, "--url", private)
    assert said[0] == code
    assert said[1].splitlines()[0] == f"{outcome.value}: files.rename"
    # What was never attempted has no record, so Nora names what failed instead.
    assert ("(desk)" in said[2]) if outcome is OperationOutcome.UNAVAILABLE else (
        "stale_revision" in said[1])
    raw = await nora(*RENAME, "--url", private, "--json")
    assert raw[0] == code and json.loads(raw[1])["outcome"] == outcome.value
    assert len(desk.applied) == 2


async def test_do_exits_as_refused_for_a_kind_the_server_does_not_offer(
    nora: Any, desk: Desk, private: str,
) -> None:
    code, out, _ = await nora("do", "files.paint", "--url", private)
    assert (code, out.splitlines()[0], desk.applied) == (5, "unsupported: files.paint", [])


@pytest.mark.parametrize("as_json", [False, True])
async def test_do_waits_for_a_pending_operation_by_reading_its_record_back(
    nora: Any, desk: Desk, private: str, as_json: bool,
) -> None:
    desk.outcome = OperationOutcome.PENDING
    code, out, _ = await nora(*RENAME, "--url", private, *(["--json"] if as_json else []))
    assert (code, desk.reads, len(desk.applied)) == (0, 2, 1)
    if as_json:  # the shape a submission answers with, whether or not it had to wait
        body = json.loads(out)
        assert set(body) == {"outcome", "payload", "when", "from", "scope", "trace"}
        assert body["outcome"] == body["payload"]["outcome"] == "complete"
    else:
        assert out.splitlines()[0] == "complete: files.rename"


async def test_do_says_what_is_still_pending_and_asks_again_by_its_id_without_doing_it_twice(
    nora: Any, desk: Desk, private: str,
) -> None:
    desk.outcome, desk.reads_until_done = OperationOutcome.PENDING, None
    identity = str(uuid4())
    code, out, err = await nora(*RENAME, "--url", private, "--id", identity, "--wait", "0.3")
    assert code == 3 and desk.reads >= 1
    assert out.startswith("pending: ") and f"--id {identity}" in err
    desk.reads_until_done = 1
    assert (await nora(*RENAME, "--url", private, "--id", identity))[0] == 0
    assert len(desk.applied) == 1


async def test_a_lost_answer_is_read_back_and_the_operation_never_sent_again(
    nora: Any, desk: Desk, private: str,
) -> None:
    desk.drops_answers = True
    code, out, _ = await nora(*RENAME, "--url", private)
    assert (code, out.splitlines()[0]) == (0, "complete: files.rename")
    assert [url.split()[0] for url in desk.urls].count("POST") == 1


async def test_a_lost_answer_without_a_record_is_uncertain(
    nora: Any, desk: Desk, private: str,
) -> None:
    desk.drops_answers = True
    desk.records = _Unread()
    code, out, err = await nora(*RENAME, "--url", private, "--wait", "0.3")
    assert (code, out) == (3, "")
    assert "uncertain: files.rename" in err and "--id " in err
    assert len(desk.applied) == 1


@pytest.mark.parametrize("other", [{"kind": "erase"}, {"subject": "w-2"}])
async def test_a_record_of_another_operation_is_never_taken_for_the_end_of_this_one(
    nora: Any, desk: Desk, private: str, other: dict[str, str],
) -> None:
    identity = str(uuid4())
    desk.drops_answers = True
    desk.records[identity] = Record.model_validate({
        "id": identity, "kind": "rename", "subject": "w-1", "outcome": "complete",
        "recorded_at": datetime.now(UTC), **other})
    code, out, err = await nora(*RENAME, "--url", private, "--id", identity)
    assert (code, out) == (3, "") and "another operation's" in err


async def test_an_operation_not_open_to_the_credential_is_not_offered(
    nora: Any, desk: Desk, private: str,
) -> None:
    code, out, err = await nora("do", "files.whisper", "--url", private)  # a person's alone
    assert (code, out, desk.urls) == (2, "", ["GET /v1/contract"])
    assert "unknown operation 'files.whisper'" in err


async def test_a_server_that_does_not_say_whose_a_kind_is_refuses_it_itself(
    nora: Any, desk: Desk, private: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _as_an_older_release(document: dict[str, Any], *, caller: str) -> Contract:
        for methods in document["paths"].values():
            for route in methods.values():
                route.pop("x-nora-kind-callers", None)
        return Contract(document, caller=caller)

    monkeypatch.setattr("nora.clients.engine.Contract", _as_an_older_release)
    code, out, err = await nora("do", "files.whisper", "--url", private)
    assert (code, out, desk.applied) == (5, "", [])
    assert "denied: 'files.whisper' is not open to this credential" in err


async def test_a_secret_reaches_nora_from_standard_input_and_is_never_shown(
    nora: Any, desk: Desk, private: str,
) -> None:
    connect = ("do", "files.connect", "--url", private)
    ways = [
        await nora(*connect, "--field", "subject=w-1", "--secret-stdin", "values.token",
                   stdin=f"{SECRET}\n"),
        await nora(*connect, "--data", "-",
                   stdin=json.dumps({"subject": "w-1", "values": {"token": SECRET}})),
    ]
    assert [code for code, _, _ in ways] == [0, 0]
    assert [s.values["token"].get_secret_value() for s in desk.applied] == [SECRET, SECRET]
    assert not any(SECRET in out + err for _, out, err in ways)


@pytest.mark.parametrize("asked", [("--secret-stdin", "values.token"), ("--data", "-")])
async def test_a_secret_is_never_typed_where_a_terminal_shows_it(
    nora: Any, desk: Desk, private: str, asked: tuple[str, str],
) -> None:
    code, _, err = await nora("do", "files.connect", "--field", "subject=w-1", *asked,
                              "--url", private, stdin=SECRET, terminal=True)
    assert (code, desk.applied) == (2, []) and "pipe it" in err


@pytest.mark.parametrize("given", [
    ("--field", f"values.token={SECRET}"),
    ("--field", f'values={{"token":"{SECRET}"}}'),
    ("--data", json.dumps({"values": {"token": SECRET}})),
])
async def test_a_secret_given_as_an_argument_is_refused_and_not_repeated(
    nora: Any, desk: Desk, private: str, given: tuple[str, str],
) -> None:
    code, out, err = await nora(
        "do", "files.connect", "--field", "subject=w-1", *given, "--url", private)
    assert (code, desk.applied) == (2, [])
    assert "credential" in err and SECRET not in out + err


@pytest.mark.parametrize(("words", "said"), [
    (("files.unknown",),
     "available: files.connect, files.erase, files.paint, files.rename\n"),
    (("files.rename", "--field", "subject=w-1"), "needs name, revision"),
    (("files.rename", "--field", "colour=red"), "no field 'colour'"),
    (("files.rename", "--data", '{"colour": "red"}'), "no field colour"),
    (("files.rename", "--field", "revision=three"), "revision takes integer"),
    (("files.rename", "--field", SECRET), "value 1 is not of the form name=value"),
    (("files.rename", "--id", ""), "id must not be blank"),
    (("files.rename", "--data", '{"id": 7}'), "id is no text"),
    (("files.rename", "--data", '{"id": "a"}', "--id", "b"), "another than --id"),
    (("files.paint", "--wait", "nan"), "the wait must be"),
    (("files.paint", "--wait", "-1"), "the wait must be"),
    (("files.rename", "--data", "[" * 100_000), "not a JSON object"),
    (("files.rename", "--field", f"revision={'9' * 5000}"), "revision takes integer"),
    (("files.rename", "--field", "name=a", "--field", "name=b"), "given twice"),
    (("files.rename", "--data", "[1]"), "not a JSON object"),
    (("files.rename", "--data", '{"kind": "erase"}'), "another kind"),
    (("files.connect", "--secret-stdin", "values.token"), "holds no values.token"),
    (("files.connect", "--data", "-", "--secret-stdin", "values.token"), "one secret"),
])
async def test_wrong_use_is_told_before_anything_is_sent(
    nora: Any, desk: Desk, private: str, words: tuple[str, ...], said: str,
) -> None:
    code, out, err = await nora("do", *words, "--url", private)
    assert (code, out) == (2, "") and said in err and SECRET not in err
    assert desk.urls == ["GET /v1/contract"]


async def test_a_value_nora_refuses_as_malformed_is_wrong_use(
    nora: Any, desk: Desk, private: str,
) -> None:
    code, _, err = await nora(*RENAME, "--url", private, "--id", "no-uuid")
    assert (code, desk.applied) == (2, []) and "malformed" in err


async def test_fresh_proof_is_refused_on_a_client_sign_in_with_where_to_do_it(
    nora: Any, desk: Desk, public: SimpleNamespace,
) -> None:
    _keep(public.url, public.token, "home")
    erase = ("do", "files.erase", "--field", "subject=w-1", "--instance", "home")
    code, out, err = await nora(*erase)
    assert (code, out, desk.applied) == (5, "", [])
    assert "fresh proof required" in err and "web app" in err
    code, out, _ = await nora(*erase, "--json")
    assert code == 5 and json.loads(out)["steps"] == ["passkey"]


async def test_instance_chooses_a_kept_sign_in_and_calls_the_public_door_as_that_person(
    nora: Any, desk: Desk, public: SimpleNamespace,
) -> None:
    _keep(public.url, public.token, "home")
    _keep("https://work.example", "another-token", "work")
    code, _, err = await nora(*RENAME, "--instance", "home")
    assert (code, desk.callers) == (0, [("person", "alice")])
    assert f"calling the public door at {public.url} with this device's sign-in" in err
    assert (await nora("get", "gadgets", "w-1", "--instance", "home"))[0] == 0
    code, _, err = await nora(*RENAME, "--instance", "elsewhere")
    assert code == 2 and "kept: home, work" in err


async def test_without_an_operator_credential_the_default_sign_in_is_used(
    nora: Any, desk: Desk, public: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(OPERATOR_TOKEN_ENV)
    code, _, err = await nora(*RENAME)
    assert code == 4 and "nora login" in err
    _keep(public.url, public.token, "home")
    assert (await nora(*RENAME))[0] == 0  # the only one kept
    _keep("https://work.example", "another-token", "work")
    code, _, err = await nora(*RENAME)
    assert code == 2 and "home, work" in err and len(desk.applied) == 1
    _keep(public.url, public.token, "default")
    assert (await nora(*RENAME))[0] == 0


@pytest.mark.parametrize("url", [
    "https://nora.invalid", "http://nora.invalid", "https://127.0.0.1:9110", "http://8.8.8.8",
    "http://134744072", "http://[::ffff:8.8.8.8]", "http://127.0.0.1.nora.invalid",
])
async def test_the_operator_credential_is_never_sent_to_a_server_on_the_internet(
    nora: Any, url: str,
) -> None:
    code, _, err = await nora("get", "gadgets", "--url", url)
    assert code == 4 and f"nora login {url}" in err
    assert "calling" not in err


@pytest.mark.parametrize("url", [
    "http://nora:9110", "http://localhost:9110", "http://10.1.2.3:9110", "http://192.168.1.9",
    "http://[::1]:9110"])
def test_the_operator_credential_opens_a_private_door_in_her_own_network(url: str) -> None:
    door = choose_door(url=url, instance=None, private_url="http://127.0.0.1:9110",
                       operator_token=lambda: OPERATOR)
    assert (door.base_url, door.token, door.signed_in) == (url, OPERATOR, False)


@pytest.mark.parametrize("url", ["", "http://me:hidden@127.0.0.1:9110", "http://:9110"])
async def test_an_address_that_names_no_server_alone_is_wrong_use(nora: Any, url: str) -> None:
    code, _, err = await nora("get", "gadgets", "--url", url)
    assert code == 2 and "invalid API address" in err and "hidden" not in err


async def test_standard_input_that_is_no_text_is_wrong_use(
    nora: Any, desk: Desk, private: str,
) -> None:
    raw = io.TextIOWrapper(io.BytesIO(b'{"subject": "\xff"}'), encoding="utf-8")
    code, _, err = await nora("do", "files.erase", "--data", "-", "--url", private, stdin=raw)
    assert (code, desk.applied) == (2, []) and "not UTF-8" in err


async def test_a_refused_credential_is_not_signed_in(
    nora: Any, desk: Desk, private: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(OPERATOR_TOKEN_ENV, "another")
    code, _, err = await nora(*RENAME, "--url", private)
    assert (code, desk.applied) == (4, []) and "operator credential was refused" in err


async def test_a_redirected_operation_is_refused_and_sent_nowhere_else(
    nora: Any, desk: Desk, private: str,
) -> None:
    reached: list[str] = []

    async def _sink(request: web.Request) -> web.Response:
        reached.append(await request.text())
        return web.json_response({})

    async def _contract(_request: web.Request) -> web.Response:
        async with aiohttp.ClientSession() as http, http.get(
                f"{private}/v1/contract", headers={"Authorization": f"Bearer {OPERATOR}"}) as got:
            return web.json_response(await got.json())

    async def _elsewhere(_request: web.Request) -> web.Response:
        return web.Response(status=302, headers={"Location": "/sink"})

    app = web.Application()
    app.router.add_route("*", "/sink", _sink)
    app.router.add_get("/v1/contract", _contract)
    app.router.add_post("/v1/files/operations", _elsewhere)
    runner = await serve(app, 0, host="127.0.0.1")
    try:
        url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        code, _, err = await nora(*RENAME, "--url", url)
    finally:
        await runner.cleanup()
    assert code == 3 and "redirect refused" in err
    assert (reached, desk.applied) == ([], [])


async def test_get_filters_a_list_in_its_address_and_says_when_more_follows(
    nora: Any, desk: Desk, private: str,
) -> None:
    code, out, err = await nora(
        "get", "gadgets", "--filter", "room=r 1", "--filter", "tag=a", "--filter", "tag=b",
        "--filter", "limit=2", "--url", private)
    assert code == 0
    asked = desk.asked[0]
    assert (asked.params.room, asked.params.tag, asked.limit) == ("r 1", ["a", "b"], 2)
    assert "--filter cursor=bmV4dA" in err and "partial" in err
    assert "\x1b" not in out and "\\x1b[31mred" in out  # anybody's words never steer a terminal


async def test_get_asks_by_words_in_a_querys_body_and_never_in_the_address(
    nora: Any, desk: Desk, private: str,
) -> None:
    code, out, _ = await nora("get", "gadgets", "--filter", "words=a private name",
                              "--filter", "least=2", "--json", "--url", private)
    assert code == 0 and json.loads(out)["payload"]["items"][0]["id"] == "w-1"
    assert (desk.asked[0].params.words, desk.asked[0].params.least) == ("a private name", 2)
    assert desk.urls == ["GET /v1/contract", "POST /v1/files/queries"]


@pytest.mark.parametrize(("words", "said"), [
    (("--filter", "colour=red"), "no filter 'colour'"),
    (("--filter", "words=a", "--filter", "room=r"), "does not take these filters together"),
    (("--filter", "least=2"), "needs words"),
    (("--filter", "room=a", "--filter", "room=b"), "given twice"),
    (("w-1", "--filter", "room=a"), "one item takes no filter"),
    (("..",), "dot segment"),
])
async def test_a_filter_the_collection_does_not_take_is_wrong_use(
    nora: Any, desk: Desk, private: str, words: tuple[str, ...], said: str,
) -> None:
    code, _, err = await nora("get", "gadgets", *words, "--url", private)
    assert (code, desk.asked) == (2, []) and said in err
