"""Operation route declarations, HTTP handlers, envelopes and OpenAPI entries for v1 API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Any, Generic, TypeVar, Union
from uuid import uuid4

from aiohttp import web
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    WithJsonSchema,
)

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    MissingProof,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.room_hold import RoomHolds

from .body import (
    CALLER_KEY,
    COOKIE_AUTH_KEY,
    SIGN_IN_MAX_BODY_BYTES,
    read_bounded_body,
    refused_sender,
)
from .envelope import (
    ReadSourcePayload,
    ScopePayload,
    serialize_item_read,
    unavailable_envelope,
)
from .outside import Mask, open_to_mcp, told
from .routes import STABLE_NAME_RE, ItemHandler

log = logging.getLogger("nora.web.v1.operations")

PayloadT = TypeVar("PayloadT")

#: Seconds a submission waits for another process's hold on its identity before it is unavailable.
IDENTITY_WAIT_SECONDS = 5.0
_RETRY_SECONDS = 0.25
KIND_MARK = "x-nora-operation-kind"
OperationKindName = Annotated[str, WithJsonSchema({"type": "string", KIND_MARK: True})]
"""A `contract.kind` name; the contract document closes it to the kinds its door serves."""

_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
OperationHandler = Callable[[OperationRequest], Awaitable[OperationAnswer[Any]]]
FreshProofCheck = Callable[[Caller], Awaitable[MissingProof | None]]
"""`None` when the caller holds fresh proof, else what is missing; raises when unreadable."""
RefusedFirst = Callable[[OperationRequest], Awaitable[OperationAnswer[Any] | None]]
"""The answer no fresh proof would change, given before one is asked for; else `None`."""
RecordOperation = Callable[[str, str, str], None]
RecordUse = Callable[[Caller, str, OperationOutcome], None]
"""Told of every `contract.kind` an MCP client's sign-in was used for, and how that ended."""
RecordReadFn = Callable[[str, str, str], None]
TraceIdFn = Callable[[], str | None]


@open_to_mcp("outcome", "payload", "when", "source_info", "scope", "trace")
class OperationEnvelope(BaseModel, Generic[PayloadT]):
    """Six-part wire answer shared by every v1 operation route."""

    model_config = ConfigDict(populate_by_name=True)

    outcome: OperationOutcome
    payload: PayloadT | None = None
    when: datetime
    source_info: ReadSourcePayload = Field(alias="from")
    scope: ScopePayload | None = None
    trace: str | None = None


@dataclass(frozen=True)
class OperationKindSpec:
    """One closed operation kind and its strict request model. Its `callers` replace its route's
    and alone can open it to an MCP client. After `refused_first`, a `fresh_proof` kind without a
    recent proof is refused with 403 `fresh_proof_required` and the `steps` that would do."""

    kind: str
    request_type: type[BaseModel]
    fresh_proof: bool = False
    callers: frozenset[CallerKind] | None = None
    refused_first: RefusedFirst | None = None

    def __post_init__(self) -> None:
        if not _KIND_RE.fullmatch(self.kind):
            raise ValueError(f"invalid operation kind: {self.kind!r}")
        if not (isinstance(self.request_type, type) and issubclass(self.request_type, BaseModel)):
            raise TypeError("OperationKindSpec.request_type must be a Pydantic BaseModel subclass")
        if self.callers is not None and (
            not isinstance(self.callers, frozenset) or not self.callers
            or any(not isinstance(c, CallerKind) for c in self.callers)
        ):
            raise TypeError("OperationKindSpec.callers must be a non-empty frozenset of CallerKind")


