"""What a server's `/v1/contract` offers one kind of caller: its collections, with how each may be
asked, and its operation kinds, with the fields each takes. Read from the document alone."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .strict_json import parse_json

_REF = "#/components/schemas/"
_OWN_REF = "#/$defs/"
_NON_TEXT = {"integer", "number", "boolean", "array", "object"}
Schema = dict[str, Any]
#: The kind of caller an MCP grant is, by the contract's own word.
MCP_CALLER = "mcp"


@dataclass
class Collection:
    """One collection by its stable name: the routes that read it and the filters each takes."""

    name: str
    contract: str
    collection: str
    summary: str = ""
    list_path: str | None = None
    item_path: str | None = None
    query_path: str | None = None
    #: The filters of the list route, by name.
    parameters: dict[str, Schema] = field(default_factory=dict)
    needed_parameters: frozenset[str] = frozenset()
    #: The body of the contract's query for this collection.
    query: Schema = field(default_factory=dict)

    @property
    def query_fields(self) -> dict[str, Schema]:
        """The filters a query takes, by name."""
        return {name: schema for name, schema in _mapping(self.query.get("properties")).items()
                if name != "collection"}

    @property
    def needed_query_fields(self) -> frozenset[str]:
        """The filters a query cannot do without."""
        return frozenset(_words(self.query.get("required"))) - {"collection"}


@dataclass(frozen=True)
class OperationKind:
    """One operation kind, named `contract.kind`: where it is sent and read back, its request."""

    contract: str
    kind: str
    summary: str
    submit_path: str
    record_path: str | None
    request: Schema
    needs_fresh_proof: bool
    unsupported: bool

    @property
    def name(self) -> str:
        """Its stable name in the contract."""
        return f"{self.contract}.{self.kind}"

    @property
    def of_one_run(self) -> bool:
        """Whether it is made for one run of a process: a lost answer is then never read back."""
        return "run" in self.needed_fields

    @property
    def fields(self) -> dict[str, Schema]:
        """The fields of its request, by name."""
        return _mapping(self.request.get("properties"))

    @property
    def needed_fields(self) -> frozenset[str]:
        """The fields its request cannot do without."""
        return frozenset(_words(self.request.get("required")))

    @property
    def closed(self) -> bool:
        """Whether its request takes no field beside `fields`."""
        return self.request.get("additionalProperties") is False


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _words(value: Any) -> list[str]:
    return [word for word in value if isinstance(word, str)] if isinstance(value, list) else []


def _parts(value: Any) -> list[Schema]:
    return [part for part in value if isinstance(part, dict)] if isinstance(value, list) else []


class Contract:
    """A contract document as `caller` (`operator`, `person` or `mcp`) may use it."""

    def __init__(self, document: Mapping[str, Any], *, caller: str) -> None:
        self._caller = caller
        self._schemas = _mapping(_mapping(document.get("components")).get("schemas"))
        self.collections: dict[str, Collection] = {}
        self.operations: dict[str, OperationKind] = {}
        routes: list[tuple[str, Schema]] = []
        #: Whether the document has a route that says who may call it and leaves this caller out.
        self.tells_of_others = False
        for path, methods in _mapping(document.get("paths")).items():
            for route in _mapping(methods).values():
                if not isinstance(route, dict):
                    continue
                if "x-nora-callers" not in route:  # open to all but an outside model
                    opened = caller != MCP_CALLER
                else:
                    opened = caller in _words(route["x-nora-callers"])
                    self.tells_of_others |= not opened
                if opened:
                    routes.append((path, route))
        #: Whether any route is open to this caller.
        self.opens_any = bool(routes)
        records = {str(route.get("x-nora-contract")): path for path, route in routes
                   if route.get("x-nora-kind") == "operation_record"}
        for path, route in routes:
            kind = route.get("x-nora-kind")
            if kind in ("list", "item"):
                self._add_read(path, route, kind)
            elif kind == "operation":
                self._add_operations(path, route, records.get(str(route.get("x-nora-contract"))))
        for path, route in routes:
            if route.get("x-nora-kind") == "query":
                self._add_queries(path, route)

    def _collection(self, name: str, route: Schema, collection: str) -> Collection:
        return self.collections.setdefault(name, Collection(
            name=name, contract=str(route.get("x-nora-contract", "")), collection=collection))

    def _add_read(self, path: str, route: Schema, kind: str) -> None:
        name = route.get("x-nora-name")
        if not isinstance(name, str) or not name:
            return
        found = self._collection(name, route, str(route.get("x-nora-collection", "")))
        if kind == "item":
            found.item_path = path
            return
        found.list_path, found.summary = path, str(route.get("summary", ""))
        filters = [p for p in _parts(route.get("parameters"))
                   if p.get("in") == "query" and isinstance(p.get("name"), str)]
        found.parameters = {p["name"]: _mapping(p.get("schema")) for p in filters}
        found.needed_parameters = frozenset(p["name"] for p in filters if p.get("required"))

    def _add_queries(self, path: str, route: Schema) -> None:
        for name, body in self._bodies(route):
            stable, asked = name.removesuffix(".query"), _mapping(
                _mapping(body.get("properties")).get("collection")).get("const")
            if isinstance(asked, str):
                found = self._collection(stable, route, asked)
                found.query_path, found.query = path, body
                found.summary = found.summary or str(route.get("summary", ""))

    def _add_operations(self, path: str, route: Schema, record_path: str | None) -> None:
        contract = str(route.get("x-nora-contract", ""))
        served = _words(route.get("x-nora-operation-kinds"))
        # Said where the kinds of one route are not all for the same callers.
        apart = _mapping(route.get("x-nora-kind-callers"))
        for _name, body in self._bodies(route):
            kind = _mapping(_mapping(body.get("properties")).get("kind")).get("const")
            if kind not in served or (
                    kind in apart and self._caller not in _words(apart[kind])):
                continue
            found = OperationKind(
                contract=contract, kind=str(kind), summary=str(route.get("summary", "")),
                submit_path=path, record_path=record_path, request=body,
                needs_fresh_proof=kind in _words(route.get("x-nora-fresh-proof")),
                unsupported=kind in _words(route.get("x-nora-unsupported")))
            self.operations[found.name] = found

    def _bodies(self, route: Schema) -> Iterator[tuple[str, Schema]]:
        """Each shape a route's body may have, with the name of its schema."""
        content = _mapping(_mapping(route.get("requestBody")).get("content"))
        schema = _mapping(_mapping(content.get("application/json")).get("schema"))
        for shape in _parts(schema.get("oneOf")) or [schema]:
            name = str(shape.get("$ref", "")).removeprefix(_REF)
            if name in self._schemas:
                yield name, _mapping(self._schemas[name])

    def _shapes(self, schema: Schema) -> list[Schema]:
        """The plain shapes `schema` allows, each reference followed once: one may lead back."""
        found: list[Schema] = []
        waiting, followed = [schema], set[str]()
        while waiting:
            one = waiting.pop(0)
            ref, either = one.get("$ref"), one.get("anyOf") or one.get("oneOf")
            if isinstance(ref, str):
                if ref not in followed:
                    followed.add(ref)
                    waiting.append(_mapping(self._schemas.get(ref.removeprefix(_REF))))
            elif isinstance(either, list):
                waiting.extend(_parts(either))
            else:
                found.append(one)
        return found

    def _types(self, schema: Schema) -> set[str]:
        said = [shape.get("type") for shape in self._shapes(schema)]
        return {word for one in said for word in (_words(one) or [str(one)])}

    def self_contained(self, schema: Schema) -> Schema:
        """`schema` as a document of its own: whatever it refers to is in its `$defs`, so a tool
        that knows nothing of this contract can read it."""
        used: dict[str, Any] = {}
        waiting: list[str] = []

        def moved(part: Any) -> Any:
            if isinstance(part, dict):
                return {name: moved(value) for name, value in part.items()}
            if isinstance(part, list):
                return [moved(value) for value in part]
            if isinstance(part, str) and part.startswith(_REF):
                waiting.append(part.removeprefix(_REF))
                return _OWN_REF + part.removeprefix(_REF)
            return part

        whole: Schema = moved(schema)
        while waiting:
            name = waiting.pop()
            if name not in used:
                used[name] = {}
                used[name] = moved(_mapping(self._schemas.get(name)))
        return {**whole, "$defs": used} if used else whole

    def field(self, schema: Schema, path: Sequence[str]) -> Schema | None:
        """The schema of the field at `path` below `schema`, or None where there is none."""
        if not path:
            return schema
        for shape in self._shapes(schema):
            named = _mapping(shape.get("properties"))
            below = named.get(path[0], shape.get("additionalProperties"))
            if isinstance(below, dict):
                return self.field(below, path[1:])
        return None

    def is_list(self, schema: Schema) -> bool:
        """Whether the field takes several values."""
        return "array" in self._types(schema)

    def is_secret(self, schema: Schema) -> bool:
        """Whether a value of this schema is a credential, which Nora takes and never shows."""
        return any(shape.get("writeOnly") or shape.get("format") == "password"
                   for shape in self._shapes(schema))

    def asks_secret(self, schema: Schema) -> bool:
        """Whether a value of this schema has room for a credential anywhere inside it."""
        waiting: list[Any] = [self.self_contained(schema)]
        while waiting:
            part = waiting.pop()
            if isinstance(part, dict):
                if part.get("writeOnly") is True or part.get("format") == "password":
                    return True
                waiting.extend(part.values())
            elif isinstance(part, list):
                waiting.extend(part)
        return False

    def holds_secret(self, schema: Schema, value: Any) -> bool:
        """Whether `value` gives a credential anywhere inside it."""
        if self.is_secret(schema):
            return True
        if isinstance(value, dict):
            return any((below := self.field(schema, [str(name)])) is not None
                       and self.holds_secret(below, part) for name, part in value.items())
        if isinstance(value, list):
            items = [s["items"] for s in self._shapes(schema) if isinstance(s.get("items"), dict)]
            return any(self.holds_secret(item, part) for item in items for part in value)
        return False

    def typed(self, schema: Schema, text: str) -> Any:
        """`text` as the field's type: text where it takes only text, else JSON. Raises ValueError
        when it fits neither."""
        types = self._types(schema)
        if not types & _NON_TEXT:
            return text
        try:
            return parse_json(text)
        except ValueError:
            if "string" in types:
                return text
            kinds = " or ".join(sorted(types & _NON_TEXT))
            raise ValueError(f"takes {kinds}") from None
