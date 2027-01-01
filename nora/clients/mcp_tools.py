"""The MCP tools a server's contract opens to an outside model: one for each way a collection may
be read and one for each operation kind, each carried out by the client engine. A `Focus` leaves
out what an outside model has no use for; what a grant may do, Nora's door alone decides."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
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
#: The collection that tells which shared rooms there are, and so which units.
_ROOMS = "reader_rooms"
_LONGEST_UNIT = 128


@dataclass(frozen=True)
class Focus:
    """The part of a grant to offer: the contracts named, or all where none is, and the one unit
    every call is about, if any. It spares a model tools and guards nothing."""

    contracts: frozenset[str] = frozenset()
    unit: str | None = None


def focus_on(contracts: Sequence[str] | None, unit: str | None) -> Focus:
    """The focus a person asked for. Raises CallError for a blank name or unit."""
    names = [name.strip() for name in contracts or ()]
    if not all(names):
        raise CallError("wrong_use", "--contract must not be blank")
    bound = None if unit is None else unit.strip()
    if bound is not None and not 0 < len(bound) <= _LONGEST_UNIT:
        raise CallError("wrong_use", f"--unit must be 1 to {_LONGEST_UNIT} characters")
    return Focus(frozenset(names), bound)


@dataclass(frozen=True)
class Tool:
    """One MCP tool: what a model is told of it, and the call of the engine behind it."""

    name: str
    description: str
    input_schema: Schema
    changes: bool
    call: Callable[[Engine, dict[str, Any]], Answer]
    contract: str
    #: The collection it reads; None for an operation.
    collection: str | None = None
    #: The arguments this server gives itself, which a model is not told of and may not give.
    filled: Mapping[str, Any] = field(default_factory=dict)

    def described(self) -> dict[str, Any]:
        """The tool as `tools/list` gives it."""
        return {"name": self.name, "description": self.description,
                "inputSchema": self.input_schema,
                "annotations": dict(_CHANGES if self.changes else _READS)}

    def check(self, arguments: Mapping[str, Any]) -> None:
        """Refuse an argument the tool does not have, or lacks, by its name alone."""
        known = self.input_schema.get("properties", {})
        closed = self.input_schema.get("additionalProperties") is False
        if unknown := sorted(set(arguments) - set(known) if closed
                             else set(arguments) & set(self.filled)):
            raise CallError("wrong_use", f"{self.name} has no argument {', '.join(unknown)}; "
                                         f"it takes {', '.join(sorted(known)) or 'none'}")
        if missing := sorted(set(self.input_schema.get("required", ())) - set(arguments)):
            raise CallError("wrong_use", f"{self.name} needs {', '.join(missing)}")

    @property
    def needs_room(self) -> bool:
        """Whether it cannot be asked about one group without a room's id: it demands one, or
        takes one and no unit."""
        return "room" in self.input_schema.get("required", ()) or (
            "room" in (known := self.input_schema.get("properties", {})) and "unit" not in known)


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


def tools_of(contract: Contract, focus: Focus | None = None) -> dict[str, Tool]:
    """Every tool the contract opens, by name, or those in `focus`. A kind that needs fresh proof,
    is not offered or takes a credential is left out: no outside model can or may give those.
    Raises CallError when `focus` names a contract of which nothing is opened."""
    tools = [tool for found in contract.collections.values() for tool in _reads(contract, found)]
    tools += [_operation(contract, kind) for kind in contract.operations.values()
              if not (kind.needs_fresh_proof or kind.unsupported
                      or contract.asks_secret(kind.request))]
    return {tool.name: tool for tool in (tools if focus is None else _focused(tools, focus))}


def _focused(tools: list[Tool], focus: Focus) -> list[Tool]:
    opened = {tool.contract for tool in tools}
    if unknown := sorted(focus.contracts - opened):
        raise CallError("wrong_use", f"the grant opens nothing of contract {', '.join(unknown)}; "
                                     f"it opens {', '.join(sorted(opened)) or 'none'}")
    named = {tool.name for tool in tools if not focus.contracts or tool.contract in focus.contracts}
    rooms = {tool.name for tool in tools if tool.collection == _ROOMS}
    if any(tool.needs_room for tool in tools if tool.name in named - rooms):
        named |= rooms
    elif focus.unit is not None:
        named -= rooms  # they tell which units there are
    offered = [tool for tool in tools if tool.name in named]
    return offered if focus.unit is None else [_bound(tool, focus.unit) for tool in offered]


def _bound(tool: Tool, unit: str) -> Tool:
    """`tool` for `unit` alone: it fills the unit in where it takes one, and no longer asks."""
    if tool.collection == _ROOMS:
        return replace(tool, call=lambda engine, given: _rooms_of(unit, tool.call(engine, given)))
    schema, filled = tool.input_schema, {"unit": unit}
    if "unit" not in schema.get("properties", {}):
        return tool
    return replace(
        tool, filled=filled, call=lambda engine, given: tool.call(engine, {**given, **filled}),
        input_schema={
            **schema, "required": [name for name in schema.get("required", ()) if name != "unit"],
            "properties": {name: one for name, one in schema["properties"].items()
                           if name != "unit"}})


def _rooms_of(unit: str, answer: Answer) -> Answer:
    """An answer about rooms with those of `unit` alone; any other is one that does not exist."""
    if answer.body is None or answer.payload is None:
        return answer
    try:
        page = answer.payload if "items" in answer.payload else None
        rooms = [room for room in ([answer.payload] if page is None else page["items"])
                 if room["unit"] == unit]
    except (KeyError, TypeError):
        raise CallError("unavailable", "Nora's answer does not say whose a room is") from None
    if page is not None:
        return replace(answer, body={**answer.body, "payload": {**page, "items": rooms}})
    return answer if rooms else Answer(
        "nothing_found", {**answer.body, "outcome": "nothing_found", "payload": None})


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

    tools, whose = list[Tool](), (found.contract, found.name)
    if found.list_path is not None:
        tools.append(Tool(f"list_{found.name}", found.summary, _takes(
            contract, found.parameters, found.needed_parameters), False, page, *whose))
    if found.item_path is not None:
        tools.append(Tool(f"get_{found.name}", f"Read one of {found.name} by its id.", _takes(
            contract, {"id": {"type": "string"}}, frozenset({"id"})), False, item, *whose))
    if found.query_path is not None:
        tools.append(Tool(
            f"query_{found.name}", f"Search {found.name} by what a list cannot be asked for.",
            _takes(contract, found.query_fields, found.needed_query_fields), False, query,
            *whose))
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
                str(kind.request.get("description") or kind.summary), schema, True, submit,
                kind.contract)
