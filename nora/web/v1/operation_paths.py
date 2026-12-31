"""What the contract document says of the routes that take and tell of operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Union

from pydantic import BaseModel

from nora.domain.api import OPERATION_OUTCOMES, READ_OUTCOMES, CallerKind, ContractName

from .body import PERSON_PARAMETER
from .envelope import ReadEnvelope
from .operations import (
    KIND_MARK,
    OperationEnvelope,
    OperationRoute,
    id_type,
    is_opened,
    kind_callers_of,
    owners_by_path,
    path_callers_of,
    path_name,
)
from .outside import OPENED
from .responses import FRESH_PROOF_PROPERTIES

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
        **FRESH_PROOF_PROPERTIES,
    },
    "required": ["error"],
}

_SHARED_PATH = (
    "An identity another owner of this contract already holds is `rejected` with no payload "
    "and changes nothing; its record reads back by id."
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


def _said_beforehand(owners: Sequence[OperationRoute]) -> dict[str, Any]:
    """What only the document tells: several owners, whose each kind is, and those not offered."""
    opened = [spec.kind for owner in owners for spec in owner.kinds if is_opened(spec)]
    unsupported = sorted(kind for owner in owners for kind in owner.unsupported)
    of_kinds = {kind: sorted(c.value for c in callers)
                for kind, callers in kind_callers_of(owners).items()}
    apart = len({tuple(callers) for callers in of_kinds.values()}) > 1
    return {**({"description": _SHARED_PATH} if len(owners) > 1 else {}),
            **({"x-nora-kind-callers": of_kinds} if apart else {}),
            **({"x-nora-unsupported": unsupported} if unsupported else {}),
            **({OPENED: opened} if opened else {})}


def add_operation_paths(
    paths: dict[str, Any],
    schemas: dict[str, Any],
    operations: Sequence[OperationRoute],
    names: Mapping[ContractName, str] | None = None,
) -> None:
    """Add OpenAPI 3.1 entries for declared operation submit and read-back routes, under `names`
    where these are not all of a contract's."""
    for owners in owners_by_path(operations):
        route = owners[0]
        name = path_name(owners) if names is None else names[route.contract]
        kinds = [(owner, spec) for owner in owners for spec in owner.kinds]
        callers = sorted(c.value for c in path_callers_of(owners))
        kind_refs: list[dict[str, str]] = []
        mapping: dict[str, str] = {}
        for owner, spec in kinds:
            ref = _register_schema(schemas, f"{owner.stable_name}.{spec.kind}", spec.request_type)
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
        result_type: Any = Union[tuple(owner.result_type for owner in owners)]  # noqa: UP007
        submit_model: Any = OperationEnvelope[result_type]
        submit_ref = _register_schema(schemas, f"{name}.result", submit_model)
        read_model: Any = ReadEnvelope[result_type]
        read_ref = _register_schema(schemas, f"{name}.record", read_model)
        paths[route.submit_path] = {
            "post": {
                "operationId": f"submit_{name}",
                "summary": f"Submit one {route.contract.value} operation of the kind in its body.",
                "x-nora-contract": route.contract.value,
                "x-nora-name": name,
                "x-nora-callers": callers,
                "x-nora-kind": "operation",
                "x-nora-operation-kinds": [spec.kind for _, spec in kinds],
                "x-nora-fresh-proof": [spec.kind for _, spec in kinds if spec.fresh_proof],
                "x-nora-outcomes": list(OPERATION_OUTCOMES),
                "parameters": [PERSON_PARAMETER],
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
                            "Request origin refused for a browser session, or a kind the "
                            "client sign-in's approval does not name; `different_person` when "
                            "`Nora-Person` names somebody else; or a kind needing fresh proof "
                            "without it: `steps` names each that would do. Such an operation is "
                            "not recorded: the same id is sent again after the proof."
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
        paths[route.submit_path]["post"] |= _said_beforehand(owners)
        paths[route.get_path] = {
            "get": {
                "operationId": f"get_{name}",
                "summary": f"Read what became of one {route.contract.value} operation by its id.",
                "x-nora-contract": route.contract.value,
                "x-nora-collection": "operations",
                "x-nora-name": name,
                "x-nora-callers": callers,
                "x-nora-kind": "operation_record",
                "x-nora-outcomes": list(READ_OUTCOMES),
                **({OPENED: True} if CallerKind.MCP in path_callers_of(owners) else {}),
                "parameters": [
                    {"name": "id", "in": "path", "required": True,
                     "schema": id_type(owners).json_schema()},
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


def close_operation_kind_names(schema: Any, operations: Sequence[OperationRoute]) -> Any:
    """`schema`, every `OperationKindName` in it closed in place to `operations`' kinds."""
    if isinstance(schema, dict) and schema.pop(KIND_MARK, None):
        schema["enum"] = sorted(
            f"{route.contract.value}.{spec.kind}" for route in operations for spec in route.kinds)
    parts = schema.values() if isinstance(schema, dict) else schema
    if isinstance(schema, (dict, list)):
        for part in parts:
            close_operation_kind_names(part, operations)
    return schema
