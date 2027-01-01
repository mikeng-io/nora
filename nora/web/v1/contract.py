"""OpenAPI 3.1 contract document generated once at startup from declared routes."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace
from typing import Any

from pydantic import BaseModel

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    READ_OUTCOMES,
    CallerKind,
    ContractName,
)

from .blobs import BlobRoute, add_blob_paths
from .changes_route import ChangesRoute, add_changes_path
from .description import ABOUT_OUTSIDE, SESSION_SCHEME, describe_door, way_in_outside, ways_in
from .envelope import (
    SCHEMA_REF_TEMPLATE as _REF_TEMPLATE,
)
from .envelope import (
    UNAUTHORIZED_RESPONSE as _UNAUTHORIZED,
)
from .envelope import (
    UNIDENTIFIED_SCHEMA as _UNIDENTIFIED,
)
from .envelope import (
    CoveredPagePayload,
    FoundPagePayload,
    PagePayload,
    ReadEnvelope,
)
from .envelope import (
    register_envelope_schema as _register_envelope_schema,
)
from .envelope import (
    register_schema_defs as _register_defs,
)
from .line_route import LineRoute, add_line_path
from .operation_paths import add_operation_paths, close_operation_kind_names
from .operations import OperationRoute, opened_to_mcp, path_names
from .outside import OPENED, only_what_is_opened
from .reports import ReportRoute, add_report_paths
from .responses import FRESH_PROOF_PROPERTIES
from .routes import CONTRACT_PATH, CollectionRoute, SignInStep, SubCollectionRoute

_STEP_REFUSED: dict[str, Any] = {
    "type": "object",
    "properties": {
        "error": {
            "type": "string", "enum": ["forbidden", "refused", "fresh_proof_required"],
        },
        **FRESH_PROOF_PROPERTIES,
    },
    "required": ["error"],
}

_THIS_DOCUMENT: dict[str, Any] = {
    "get": {
        "operationId": "get_contract",
        "summary": "Read this document: the routes of this door's contracts.",
        "responses": {
            "200": {
                "description": "OpenAPI 3.1 contract document.",
                "content": {"application/json": {"schema": {"type": "object"}}},
            },
            "401": _UNAUTHORIZED,
            "503": {
                "description": "The check of who is calling could not be made.",
                "content": {"application/json": {"schema": _UNIDENTIFIED}},
            },
        },
    },
}


def _opened(callers: Collection[CallerKind]) -> dict[str, Any]:
    return {OPENED: True} if CallerKind.MCP in callers else {}


def _query_parameters(
    schemas: dict[str, Any],
    *,
    query_type: type[BaseModel] | None,
    paged: bool,
    max_limit: int = MAX_PAGE_LIMIT,
    callers: Collection[CallerKind] = (),
) -> list[dict[str, Any]]:
    """Build OpenAPI query parameter entries from a declared query model and paging settings."""
    opened = _opened(callers)
    params: list[dict[str, Any]] = []
    if query_type is not None:
        raw = query_type.model_json_schema(by_alias=True, ref_template=_REF_TEMPLATE)
        _register_defs(schemas, raw)
        required_fields = set(raw.get("required", ()))
        for prop_name, prop_schema in raw.get("properties", {}).items():
            params.append(
                {
                    "name": prop_name,
                    "in": "query",
                    "required": prop_name in required_fields,
                    "schema": prop_schema,
                },
            )
    if paged:
        params.append(
            {
                "name": "cursor",
                "in": "query",
                "required": False,
                "schema": {"type": "string", **opened},
            },
        )
        params.append(
            {
                "name": "limit",
                "in": "query",
                "required": False,
                "schema": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": max_limit,
                    "default": DEFAULT_PAGE_LIMIT,
                    **opened,
                },
            },
        )
    return params


def _register_query_body_schema(
    schemas: dict[str, Any],
    route: CollectionRoute[Any],
) -> dict[str, str]:
    """Register the `POST /v1/{contract}/queries` body schema for one queryable collection."""
    body_type = route.query_body_type
    if body_type is None:
        raise ValueError(f"route {route.stable_name!r} has no query_body_type")
    raw = body_type.model_json_schema(by_alias=True, ref_template=_REF_TEMPLATE)
    _register_defs(schemas, raw)
    opened = _opened(route.callers)
    properties: dict[str, Any] = {
        "collection": {"type": "string", "const": route.collection, **opened},
        **raw.get("properties", {}),
    }
    required = ["collection", *[f for f in raw.get("required", ()) if f != "collection"]]
    if route.paged:
        properties["cursor"] = {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            **opened,
        }
        properties["limit"] = {
            "type": "integer",
            "minimum": 1,
            "maximum": route.max_limit,
            "default": DEFAULT_PAGE_LIMIT,
            **opened,
        }
    schema_name = f"{route.stable_name}.query"
    schemas[schema_name] = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    return {"$ref": f"#/components/schemas/{schema_name}"}


def _read_responses(
    schema_ref: dict[str, Any],
    *,
    include_payload_too_large: bool = False,
) -> dict[str, Any]:
    """Build the standard 200, 400, 401 and 503 response entries for a read operation."""
    content = {"application/json": {"schema": schema_ref}}
    responses: dict[str, Any] = {
        "200": {
            "description": "Read completed (outcome is ok or nothing_found).",
            "content": content,
        },
        "400": {
            "description": "Malformed or unknown query parameters or cursor.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        },
        "503": {
            "description": "Unavailable: the read, or the check of who is calling.",
            "content": {
                "application/json": {"schema": {"anyOf": [schema_ref, _UNIDENTIFIED]}},
            },
        },
        "401": _UNAUTHORIZED,
    }
    if include_payload_too_large:
        responses["413"] = {
            "description": "Request body too large.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        }
    return responses


def _sign_in_responses(
    step: SignInStep[Any, Any],
    schema_ref: dict[str, str],
) -> dict[str, Any]:
    """Build the OpenAPI responses for one sign-in step."""
    success_entry: dict[str, Any] = {
        "description": "Sign-in step completed.",
        "content": {"application/json": {"schema": schema_ref}},
    }
    if step.sets_session_cookie:
        success_entry["headers"] = {
            "Set-Cookie": {
                "description": "HttpOnly Secure session cookie.",
                "schema": {"type": "string"},
            },
        }
    responses: dict[str, Any] = {
        str(step.success_status): success_entry,
        "400": {
            "description": "Malformed request body.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        },
        "403": {
            "description": "`refused` whatever did not fit; `forbidden` where an origin is named, "
            "as by a page." if step.from_server else
            "`refused` what the device made, and it may be tried again; `forbidden` another origin."
            if step.one_first else "Request origin refused.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        } if not step.needs_session else {
            "description": "The origin or what was shown was refused, or fresh proof is "
            "missing and `steps` names each that would do.",
            "content": {"application/json": {"schema": _STEP_REFUSED}},
        },
        "413": {
            "description": "Request body too large.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        },
        "503": {
            "description": "Sign-in step unavailable.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        },
    }
    if step.success_status == 200 and not step.from_server:
        responses["401"] = _UNAUTHORIZED
    if step.one_first:
        responses["409"] = {
            "description": "Somebody else was first, and nothing was changed.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
        }
    return responses


def _add_sign_in_paths(
    paths: dict[str, Any], schemas: dict[str, Any], sign_in_steps: Sequence[SignInStep[Any, Any]],
) -> None:
    for step in sign_in_steps:
        req_ref = _register_envelope_schema(
            schemas, f"sign_in.{step.step.value}.request", step.request_type,
        )
        resp_ref = _register_envelope_schema(
            schemas, f"sign_in.{step.step.value}.response", step.response_type,
        )
        paths[step.path] = {
            "post": {
                "operationId": f"sign_in_{step.step.value}",
                "summary": step.summary,
                # Nobody is known yet, unless the step is of a person already signed in.
                "security": [{SESSION_SCHEME: []}] if step.needs_session else [],
                "x-nora-kind": "sign_in_step",
                "x-nora-step": step.step.value,
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": req_ref}},
                },
                "responses": _sign_in_responses(step, resp_ref),
            },
        }


def _add_sub_collection_paths(
    paths: dict[str, Any],
    schemas: dict[str, Any],
    route: CollectionRoute[Any],
    sub: SubCollectionRoute[Any],
) -> None:
    callers = sorted(caller.value for caller in route.sub_callers)
    sub_list_path = route.sub_list_path
    if sub_list_path is None:
        return
    sub_item_type: Any = sub.item_type
    page: Any = CoveredPagePayload if sub.covers else PagePayload
    sub_list_model: Any = ReadEnvelope[page[sub_item_type]]
    sub_list_ref = _register_envelope_schema(schemas, f"{sub.stable_name}.list", sub_list_model)
    list_params: list[dict[str, Any]] = [
        {
            "name": "id",
            "in": "path",
            "required": True,
            "schema": {"type": "string"},
        },
        *_query_parameters(schemas, query_type=sub.query_type, paged=sub.paged,
                            callers=route.sub_callers),
    ]
    paths[sub_list_path] = {
        "get": {
            "operationId": f"list_{sub.stable_name}",
            "summary": f"List the {sub.name.replace('-', ' ')} of one {route.one}.",
            "x-nora-contract": route.contract.value,
            "x-nora-collection": sub.name,
            "x-nora-parent": route.stable_name,
            "x-nora-name": sub.stable_name,
            "x-nora-callers": callers,
            "x-nora-kind": "sub_list",
            **_opened(route.sub_callers),
            "x-nora-outcomes": list(READ_OUTCOMES),
            "parameters": list_params,
            "responses": _read_responses(sub_list_ref),
        },
    }
    sub_item_path = route.sub_item_path
    if sub_item_path is not None:
        sub_detail_type: Any = sub.effective_detail_type
        sub_detail_model: Any = ReadEnvelope[sub_detail_type]
        sub_detail_ref = _register_envelope_schema(
            schemas, f"{sub.stable_name}.item", sub_detail_model,
        )
        paths[sub_item_path] = {
            "get": {
                "operationId": f"get_{sub.stable_name}",
                "summary": f"Read one {sub.one} of one {route.one}.",
                "x-nora-contract": route.contract.value,
                "x-nora-collection": sub.name,
                "x-nora-parent": route.stable_name,
                "x-nora-name": sub.stable_name,
                "x-nora-callers": callers,
                "x-nora-kind": "sub_item",
                **_opened(route.sub_callers),
                "x-nora-outcomes": list(READ_OUTCOMES),
                "parameters": [
                    {
                        "name": "id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                    {
                        "name": sub.item_param,
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                ],
                "responses": _read_responses(sub_detail_ref),
            },
        }


def _found_ref(schemas: dict[str, Any], route: CollectionRoute[Any]) -> dict[str, str] | None:
    """The answer of a query that says more of an item than the list does."""
    found_type: Any = route.found_type
    return None if found_type is None else _register_envelope_schema(
        schemas, f"{route.stable_name}.found", ReadEnvelope[FoundPagePayload[found_type]])


def _what_is_asked(collections: Sequence[str], routes: Sequence[CollectionRoute[Any]]) -> str:
    """The summary of a contract's queries: by words, or by what else a body names."""
    by_words = all("words" in route.query_body_type.model_fields
                   for route in routes if route.query_body_type is not None)
    return (f"Search {' or '.join(collections)} by words." if by_words
            else f"List {' or '.join(collections)} by what the body names.")


