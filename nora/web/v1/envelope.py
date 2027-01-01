"""Wire envelope models and serialization for Nora's v1 API reads."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import Page, Read, ReadOutcome, ScopeKind

from .outside import Mask, open_to_mcp, told

ItemT = TypeVar("ItemT", bound=BaseModel)
PayloadT = TypeVar("PayloadT")

SCHEMA_REF_TEMPLATE = "#/components/schemas/{model}"
UNIDENTIFIED_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"error": {"type": "string"}},
    "required": ["error"],
}
UNAUTHORIZED_RESPONSE: dict[str, Any] = {
    "description": "No known caller.",
    "content": {"application/json": {"schema": UNIDENTIFIED_SCHEMA}},
}


def register_schema_defs(schemas: dict[str, Any], raw: dict[str, Any]) -> None:
    """Merge a Pydantic JSON schema's `$defs` into `schemas`; refuse conflicting definitions."""
    defs = raw.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            if schemas.setdefault(def_name, def_schema) != def_schema:
                raise ValueError(f"two different contract types are named {def_name!r}")


def register_envelope_schema(
    schemas: dict[str, Any],
    name: str,
    model: type[BaseModel],
) -> dict[str, str]:
    """Add a model and its `$defs` to the components; refuse two types under one name."""
    raw = model.model_json_schema(by_alias=True, ref_template=SCHEMA_REF_TEMPLATE)
    register_schema_defs(schemas, raw)
    schemas[name] = raw
    return {"$ref": f"#/components/schemas/{name}"}


@open_to_mcp("source", "complete", "failed")
class ReadSourcePayload(BaseModel):
    """Wire representation of the read's `from` provenance block."""

    source: str
    complete: bool
    failed: list[str] = Field(default_factory=list)


@open_to_mcp("kind")
class ScopePayload(BaseModel):
    """Wire representation of the read's `scope` block."""

    kind: ScopeKind


@open_to_mcp("items", "order", "next_cursor", "complete")
class PagePayload(BaseModel, Generic[ItemT]):
    """Wire representation of a paged collection payload."""

    items: list[ItemT]
    order: str
    next_cursor: str | None = None
    complete: bool = Field(
        description="False only when something is missing that following next_cursor will "
        "not bring; a page followed by a cursor with nothing else missing is complete.",
    )


@open_to_mcp("since", "until")
class CoversPayload(BaseModel):
    """The time a list speaks for; nothing is said of what lies outside it."""

    since: datetime
    until: datetime


@open_to_mcp("covers")
class CoveredPagePayload(PagePayload[ItemT], Generic[ItemT]):
    """A page about a stretch of time: what is not listed inside `covers` did not happen there."""

    covers: CoversPayload


@open_to_mcp("limits")
class FoundPagePayload(PagePayload[ItemT], Generic[ItemT]):
    """What a query found, and where it stopped though there may be more."""

    limits: list[str] = Field(description="The bounds it stopped at; empty when it met none.")


@open_to_mcp("outcome", "payload", "when", "source_info", "scope", "trace")
class ReadEnvelope(BaseModel, Generic[PayloadT]):
    """Six-part wire answer shared by every v1 read route."""

    model_config = ConfigDict(populate_by_name=True)

    outcome: ReadOutcome
    payload: PayloadT | None = None
    when: datetime
    source_info: ReadSourcePayload = Field(alias="from")
    scope: ScopePayload | None = None
    trace: str | None = None


def http_status_for(outcome: ReadOutcome) -> int:
    """Map a three-state read outcome to its HTTP status code."""
    return 503 if outcome is ReadOutcome.UNAVAILABLE else 200


def serialize_read_envelope(
    read: Read[Any],
    *,
    payload: Any,
    trace_id: str | None,
) -> dict[str, Any]:
    """Serialize a `Read`'s six-part envelope around an already-serialized payload."""
    envelope = ReadEnvelope[Any].model_validate(
        {
            "outcome": read.outcome,
            "payload": payload,
            "when": read.observed_at,
            "from": ReadSourcePayload(
                source=read.source,
                complete=read.complete,
                failed=list(read.failed_sources),
            ),
            "scope": ScopePayload(kind=read.scope.kind),
            "trace": trace_id,
        },
    )
    return envelope.model_dump(mode="json", by_alias=True)


def _said(payload: BaseModel, outside: Mask | None) -> dict[str, Any]:
    said: dict[str, Any] = (
        payload.model_dump(mode="json") if outside is None else told(payload, outside))
    return said


def serialize_list_read(
    read: Read[Page[ItemT]],
    *,
    item_type: type[ItemT],
    trace_id: str | None, outside: Mask | None = None,
) -> tuple[int, dict[str, Any]]:
    """Validate and serialize a collection read into `(status, json_body)`; with `outside`, as an
    MCP client is told it."""
    payload: dict[str, Any] | None = None
    if read.payload is not None:
        items = [item_type.model_validate(item) for item in read.payload.items]
        page_model: Any = PagePayload[item_type]  # type: ignore[valid-type]
        extra: dict[str, Any] = {}
        if read.payload.covers is not None:
            page_model = CoveredPagePayload[item_type]  # type: ignore[valid-type]
            since, until = read.payload.covers
            extra = {"covers": CoversPayload(since=since, until=until)}
        elif read.payload.limits is not None:
            page_model = FoundPagePayload[item_type]  # type: ignore[valid-type]
            extra = {"limits": list(read.payload.limits)}
        payload = _said(page_model(
            items=items,
            order=read.payload.order,
            next_cursor=read.payload.next_cursor,
            complete=read.payload.complete,
            **extra,
        ), outside)
    return http_status_for(read.outcome), serialize_read_envelope(
        read, payload=payload, trace_id=trace_id,
    )


def serialize_item_read(
    read: Read[ItemT],
    *,
    item_type: type[ItemT],
    trace_id: str | None, outside: Mask | None = None,
) -> tuple[int, dict[str, Any]]:
    """Validate and serialize a one-item read into `(status, json_body)`; with `outside`, as an
    MCP client is told it."""
    payload = (
        _said(item_type.model_validate(read.payload), outside)
        if read.payload is not None
        else None
    )
    return http_status_for(read.outcome), serialize_read_envelope(
        read, payload=payload, trace_id=trace_id,
    )


def unavailable_envelope(
    *,
    source: str,
    when: datetime,
    trace_id: str | None,
) -> dict[str, Any]:
    """Build a fail-closed unavailable answer when a read handler raises."""
    envelope = ReadEnvelope[Any].model_validate(
        {
            "outcome": ReadOutcome.UNAVAILABLE,
            "payload": None,
            "when": when,
            "from": ReadSourcePayload(source=source, complete=False, failed=[source]),
            "scope": None,
            "trace": trace_id,
        },
    )
    return envelope.model_dump(mode="json", by_alias=True)
