"""What an MCP client is told: only what says that it is opened to one. An answer leaves with its
opened fields alone and no coordinate in its words, and a file only where nothing in it tells of
where it is from (docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import aclosing
from typing import Any, TypeVar

from pydantic import BaseModel

from nora.domain.media import PICTURE_NOTES

from .picture_comments import holds_comment

ModelT = TypeVar("ModelT", bound=BaseModel)

#: What the contract document says on each route, kind, filter and field opened to an MCP client.
#: What does not carry it is closed.
OPENED = "x-nora-mcp"
_FIELDS = "__nora_opened_to_mcp__"
_REF = "#/components/schemas/"

#: The words with each coordinate in them masked.
Mask = Callable[[str], str]

_PLAIN_TEXT = frozenset({"text/plain", "text/csv", "text/markdown", "application/json"})
#: A longer text is not looked through, and so it does not leave.
_TEXT_LOOKED_THROUGH = 1024 * 1024
#: The most of one mark of a picture's notes that two pieces of the file can part.
_MARK_BYTES = 64


def no_mask(_words: str) -> str:
    """Of a door that was given no mask: nothing with words in it leaves it."""
    raise RuntimeError("nothing masks what an MCP client is told")


def opened_fields(model: type[BaseModel]) -> frozenset[str]:
    """The fields of `model` an MCP client is told, by their names in the code."""
    fields: frozenset[str] = getattr(model, _FIELDS, frozenset())
    return fields


def _wire(model: type[BaseModel], name: str) -> str:
    return model.model_fields[name].alias or name


def _mark(schema: dict[str, Any], model: type[BaseModel]) -> None:
    opened = {_wire(model, name) for name in opened_fields(model)}
    for name, field in schema.get("properties", {}).items():
        if name in opened:
            field[OPENED] = True


def open_to_mcp(*names: str) -> Callable[[type[ModelT]], type[ModelT]]:
    """Open these fields of an answer or of its filters to an MCP client, beside those its base
    opened. A field that is added later is in no such list, so it is withheld."""
    def _open(model: type[ModelT]) -> type[ModelT]:
        if unknown := set(names) - model.model_fields.keys():
            raise ValueError(f"{model.__name__} has no field {min(unknown)!r}")
        setattr(model, _FIELDS, opened_fields(model) | set(names))
        model.model_config["json_schema_extra"] = _mark
        return model
    return _open


def told(value: Any, mask: Mask) -> Any:
    """`value` as JSON with nothing in it but what is opened."""
    dumped = value.model_dump(mode="json", by_alias=True) if isinstance(
        value, BaseModel) else value
    return _told(value, dumped, mask)


def _told(value: Any, dumped: Any, mask: Mask) -> Any:
    if isinstance(value, BaseModel):
        model = type(value)
        return {key: _told(getattr(value, name), dumped[key], mask)
                for name in model.model_fields if name in opened_fields(model)
                for key in (_wire(model, name),)}
    if isinstance(value, Mapping):
        return {key: _told(held, dumped[key], mask) for key, held in value.items()}
    if isinstance(value, list | tuple):
        return [_told(*pair, mask) for pair in zip(value, dumped, strict=True)]
    return mask(dumped) if isinstance(value, str) else dumped


def asks_only_what_is_opened(model: type[BaseModel] | None, names: Iterable[str]) -> bool:
    """Whether each filter somebody named is opened to an MCP client: one that is not could tell
    what the answer withholds."""
    return model is None or opened_fields(model).issuperset(names)


async def leaves_nothing_behind(media_type: str, content: Any, mask: Mask) -> bool:
    """Whether a file may go to an MCP client: a picture without a camera's or an editor's notes
    and without a comment, or a short plain text without a coordinate. No other file ever does."""
    if media_type in _PLAIN_TEXT:
        if content.size > _TEXT_LOOKED_THROUGH:
            return False
        async with aclosing(content.pieces(0, content.size)) as pieces:
            whole = b"".join([piece async for piece in pieces])
        try:
            words = whole.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return mask(words) == words
    if (notes := PICTURE_NOTES.get(media_type)) is None:
        return False
    before = b""
    async with aclosing(content.pieces(0, content.size)) as pieces:
        async for piece in pieces:
            if any(mark in before + piece for mark in notes):
                return False
            before = piece[-_MARK_BYTES:]
    async with aclosing(content.pieces(0, content.size)) as pieces:
        return not await holds_comment(media_type, pieces)


def _names(value: Any) -> Iterator[str]:
    """The name of every schema `value` points at."""
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith(_REF):
            yield ref.removeprefix(_REF)
        for part in value.values():
            yield from _names(part)
    elif isinstance(value, list):
        for part in value:
            yield from _names(part)


def _reached(start: Any, schemas: Mapping[str, Any]) -> set[str]:
    reached: set[str] = set()
    waiting = list(_names(start))
    while waiting:
        name = waiting.pop()
        if name not in reached and name in schemas:
            reached.add(name)
            waiting.extend(_names(schemas[name]))
    return reached


def _opened_only(schema: Any) -> Any:
    fields = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(fields, dict):
        return schema
    kept = {name: field for name, field in fields.items() if field.get(OPENED)}
    return {**schema, "properties": kept,
            **({"required": [name for name in schema["required"] if name in kept]}
               if "required" in schema else {})}


def _of_these_kinds(schema: dict[str, Any], kinds: frozenset[str]) -> dict[str, Any]:
    """An operation's record that can be of `kinds` alone, where it lists its kinds."""
    fields = schema.get("properties", {})
    listed = fields.get("kind", {}).get("enum", ())
    if kinds.isdisjoint(listed):
        return schema
    kind = {**fields["kind"], "enum": [one for one in listed if one in kinds]}
    return {**schema, "properties": {**fields, "kind": kind}}


def only_what_is_opened(paths: dict[str, Any], schemas: dict[str, Any]) -> dict[str, Any]:
    """The schemas `paths` need, each with its opened fields alone. What an operation is sent with
    is whole: its kind is opened or it is not there. Filters that are closed leave `paths`, and a
    record names no kind that `paths` does not take."""
    sent: list[Any] = []
    for methods in paths.values():
        for route in methods.values():
            if "parameters" in route:
                route["parameters"] = [
                    asked for asked in route["parameters"]
                    if asked["in"] != "query" or asked["schema"].get(OPENED)]
            if route.get("x-nora-kind") == "operation":
                sent.append(route["requestBody"])
                kinds = frozenset(route["x-nora-operation-kinds"])
                for name in _reached(route["responses"], schemas):
                    schemas[name] = _of_these_kinds(schemas[name], kinds)
    whole = _reached(sent, schemas)
    schemas = {name: schema if name in whole else _opened_only(schema)
               for name, schema in schemas.items()}
    reached = _reached(paths, schemas)
    return {name: schema for name, schema in schemas.items() if name in reached}