def _add_contract_query_paths(
    paths: dict[str, Any],
    schemas: dict[str, Any],
    query_routes: dict[ContractName, list[tuple[CollectionRoute[Any], dict[str, str]]]],
) -> None:
    for contract, entries in query_routes.items():
        body_refs = [_register_query_body_schema(schemas, r) for r, _ in entries]
        resp_refs = [list_ref for _, list_ref in entries]
        callers = sorted({c.value for r, _ in entries for c in r.callers})
        collections = sorted(r.collection for r, _ in entries)
        body_schema: dict[str, Any] = (
            body_refs[0] if len(body_refs) == 1 else {"oneOf": body_refs}
        )
        # An empty page fits every collection's shape, so no answer fits exactly one.
        resp_schema: dict[str, Any] = (
            resp_refs[0] if len(resp_refs) == 1 else {"anyOf": resp_refs}
        )
        paths[f"/v1/{contract.value}/queries"] = {
            "post": {
                "operationId": f"query_{contract.value}",
                "summary": _what_is_asked(collections, [route for route, _ in entries]),
                "x-nora-contract": contract.value,
                "x-nora-collections": collections,
                "x-nora-callers": callers,
                "x-nora-kind": "query",
                **_opened({c for r, _ in entries for c in r.callers}),
                "x-nora-outcomes": list(READ_OUTCOMES),
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": body_schema}},
                },
                "responses": _read_responses(resp_schema, include_payload_too_large=True),
            },
        }