@dataclass(frozen=True)
class OperationRoute:
    """Declared operation submit and read-back routes for one contract. A path's body bound is
    the largest its owners declare. A kind in `unsupported` is described, listed as such in the
    contract document and answered `unsupported` without reaching the handler."""

    contract: ContractName
    stable_name: str
    callers: frozenset[CallerKind]
    kinds: tuple[OperationKindSpec, ...]
    result_type: type[BaseModel]
    submit_handler: OperationHandler
    get_handler: ItemHandler[Any]
    fresh_proof: FreshProofCheck | None = None
    max_body_bytes: int = SIGN_IN_MAX_BODY_BYTES
    unsupported: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ContractName):
            raise ValueError(f"unknown contract: {self.contract!r}")
        if not STABLE_NAME_RE.fullmatch(self.stable_name):
            raise ValueError(f"invalid stable name: {self.stable_name!r}")
        if not isinstance(self.callers, frozenset) or any(
            not isinstance(c, CallerKind) for c in self.callers
        ):
            raise TypeError("OperationRoute.callers must be a frozenset of CallerKind")
        if not self.kinds or any(not isinstance(k, OperationKindSpec) for k in self.kinds):
            raise ValueError("OperationRoute.kinds must be a non-empty tuple of OperationKindSpec")
        seen_kinds = [k.kind for k in self.kinds]
        if len(seen_kinds) != len(set(seen_kinds)):
            raise ValueError(f"duplicate operation kind in {self.stable_name!r}")
        if unknown := self.unsupported - set(seen_kinds):
            raise ValueError(f"{self.stable_name!r} does not describe {min(unknown)!r}")
        if not (isinstance(self.result_type, type) and issubclass(self.result_type, BaseModel)):
            raise TypeError("OperationRoute.result_type must be a Pydantic BaseModel subclass")
        if not callable(self.submit_handler):
            raise TypeError("OperationRoute.submit_handler must be callable")
        if not callable(self.get_handler):
            raise TypeError("OperationRoute.get_handler must be callable")
        if self.fresh_proof is not None and not callable(self.fresh_proof):
            raise TypeError("OperationRoute.fresh_proof must be callable")
        if self.fresh_proof is None and any(k.fresh_proof for k in self.kinds):
            raise ValueError(f"{self.stable_name!r} has a kind needing fresh proof but no check")
        if type(self.max_body_bytes) is not int or self.max_body_bytes < 1:
            raise ValueError("OperationRoute.max_body_bytes must be a positive int")

    @property
    def submit_path(self) -> str:
        """Canonical `POST /v1/{contract}/operations` path."""
        return f"/v1/{self.contract.value}/operations"

    @property
    def get_path(self) -> str:
        """Canonical `GET /v1/{contract}/operations/{id}` path."""
        return f"/v1/{self.contract.value}/operations/{{id}}"


def http_status_for_operation(outcome: OperationOutcome) -> int:
    """Map an operation outcome to its HTTP status code: 503 for unavailable/uncertain, else 200."""
    if outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN):
        return 503
    return 200


def serialize_operation_answer(
    answer: OperationAnswer[Any],
    *,
    result_type: type[BaseModel],
    trace_id: str | None, outside: Mask | None = None,
) -> tuple[int, dict[str, Any]]:
    """Validate and serialize an operation answer into `(status, json_body)`; with `outside`, as an
    MCP client is told it."""
    result = None if answer.payload is None else result_type.model_validate(answer.payload)
    payload = None if result is None else (
        result.model_dump(mode="json") if outside is None else told(result, outside))
    envelope = OperationEnvelope[Any].model_validate(
        {
            "outcome": answer.outcome,
            "payload": payload,
            "when": answer.observed_at,
            "from": ReadSourcePayload(
                source=answer.source,
                complete=answer.complete,
                failed=list(answer.failed_sources),
            ),
            "scope": ScopePayload(kind=answer.scope.kind),
            "trace": trace_id,
        },
    )
    return (
        http_status_for_operation(answer.outcome),
        envelope.model_dump(mode="json", by_alias=True),
    )


def unavailable_operation_envelope(
    *,
    source: str,
    when: datetime,
    trace_id: str | None,
) -> dict[str, Any]:
    """Build a fail-closed unavailable answer when an operation handler raises."""
    envelope = OperationEnvelope[Any].model_validate(
        {
            "outcome": OperationOutcome.UNAVAILABLE,
            "payload": None,
            "when": when,
            "from": ReadSourcePayload(source=source, complete=False, failed=[source]),
            "scope": None,
            "trace": trace_id,
        },
    )
    return envelope.model_dump(mode="json", by_alias=True)


