"""The MCP tools a server's contract opens to an outside model: one for each way a collection may
be read and one for each operation kind, each carried out by the client engine."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contract import Collection, Contract, OperationKind, Schema
from .engine import DEFAULT_WAIT_SECONDS, Answer, CallError, Engine

_READS = {"readOnlyHint": True}
#: No kind says that it takes nothing away or that a second one changes nothing, so none is said to.
_CHANGES = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}
_OPERATION_ID: Schema = {
    "type": "string", "format": "uuid",
    "description": "Leave it out for something new. To ask again about an operation that is not "
                   "known to have ended, give the operation_id it was answered with."}


@dataclass(frozen=True)
class Tool:
    """One MCP tool: what a model is told of it, and the call of the engine behind it."""

    name: str
    description: str
    input_schema: Schema
    changes: bool
    call: Callable[[Engine, dict[str, Any]], Answer]

    def described(self) -> dict[str, Any]:
        """The tool as `tools/list` gives it."""
        return {"name": self.name, "description": self.description,
                "inputSchema": self.input_schema,
                "annotations": dict(_CHANGES if self.changes else _READS)}

    def check(self, arguments: Mapping[str, Any]) -> None:
        """Refuse an argument the tool does not have, or lacks, by its name alone."""
        known = self.input_schema.get("properties", {})
        if self.input_schema.get("additionalProperties") is False and (
                unknown := sorted(set(arguments) - set(known))):
            raise CallError("wrong_use", f"{self.name} has no argument {', '.join(unknown)}; "
                                         f"it takes {', '.join(sorted(known)) or 'none'}")
        if missing := sorted(set(self.input_schema.get("required", ())) - set(arguments)):
            raise CallError("wrong_use", f"{self.name} needs {', '.join(missing)}")


def granted_contract(engine: Engine, *, again: bool = False) -> Contract:
    """The contract as Nora opens it to `engine`'s credential, which must be an MCP grant."""
    contract = engine.contract(again=again)
    if contract.tells_of_others:
        # Such a credential reads what an outside model may not, and the door would let it.
        raise CallError("denied", "the credential is no MCP grant: Nora opens more to it than an "
                                  "MCP client may reach; connect with an MCP grant")
    if not contract.opens_any:
        raise CallError("denied", "nothing shows that the credential is an MCP grant: the contract "
                                  "opens no route to an MCP client")
    return contract


def tools_of(contract: Contract) -> dict[str, Tool]:
    """Every tool the contract opens, by name. A kind that needs fresh proof, is not offered or
    takes a credential is left out: no outside model can or may give those."""
    tools = [tool for found in contract.collections.values() for tool in _reads(contract, found)]
    tools += [_operation(contract, kind) for kind in contract.operations.values()
              if not (kind.needs_fresh_proof or kind.unsupported
                      or contract.asks_secret(kind.request))]
    return {tool.name: tool for tool in tools}


def _reads(contract: Contract, found: Collection) -> list[Tool]:
    def page(engine: Engine, arguments: dict[str, Any]) -> Answer:
        # The address of a list holds plain values alone, and says nothing for one left open.
        for name, schema in found.parameters.items():
            value = arguments.get(name)
            parts = value if isinstance(value, list) and contract.is_list(schema) else [value]
            if any(isinstance(part, (dict, list)) for part in parts):
                raise CallError("wrong_use", f"{name} does not take such a value")
        return engine.read(found.name, None, arguments)

    def item(engine: Engine, arguments: dict[str, Any]) -> Answer:
        if not isinstance(arguments["id"], str):
            raise CallError("wrong_use", "id must be text")
        return engine.read(found.name, arguments["id"])

    def query(engine: Engine, arguments: dict[str, Any]) -> Answer:
        return engine.read_by_query(found.name, arguments)

    tools: list[Tool] = []
    if found.list_path is not None:
        tools.append(Tool(f"list_{found.name}", found.summary, _takes(
            contract, found.parameters, found.needed_parameters), False, page))
    if found.item_path is not None:
        tools.append(Tool(f"get_{found.name}", f"Read one of {found.name} by its id.", _takes(
            contract, {"id": {"type": "string"}}, frozenset({"id"})), False, item))
    if found.query_path is not None:
        tools.append(Tool(
            f"query_{found.name}", f"Search {found.name} by what a list cannot be asked for.",
            _takes(contract, found.query_fields, found.needed_query_fields), False, query))
    return tools


def _takes(contract: Contract, fields: Mapping[str, Schema], needed: frozenset[str]) -> Schema:
    return contract.self_contained({"type": "object", "properties": dict(fields),
                                    "required": sorted(needed), "additionalProperties": False})


def _operation(contract: Contract, kind: OperationKind) -> Tool:
    def submit(engine: Engine, arguments: dict[str, Any]) -> Answer:
        fields = {name: value for name, value in arguments.items() if name != "id"}
        return engine.operate(kind.name, fields, operation_id=arguments["id"],
                              wait_seconds=DEFAULT_WAIT_SECONDS)

    schema = contract.self_contained({
        "type": "object", **kind.request,
        "properties": {**{name: field for name, field in kind.fields.items() if name != "kind"},
                       "id": _OPERATION_ID},
        "required": sorted(kind.needed_fields - {"id", "kind"})})
    return Tool(f"do_{kind.contract}_{kind.kind}",
                str(kind.request.get("description") or kind.summary), schema, True, submit)