def build_contract_document(
    routes: Sequence[CollectionRoute[Any]],
    *,
    sign_in_steps: Sequence[SignInStep[Any, Any]] = (),
    operations: Sequence[OperationRoute] = (),
    blobs: Sequence[BlobRoute] = (),
    changes: ChangesRoute | None = None, line: LineRoute | None = None,
    reports: Sequence[ReportRoute] = (),
    session_cookie: str | None = None, about: str | None = None,
    granted: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Generate the OpenAPI 3.1 contract document from declared routes and item types; the door
    that takes people's `session_cookie` is the public one, and `about` says what a server is. With
    `granted`, the kinds of an MCP client's grant, only what is opened to that client is in it."""
    names = path_names(operations)
    if granted is not None:
        routes = [route if CallerKind.MCP in route.sub_callers else replace(
            route, sub_collection=None) for route in routes if CallerKind.MCP in route.callers]
        operations = opened_to_mcp(operations, granted)
        blobs = [replace(blob, upload=None) for blob in blobs if CallerKind.MCP in blob.callers]
        sign_in_steps, reports, changes, line = (), (), None, None
    schemas: dict[str, Any] = {}
    paths: dict[str, Any] = {CONTRACT_PATH: _THIS_DOCUMENT}
    query_routes: dict[ContractName, list[tuple[CollectionRoute[Any], dict[str, str]]]] = {}
    for route in routes:
        callers = sorted(caller.value for caller in route.callers)
        item_type: Any = route.item_type
        list_model: Any = ReadEnvelope[PagePayload[item_type]]
        list_schema_name = f"{route.stable_name}.list"
        list_ref = _register_envelope_schema(schemas, list_schema_name, list_model)
        list_op: dict[str, Any] = {
            "operationId": f"list_{route.stable_name}",
            "summary": route.summary,
            "x-nora-contract": route.contract.value,
            "x-nora-collection": route.collection,
            "x-nora-name": route.stable_name,
            "x-nora-callers": callers,
            "x-nora-kind": "list",
            **_opened(route.callers),
            "x-nora-outcomes": list(READ_OUTCOMES),
            "responses": _read_responses(list_ref),
            **({"description": route.description} if route.description else {}),
        }
        list_params = _query_parameters(
            schemas, query_type=route.query_type, paged=route.paged, max_limit=route.max_limit,
            callers=route.callers,
        )
        if list_params:
            list_op["parameters"] = list_params
        if route.list_handler is not None:
            paths[route.list_path] = {"get": list_op}

        if route.item_path is not None:
            detail_type: Any = route.effective_detail_type
            item_model: Any = ReadEnvelope[detail_type]
            item_schema_name = f"{route.stable_name}.item"
            item_ref = _register_envelope_schema(schemas, item_schema_name, item_model)
            paths[route.item_path] = {
                "get": {
                    "operationId": f"get_{route.stable_name}",
                    "summary": f"Read one {route.one} by its id.",
                    "x-nora-contract": route.contract.value,
                    "x-nora-collection": route.collection,
                    "x-nora-name": route.stable_name,
                    "x-nora-callers": callers,
                    "x-nora-kind": "item",
                    **_opened(route.callers),
                    "x-nora-outcomes": list(READ_OUTCOMES),
                    "parameters": [
                        {
                            "name": "id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        },
                    ],
                    "responses": _read_responses(item_ref),
                },
            }

        if route.sub_collection is not None:
            _add_sub_collection_paths(paths, schemas, route, route.sub_collection)

        if route.query_handler is not None:
            query_routes.setdefault(route.contract, []).append(
                (route, _found_ref(schemas, route) or list_ref))

    _add_contract_query_paths(paths, schemas, query_routes)
    add_operation_paths(paths, schemas, operations, names)

    _add_sign_in_paths(paths, schemas, sign_in_steps)
    add_blob_paths(paths, schemas, blobs)
    add_report_paths(paths, schemas, reports)
    if changes is not None:
        add_changes_path(paths, schemas, changes)
    if line is not None:
        add_line_path(paths, schemas, line)

    if granted is not None:
        schemas = only_what_is_opened(paths, schemas)
    return describe_door({
        "openapi": "3.1.0",
        "info": {"title": "Nora API", "version": "1"},
        "paths": paths,
        "components": {"schemas": close_operation_kind_names(schemas, operations)},
    }, ways_in(session_cookie) if granted is None else way_in_outside(),
        about if granted is None else ABOUT_OUTSIDE)