def validate_operation_routes(
    operations: Sequence[OperationRoute],
    *,
    seen_names: set[str],
    seen_paths: set[str],
) -> None:
    """Refuse duplicate stable names or paths; owners sharing a path must declare each kind once
    and give every request type an `id`."""
    for route in operations:
        if not isinstance(route, OperationRoute):
            raise TypeError("operations entries must be OperationRoute instances")
        if route.stable_name in seen_names:
            raise ValueError(f"duplicate route stable name: {route.stable_name!r}")
        seen_names.add(route.stable_name)
    for owners in owners_by_path(operations):
        if len(owners) > 1:
            kinds = [spec for owner in owners for spec in owner.kinds]
            if len({spec.kind for spec in kinds}) != len(kinds):
                raise ValueError(f"a kind is declared twice on {owners[0].submit_path!r}")
            if any("id" not in spec.request_type.model_fields for spec in kinds):
                raise ValueError(f"a request type on {owners[0].submit_path!r} has no id")
        for path in (owners[0].submit_path, owners[0].get_path):
            if path in seen_paths:
                raise ValueError(f"duplicate route path: {path!r}")
            seen_paths.add(path)


def owners_by_path(operations: Sequence[OperationRoute]) -> list[tuple[OperationRoute, ...]]:
    """The routes of each contract, in declaration order: one path, one or several owners."""
    grouped: dict[ContractName, list[OperationRoute]] = {}
    for route in operations:
        grouped.setdefault(route.contract, []).append(route)
    return [tuple(owners) for owners in grouped.values()]


def is_opened(spec: OperationKindSpec) -> bool:
    """Whether an MCP client may be granted the kind: it says so itself, and needs no fresh proof,
    which no client can give."""
    return spec.callers is not None and CallerKind.MCP in spec.callers and not spec.fresh_proof


def kind_callers_of(owners: Sequence[OperationRoute]) -> dict[str, frozenset[CallerKind]]:
    outside = frozenset({CallerKind.MCP})
    return {spec.kind: ((spec.callers if spec.callers is not None else owner.callers) - outside)
            | (outside if is_opened(spec) else frozenset())
            for owner in owners for spec in owner.kinds}


def opened_to_mcp(
    operations: Sequence[OperationRoute], granted: frozenset[str] | None = None,
) -> tuple[OperationRoute, ...]:
    """`operations` with the kinds alone that are opened to an MCP client and, when given, that its
    grant names. An owner without one is not there."""
    found = []
    for owner in operations:
        kinds = tuple(spec for spec in owner.kinds if is_opened(spec) and (
            granted is None or f"{owner.contract.value}.{spec.kind}" in granted))
        if kinds:
            found.append(replace(owner, kinds=kinds, unsupported=owner.unsupported & {
                spec.kind for spec in kinds}))
    return tuple(found)


def path_callers_of(owners: Sequence[OperationRoute]) -> frozenset[CallerKind]:
    return frozenset().union(*kind_callers_of(owners).values())


def _owners_of(owners: Sequence[OperationRoute], caller: Caller) -> list[OperationRoute]:
    """Owners with a kind of the caller's kind, registration aside: all that can hold its ids."""
    return [o for o in owners if caller.kind in path_callers_of((o,))]


def path_names(operations: Sequence[OperationRoute]) -> dict[ContractName, str]:
    """What each contract's operations are called, however few of them a document tells of."""
    return {owners[0].contract: path_name(owners) for owners in owners_by_path(operations)}


def path_name(owners: tuple[OperationRoute, ...]) -> str:
    return owners[0].stable_name if len(owners) == 1 else f"{owners[0].contract.value}_operations"


class _UnansweredError(Exception):
    """An owner of a shared path could not say whether it holds an identity."""


