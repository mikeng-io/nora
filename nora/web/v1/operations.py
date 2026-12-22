"""Operation route declarations, HTTP handlers, envelopes and OpenAPI entries for v1 API."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Generic, TypeVar

from aiohttp import web
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from nora.domain.api import (
    OPERATION_OUTCOMES,
    READ_OUTCOMES,
    Caller,
    CallerKind,
    ContractName,
    FreshProofStep,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    ReadOutcome,
    ReadRequest,
)

from .body import CALLER_KEY, COOKIE_AUTH_KEY, read_bounded_body
from .envelope import (
    ReadEnvelope,
    ReadSourcePayload,
    ScopePayload,
    serialize_item_read,
    unavailable_envelope,
)
from .routes import STABLE_NAME_RE, ItemHandler

log = logging.getLogger("nora.web.v1.operations")

PayloadT = TypeVar("PayloadT")

_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PERSON_HEADER = "Nora-Person"
_PERSON_PARAMETER: dict[str, Any] = {
    "name": _PERSON_HEADER,
    "in": "header",
    "required": False,
    "description": (
        "The person the client acts for. The operation is refused when somebody else is "
        "signed in. It never sets the actor."
    ),
    "schema": {"type": "string"},
}
_REF_TEMPLATE = "#/components/schemas/{model}"
_UNIDENTIFIED: dict[str, Any] = {
    "type": "object",
    "properties": {"error": {"type": "string"}},
    "required": ["error"],
}
_UNAUTHORIZED: dict[str, Any] = {
    "description": "No known caller.",
    "content": {"application/json": {"schema": _UNIDENTIFIED}},
}
_REFUSED: dict[str, Any] = {
    "type": "object",
    "properties": {
        "error": {
            "type": "string", "enum": ["forbidden", "different_person", "fresh_proof_required"],
        },
        "step": {"type": "string", "enum": [step.value for step in FreshProofStep]},
    },
    "required": ["error"],
}

OperationHandler = Callable[[OperationRequest], Awaitable[OperationAnswer[Any]]]
FreshProofCheck = Callable[[Caller], Awaitable[FreshProofStep | None]]
"""`None` when the caller holds fresh proof, else the step to take; raises when unreadable."""
RecordOperation = Callable[[str, str, str], None]
RecordReadFn = Callable[[str, str, str], None]
TraceIdFn = Callable[[], str | None]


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
    """One closed operation kind and its strict Pydantic request model. Without a recent proof,
    a `fresh_proof` kind is refused with 403 `fresh_proof_required` and the `step` to take:
    `second_factor` (the person's configured second factor or passkey) or `sign_in`."""

    kind: str
    request_type: type[BaseModel]
    fresh_proof: bool = False

    def __post_init__(self) -> None:
        if not _KIND_RE.fullmatch(self.kind):
            raise ValueError(f"invalid operation kind: {self.kind!r}")
        if not (isinstance(self.request_type, type) and issubclass(self.request_type, BaseModel)):
            raise TypeError("OperationKindSpec.request_type must be a Pydantic BaseModel subclass")


@dataclass(frozen=True)
class OperationRoute:
    """Declared operation submit and read-back routes for one contract."""

    contract: ContractName
    stable_name: str
    callers: frozenset[CallerKind]
    kinds: tuple[OperationKindSpec, ...]
    result_type: type[BaseModel]
    submit_handler: OperationHandler
    get_handler: ItemHandler[Any]
    fresh_proof: FreshProofCheck | None = None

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
    trace_id: str | None,
) -> tuple[int, dict[str, Any]]:
    """Validate and serialize an operation answer into `(status, json_body)`."""
    payload = (
        result_type.model_validate(answer.payload).model_dump(mode="json")
        if answer.payload is not None
        else None
    )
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
    """Refuse duplicate stable names or paths across declared operation routes."""
    for route in operations:
        if not isinstance(route, OperationRoute):
            raise TypeError("operations entries must be OperationRoute instances")
        if route.stable_name in seen_names:
            raise ValueError(f"duplicate route stable name: {route.stable_name!r}")
        seen_names.add(route.stable_name)
        for path in (route.submit_path, route.get_path):
            if path in seen_paths:
                raise ValueError(f"duplicate route path: {path!r}")
            seen_paths.add(path)


