"""OpenAPI 3.1 contract document generated once at startup from declared routes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from nora.domain.api import READ_OUTCOMES

from .envelope import PagePayload, ReadEnvelope
from .routes import CONTRACT_PATH, CollectionRoute, SignInStep

_REF_TEMPLATE = "#/components/schemas/{model}"


def _register_envelope_schema(
    schemas: dict[str, Any],
    name: str,
    model: type[BaseModel],
) -> dict[str, str]:
    """Add a model and its `$defs` to the components; refuse two types under one name."""
    raw = model.model_json_schema(by_alias=True, ref_template=_REF_TEMPLATE)
    defs = raw.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            if schemas.setdefault(def_name, def_schema) != def_schema:
                raise ValueError(f"two different contract types are named {def_name!r}")
    schemas[name] = raw
    return {"$ref": f"#/components/schemas/{name}"}


_UNIDENTIFIED: dict[str, Any] = {
    "type": "object",
    "properties": {"error": {"type": "string"}},
    "required": ["error"],
}
_UNAUTHORIZED: dict[str, Any] = {
    "description": "No known caller.",
    "content": {"application/json": {"schema": _UNIDENTIFIED}},
}


def _read_responses(schema_ref: dict[str, str]) -> dict[str, Any]:
    """Build the standard 200, 503 and 401 response entries for a read operation."""
    content = {"application/json": {"schema": schema_ref}}
    return {
        "200": {
            "description": "Read completed (outcome is ok or nothing_found).",
            "content": content,
        },
        "503": {
            "description": "Unavailable: the read, or the check of who is calling.",
            "content": {
                "application/json": {"schema": {"anyOf": [schema_ref, _UNIDENTIFIED]}},
            },
        },
        "401": _UNAUTHORIZED,
    }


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
            "description": "Request origin refused.",
            "content": {"application/json": {"schema": _UNIDENTIFIED}},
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
    if step.success_status == 200:
        responses["401"] = _UNAUTHORIZED
    return responses


def build_contract_document(
    routes: Sequence[CollectionRoute[Any]],
    *,
    sign_in_steps: Sequence[SignInStep[Any, Any]] = (),
) -> dict[str, Any]:
    """Generate the OpenAPI 3.1 contract document from declared routes and item types."""
    schemas: dict[str, Any] = {}
    paths: dict[str, Any] = {
        CONTRACT_PATH: {
            "get": {
                "operationId": "get_contract",
                "summary": "Nora API contract document",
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
        },
    }

    for route in routes:
        callers = sorted(caller.value for caller in route.callers)
        item_type: Any = route.item_type
        list_model: Any = ReadEnvelope[PagePayload[item_type]]
        list_schema_name = f"{route.stable_name}.list"
        list_ref = _register_envelope_schema(schemas, list_schema_name, list_model)
        paths[route.list_path] = {
            "get": {
                "operationId": f"list_{route.stable_name}",
                "x-nora-contract": route.contract.value,
                "x-nora-collection": route.collection,
                "x-nora-name": route.stable_name,
                "x-nora-callers": callers,
                "x-nora-kind": "list",
                "x-nora-outcomes": list(READ_OUTCOMES),
                "responses": _read_responses(list_ref),
            },
        }
        if route.item_path is not None:
            item_model: Any = ReadEnvelope[item_type]
            item_schema_name = f"{route.stable_name}.item"
            item_ref = _register_envelope_schema(schemas, item_schema_name, item_model)
            paths[route.item_path] = {
                "get": {
                    "operationId": f"get_{route.stable_name}",
                    "x-nora-contract": route.contract.value,
                    "x-nora-collection": route.collection,
                    "x-nora-name": route.stable_name,
                    "x-nora-callers": callers,
                    "x-nora-kind": "item",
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
                "x-nora-kind": "sign_in_step",
                "x-nora-step": step.step.value,
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": req_ref}},
                },
                "responses": _sign_in_responses(step, resp_ref),
            },
        }

    return {
        "openapi": "3.1.0",
        "info": {"title": "Nora API", "version": "1"},
        "paths": paths,
        "components": {"schemas": schemas},
    }