class IdentityLocks:
    """One identity at a time on a shared path, so two submissions of it are never both new. This
    process queues its own on a lock; with `holds` each also holds the identity, as a digest, where
    every process sees it. An entry nobody holds or waits on is dropped."""

    def __init__(self, holds: RoomHolds | None = None, *, wait: float = IDENTITY_WAIT_SECONDS):
        self.held: dict[str, tuple[asyncio.Lock, int]] = {}
        self._holds = holds
        self._wait = wait

    @asynccontextmanager
    async def hold(self, identity: tuple[str, ...]) -> AsyncIterator[None]:
        key = "operation:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        lock, users = self.held.get(key, (asyncio.Lock(), 0))
        self.held[key] = (lock, users + 1)
        try:
            async with lock, self._shared(key):
                yield
        finally:
            lock, users = self.held[key]
            if users == 1:
                del self.held[key]
            else:
                self.held[key] = (lock, users - 1)

    @asynccontextmanager
    async def _shared(self, key: str) -> AsyncIterator[None]:
        """Hold `key` until the owner answered; a peer's hold past the wait is unanswered."""
        if self._holds is None:
            yield
            return
        holder, deadline = uuid4().hex, monotonic() + self._wait
        taken: bool | None = None
        try:
            while True:
                taken = None
                if taken := await self._holds.take(key, holder):
                    break
                if monotonic() >= deadline:
                    raise _UnansweredError
                await asyncio.sleep(_RETRY_SECONDS)
            # Never renewed, so the one connection is free for the owner: an owner that has not
            # answered while the hold still runs is stopped, and the submission is unanswered.
            async with asyncio.timeout(self._holds.seconds * 3 / 4):
                yield
        finally:
            if taken is not False:
                try:
                    await asyncio.shield(self._holds.release(key, holder))
                except Exception as exc:  # noqa: BLE001 — the row expires on its own
                    log.warning("identity hold release failed (%s); it expires",
                                type(exc).__name__)


IDENTITY_LOCKS = web.AppKey("identity_locks", IdentityLocks)


async def _ask(owners: Sequence[OperationRoute], request: ReadRequest) -> list[Any]:
    reads = await asyncio.gather(*(o.get_handler(request) for o in owners), return_exceptions=True)
    for owner, read in zip(owners, reads, strict=True):
        answer = read.outcome if isinstance(read, Read) else type(read).__name__
        if answer not in (ReadOutcome.OK, ReadOutcome.NOTHING_FOUND):
            # An error by its name only: its text may hold the identity.
            log.error("operation owner did not answer: owner=%s answer=%s",
                      owner.stable_name, answer)
    return list(reads)


def _holds(read: Any) -> bool:
    return isinstance(read, Read) and read.outcome is ReadOutcome.OK


async def _submit_to_owner(
    owner: OperationRoute, others: Sequence[OperationRoute], request: OperationRequest,
) -> OperationAnswer[Any]:
    """Send to the kind's owner once every other owner says it does not hold the identity."""
    reads = await _ask(others, ReadRequest(caller=request.caller, item_id=str(request.payload.id)))
    held = next((read for read in reads if _holds(read)), None)
    if held is not None:  # the same identity with a different effect: not a result of this kind
        return OperationAnswer(outcome=OperationOutcome.REJECTED, payload=None,
                               observed_at=held.observed_at, source=held.source, scope=held.scope)
    if not all(isinstance(r, Read) and r.outcome is ReadOutcome.NOTHING_FOUND for r in reads):
        raise _UnansweredError
    return await owner.submit_handler(request)


async def _read_back(
    owners: tuple[OperationRoute, ...], request: ReadRequest,
) -> tuple[Read[Any], type[BaseModel]]:
    """The owner that holds the identity answers; nothing found only when every owner answered."""
    if len(owners) == 1:
        return await owners[0].get_handler(request), owners[0].result_type
    reads = await _ask(owners, request)
    for owner, read in zip(owners, reads, strict=True):
        if _holds(read):
            return read, owner.result_type
    if all(isinstance(r, Read) and r.outcome is ReadOutcome.NOTHING_FOUND for r in reads):
        return reads[0], owners[0].result_type
    raise _UnansweredError


def operation_callers_for_path(
    path: str, operations: Sequence[OperationRoute],
) -> frozenset[CallerKind] | None:
    """Return allowed caller kinds for an operation submit or read-back path, or None."""
    for owners in owners_by_path(operations):
        submit_path = owners[0].submit_path
        if path == submit_path:
            return path_callers_of(owners)
        if path.startswith(submit_path + "/"):
            rest = path[len(submit_path) + 1 :]
            if rest and "/" not in rest:
                return path_callers_of(owners)
    return None