def operation_callers_for_path(
    path: str, operations: Sequence[OperationRoute],
) -> frozenset[CallerKind] | None:
    """Return allowed caller kinds for an operation submit or read-back path, or None."""
    for route in operations:
        if path == route.submit_path:
            return route.callers
        if path.startswith(route.submit_path + "/"):
            rest = path[len(route.submit_path) + 1 :]
            if rest and "/" not in rest:
                return route.callers
    return None


def _build_union_adapter(kinds: tuple[OperationKindSpec, ...]) -> TypeAdapter[Any]:
    if len(kinds) == 1:
        return TypeAdapter(kinds[0].request_type)
    union_type: Any = kinds[0].request_type
    for spec in kinds[1:]:
        union_type = union_type | spec.request_type
    return TypeAdapter(Annotated[union_type, Field(discriminator="kind")])


def _make_submit_view(
    route: OperationRoute,
    *,
    portal_origin: str | None,
    record_operation: RecordOperation | None,
    trace_id: TraceIdFn,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    adapter = _build_union_adapter(route.kinds)
    needs_fresh_proof = frozenset(spec.kind for spec in route.kinds if spec.fresh_proof)

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in route.callers:
            return web.json_response({"error": "not_found"}, status=404)
        if request.get(COOKIE_AUTH_KEY, False):
            origins = request.headers.getall("Origin", [])
            if portal_origin is None or len(origins) != 1 or origins[0] != portal_origin:
                return web.json_response({"error": "forbidden"}, status=403)
        if any(named != caller.person_id for named in request.headers.getall(_PERSON_HEADER, [])):
            return web.json_response({"error": "different_person"}, status=403)
        if request.query:
            return web.json_response({"error": "bad_request"}, status=400)
        raw = await read_bounded_body(request)
        if raw is None:
            return web.json_response({"error": "payload_too_large"}, status=413)
        try:
            payload = adapter.validate_json(raw)
        except ValidationError:
            return web.json_response({"error": "bad_request"}, status=400)

        kind: str = payload.kind
        op_request = OperationRequest(caller=caller, payload=payload)
        try:
            if kind in needs_fresh_proof and route.fresh_proof is not None:
                step = await route.fresh_proof(caller)
                if step is not None:
                    if record_operation is not None:
                        record_operation(route.contract.value, kind, OperationOutcome.DENIED.value)
                    return web.json_response(
                        {"error": "fresh_proof_required", "step": step.value}, status=403)
            answer = await route.submit_handler(op_request)
            status, body = serialize_operation_answer(
                answer, result_type=route.result_type, trace_id=trace_id(),
            )
            outcome = answer.outcome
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
                source=route.stable_name,
                when=datetime.now(UTC),
                trace_id=trace_id(),
            )
        if record_operation is not None:
            record_operation(route.contract.value, kind, outcome.value)
        return web.json_response(body, status=status)

    return _handle


def _make_get_view(
    route: OperationRoute,
    *,
    record_read: RecordReadFn,
    trace_id: TraceIdFn,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in route.callers:
            return web.json_response({"error": "not_found"}, status=404)
        if request.query:
            return web.json_response({"error": "bad_request"}, status=400)
        item_id = request.match_info["id"]
        if not item_id.strip():
            return web.json_response({"error": "not_found"}, status=404)
        read_request = ReadRequest(caller=caller, item_id=item_id)
        try:
            read = await route.get_handler(read_request)
            status, body = serialize_item_read(
                read, item_type=route.result_type, trace_id=trace_id(),
            )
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
                source=route.stable_name,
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
) -> None:
    """Register `POST /v1/{contract}/operations` and `GET /v1/{contract}/operations/{id}`."""
    for route in operations:
        app.router.add_post(
            route.submit_path,
            _make_submit_view(
                route,
                portal_origin=portal_origin,
                record_operation=record_operation,
                trace_id=trace_id,
            ),
        )
        app.router.add_get(
            route.get_path,
            _make_get_view(route, record_read=record_read, trace_id=trace_id),
        )