def _build_union_adapter(kinds: tuple[OperationKindSpec, ...]) -> TypeAdapter[Any]:
    if len(kinds) == 1:
        return TypeAdapter(kinds[0].request_type)
    union_type: Any = kinds[0].request_type
    for spec in kinds[1:]:
        union_type = union_type | spec.request_type
    return TypeAdapter(Annotated[union_type, Field(discriminator="kind")])


def _make_submit_view(
    owners: tuple[OperationRoute, ...],
    *,
    portal_origin: str | None,
    record_operation: RecordOperation | None,
    trace_id: TraceIdFn,
    locks: IdentityLocks,
    session_cookie: str | None,
    mask: Mask,
    record_use: RecordUse | None,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    route = owners[0]
    adapter = _build_union_adapter(tuple(spec for owner in owners for spec in owner.kinds))
    owner_of = {spec.kind: owner for owner in owners for spec in owner.kinds}
    kind_callers, path_callers = kind_callers_of(owners), path_callers_of(owners)
    needs_fresh_proof = {
        spec.kind: spec.refused_first for o in owners for spec in o.kinds if spec.fresh_proof}
    name = path_name(owners)
    body_limit = max(owner.max_body_bytes for owner in owners)

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in path_callers:
            return web.json_response({"error": "not_found"}, status=404)
        if (refused := refused_sender(request, caller, portal_origin)) is not None:
            return refused
        if request.query:
            return web.json_response({"error": "bad_request"}, status=400)
        raw = await read_bounded_body(request, limit=body_limit)
        if raw is None:
            return web.json_response({"error": "payload_too_large"}, status=413)
        try:
            payload = adapter.validate_json(raw)
        except ValidationError:
            return web.json_response({"error": "bad_request"}, status=400)

        kind: str = payload.kind
        allowed = caller.may_submit(route.contract, kind)
        # A kind that an MCP client's grant does not name is not in the contract it is given.
        if caller.kind not in kind_callers[kind] or (
                not allowed and (caller.outside or caller.service is not None)):
            return web.json_response({"error": "not_found"}, status=404)
        if not allowed:  # the person approved this client for other kinds
            return web.json_response({"error": "forbidden"}, status=403)
        owner = owner_of[kind]
        op_request = OperationRequest(caller=caller, payload=payload)
        signed_out = False
        try:
            settled = None if kind not in owner.unsupported else OperationAnswer[Any](
                outcome=OperationOutcome.UNSUPPORTED, payload=None, observed_at=datetime.now(UTC),
                source=name, scope=Scope(kind=ScopeKind.INSTALLATION))
            if settled is None and kind in needs_fresh_proof and owner.fresh_proof is not None:
                ask_first = needs_fresh_proof[kind]
                settled = None if ask_first is None else await ask_first(op_request)
                missing = None if settled is not None else await owner.fresh_proof(caller)
                if missing is not None:
                    if record_operation is not None:
                        record_operation(route.contract.value, kind, OperationOutcome.DENIED.value)
                    return web.json_response(missing.refusal(), status=403)
            if settled is not None:
                answer = settled
            elif len(owners) == 1:
                answer = await owner.submit_handler(op_request)
            else:
                identity = (route.contract.value, *caller.actor, str(payload.id))
                async with locks.hold(identity):
                    others = [o for o in _owners_of(owners, caller) if o is not owner]
                    answer = await _submit_to_owner(owner, others, op_request)
            status, body = serialize_operation_answer(
                answer, result_type=owner.result_type, trace_id=trace_id(),
                outside=mask if caller.outside else None,
            )
            outcome, signed_out = answer.outcome, answer.ended_own_session
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error(
                "api operation failed: contract=%s kind=%s error=%s",
                route.contract.value,
                kind,
                type(exc).__name__,
            )
            outcome = OperationOutcome.UNAVAILABLE
            status = 503
            body = unavailable_operation_envelope(
                source=name,
                when=datetime.now(UTC),
                trace_id=trace_id(),
            )
        if record_operation is not None:
            record_operation(route.contract.value, kind, outcome.value)
        if caller.outside and record_use is not None:
            record_use(caller, f"{route.contract.value}.{kind}", outcome)
        response = web.json_response(body, status=status)
        if signed_out and session_cookie is not None and request.get(COOKIE_AUTH_KEY, False):
            # A browser ignores this for a `__Host-` name unless it is Secure and on `/`.
            response.del_cookie(
                session_cookie, path="/", secure=True, httponly=True, samesite="Lax")
        return response

    return _handle


def id_type(owners: Sequence[OperationRoute]) -> TypeAdapter[Any]:
    """The ids a path's operations may have, as the types of its kinds say."""
    said: list[Any] = []
    for field in (spec.request_type.model_fields["id"] for o in owners for spec in o.kinds):
        kind = Annotated[field.annotation, *field.metadata] if field.metadata else field.annotation
        if kind not in said:
            said.append(kind)
    either: Any = Union[tuple(said)]  # noqa: UP007
    return TypeAdapter(either)


def _make_get_view(
    owners: tuple[OperationRoute, ...],
    *,
    record_read: RecordReadFn,
    trace_id: TraceIdFn,
    mask: Mask,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    route, path_callers, ids = owners[0], path_callers_of(owners), id_type(owners)
    kind_callers = kind_callers_of(owners)

    def _is_told(caller: Caller, kind: str) -> bool:
        """Whether an MCP client may read back this kind: the same it may submit."""
        return caller.kind in kind_callers.get(kind, ()) and caller.may_submit(route.contract, kind)

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in path_callers:
            return web.json_response({"error": "not_found"}, status=404)
        if request.query:
            return web.json_response({"error": "bad_request"}, status=400)
        try:
            item_id = str(ids.validate_python(request.match_info["id"]))
        except ValidationError:
            return web.json_response({"error": "bad_request"}, status=400)
        read_request = ReadRequest(caller=caller, item_id=item_id)
        try:
            read, result_type = await _read_back(tuple(_owners_of(owners, caller)), read_request)
            if caller.outside and read.payload is not None and not _is_told(
                    caller, read.payload.kind):
                read = replace(read, outcome=ReadOutcome.NOTHING_FOUND, payload=None,
                               complete=True, failed_sources=())
            status, body = serialize_item_read(read, item_type=result_type, trace_id=trace_id(),
                                               outside=mask if caller.outside else None)
            outcome = read.outcome
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error(
                "api operation read failed: contract=%s error=%s",
                route.contract.value,
                type(exc).__name__,
            )
            outcome = ReadOutcome.UNAVAILABLE
            status = 503
            body = unavailable_envelope(
                source=path_name(owners),
                when=datetime.now(UTC),
                trace_id=trace_id(),
            )
        record_read(route.contract.value, "operations", outcome.value)
        return web.json_response(body, status=status)

    return _handle


def register_operation_routes(
    app: web.Application,
    operations: Sequence[OperationRoute],
    *,
    portal_origin: str | None,
    record_read: RecordReadFn,
    record_operation: RecordOperation | None,
    trace_id: TraceIdFn,
    mask: Mask,
    identities: RoomHolds | None = None,
    session_cookie: str | None = None,
    record_use: RecordUse | None = None,
) -> None:
    """Register `POST /v1/{contract}/operations` and `GET /v1/{contract}/operations/{id}`;
    `identities` holds a shared path's identities where every process serving it sees them."""
    app[IDENTITY_LOCKS] = locks = IdentityLocks(identities)
    for owners in owners_by_path(operations):
        app.router.add_post(
            owners[0].submit_path,
            _make_submit_view(
                owners,
                portal_origin=portal_origin,
                record_operation=record_operation,
                trace_id=trace_id,
                locks=locks,
                session_cookie=session_cookie,
                mask=mask,
                record_use=record_use,
            ),
        )
        app.router.add_get(
            owners[0].get_path,
            _make_get_view(owners, record_read=record_read, trace_id=trace_id, mask=mask),
        )