def _register_schema(
    schemas: dict[str, Any], name: str, model: type[BaseModel],
) -> dict[str, str]:
    raw = model.model_json_schema(by_alias=True, ref_template=_REF_TEMPLATE)
    defs = raw.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            if schemas.setdefault(def_name, def_schema) != def_schema:
                raise ValueError(f"two different contract types are named {def_name!r}")
    schemas[name] = raw
    return {"$ref": f"#/components/schemas/{name}"}


def add_operation_paths(
    paths: dict[str, Any],
    schemas: dict[str, Any],
    operations: Sequence[OperationRoute],
) -> None:
    """Add OpenAPI 3.1 entries for declared operation submit and read-back routes."""
    for route in operations:
        callers = sorted(c.value for c in route.callers)
        kind_refs: list[dict[str, str]] = []
        mapping: dict[str, str] = {}
        for spec in route.kinds:
            ref = _register_schema(schemas, f"{route.stable_name}.{spec.kind}", spec.request_type)
            kind_refs.append(ref)
            mapping[spec.kind] = ref["$ref"]
        body_schema: dict[str, Any] = (
            kind_refs[0]
            if len(kind_refs) == 1
            else {
                "oneOf": kind_refs,
                "discriminator": {"propertyName": "kind", "mapping": mapping},
            }
        )
        result_type: Any = route.result_type
        submit_model: Any = OperationEnvelope[result_type]
        submit_ref = _register_schema(schemas, f"{route.stable_name}.result", submit_model)
        read_model: Any = ReadEnvelope[result_type]
        read_ref = _register_schema(schemas, f"{route.stable_name}.record", read_model)
        paths[route.submit_path] = {
            "post": {
                "operationId": f"submit_{route.stable_name}",
                "x-nora-contract": route.contract.value,
                "x-nora-name": route.stable_name,
                "x-nora-callers": callers,
                "x-nora-kind": "operation",
                "x-nora-operation-kinds": [k.kind for k in route.kinds],
                "x-nora-fresh-proof": [k.kind for k in route.kinds if k.fresh_proof],
                "x-nora-outcomes": list(OPERATION_OUTCOMES),
                "parameters": [_PERSON_PARAMETER],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": body_schema}},
                },
                "responses": {
                    "200": {
                        "description": "Operation ended in a final outcome.",
                        "content": {"application/json": {"schema": submit_ref}},
                    },
                    "400": {
                        "description": "Malformed operation request.",
                        "content": {"application/json": {"schema": _UNIDENTIFIED}},
                    },
                    "401": _UNAUTHORIZED,
                    "403": {
                        "description": (
                            "Request origin refused for a browser session; `different_person` when "
                            "`Nora-Person` names somebody else; or a kind needing fresh proof "
                            "without it: `step` names the one to take."
                        ),
                        "content": {"application/json": {"schema": _REFUSED}},
                    },
                    "413": {
                        "description": "Request body too large.",
                        "content": {"application/json": {"schema": _UNIDENTIFIED}},
                    },
                    "503": {
                        "description": "Unavailable or uncertain.",
                        "content": {
                            "application/json": {
                                "schema": {"anyOf": [submit_ref, _UNIDENTIFIED]},
                            },
                        },
                    },
                },
            },
        }
        paths[route.get_path] = {
            "get": {
                "operationId": f"get_{route.stable_name}",
                "x-nora-contract": route.contract.value,
                "x-nora-collection": "operations",
                "x-nora-name": route.stable_name,
                "x-nora-callers": callers,
                "x-nora-kind": "operation_record",
                "x-nora-outcomes": list(READ_OUTCOMES),
                "parameters": [
                    {
                        "name": "id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string", "format": "uuid"},
                    },
                ],
                "responses": {
                    "200": {
                        "description": "Read completed (outcome is ok or nothing_found).",
                        "content": {"application/json": {"schema": read_ref}},
                    },
                    "400": {
                        "description": "Malformed request.",
                        "content": {"application/json": {"schema": _UNIDENTIFIED}},
                    },
                    "401": _UNAUTHORIZED,
                    "503": {
                        "description": "Unavailable.",
                        "content": {
                            "application/json": {
                                "schema": {"anyOf": [read_ref, _UNIDENTIFIED]},
                            },
                        },
                    },
                },
            },
        }
