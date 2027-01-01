"""Put the one description of Nora's API together from every server's committed contract document
(docs/design/api/README.md «One standard, many servers»).

usage: python -m scripts.api_contract            # print it, or say which two servers disagree
       python -m scripts.api_contract --copies   # write each copy an image is built with
"""

from __future__ import annotations

import copy
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

_CONTRACTS = ROOT / "nora" / "web" / "contract"
#: What each bridge's document says of it alone: what it is, what it does not offer, and the
#: document of what it serves of another contract `beside`.
BRIDGES: dict[str, dict[str, Any]] = json.loads(
    (_CONTRACTS / "platform-bridges.json").read_text())

#: Each server's own document, committed beside what is built from it. A new server is one more
#: entry; the bridges serve one document, but for `BRIDGES`.
PARTS: dict[str, Path] = {
    "public-door": ROOT / "portal" / "contract" / "v1.json",
    "private-door": _CONTRACTS / "private.json",
    "voice-controller": ROOT / "deploy" / "voice-sidecar" / "contract.json",
    **dict.fromkeys(BRIDGES, _CONTRACTS / "platform.json"),
}

#: The document of a server whose image is built from its own directory alone, beside its code.
COPIES: dict[str, Path] = {
    "instagram-bridge": ROOT / "deploy/instagram-bridge/internal/transport/http/contract.json",
}

#: A path that says one thing to people and another to Nora's own network, with the word its second
#: shapes are named by and the reason: the design gives the two different answers
#: (docs/design/api/contracts.md «Reading»). Everywhere else one path has one shape.
TWO_SHAPES: dict[str, tuple[str, str]] = dict.fromkeys(
    ("/v1/system/health", "/v1/system/health/{id}"),
    ("measured", "people read what she recorded of herself, the operator and her services what "
                 "the process that is asked measures"))

#: What several servers may each serve a share of, by contract; the whole holds all of it.
_SHARED = frozenset({"operation", "operation_record", "query"})
_OPENED = "x-nora-mcp"
#: What says who serves or may ask, never what a route means.
_ABOUT_CALLERS = frozenset({
    "x-nora-callers", "x-nora-kind-callers", "x-nora-servers", "security", _OPENED})
_REF = "#/components/schemas/"

Json = dict[str, Any]


class DisagreementError(ValueError):
    """Two servers' documents give one name to two things, or two names to one."""


def _refs(value: Any) -> Iterator[Json]:
    """Every object that points at a schema, however deep."""
    if isinstance(value, dict):
        if isinstance(value.get("$ref"), str) and value["$ref"].startswith(_REF):
            yield value
        for part in value.values():
            yield from _refs(part)
    elif isinstance(value, list):
        for part in value:
            yield from _refs(part)


def _renamed(document: Mapping[str, Any]) -> Json:
    """`document`, the answers of its second shapes named apart from those people read."""
    own = copy.deepcopy(dict(document))
    schemas = own["components"]["schemas"]
    for path, (word, _reason) in TWO_SHAPES.items():
        entry = own["paths"].get(path, {}).get("get")
        if entry is None or "person" in entry["x-nora-callers"]:
            continue
        answer = entry["responses"]["200"]["content"]["application/json"]["schema"]
        old = answer["$ref"].removeprefix(_REF)
        new = f"{word}_{old}"
        schemas[new] = schemas.pop(old)
        for ref in _refs(own):
            if ref["$ref"] == _REF + old:
                ref["$ref"] = _REF + new
    return own


def _forms(schema: Json) -> list[Json]:
    found: list[Json] = schema.get("oneOf") or schema.get("anyOf") or [schema]
    return found


def _together(held: list[Any], new: list[Any]) -> list[Any]:
    return [*held, *(one for one in new if one not in held)]


def _kind(schemas: Json, form: Json) -> str | None:
    """The operation kind or the queried collection one body is for."""
    if "$ref" not in form:
        raise DisagreementError("a body is written where it is used: give each kind's a name")
    fields = schemas[form["$ref"].removeprefix(_REF)]["properties"]
    said: str | None = (fields.get("kind") or fields.get("collection") or {}).get("const")
    return said


def _body(where: str, schemas: Json, held: Json, new: Json) -> Json:
    """The bodies of both, one for each kind; a kind both take has one shape."""
    forms = _together(_forms(held), _forms(new))
    mapping: dict[str, str] = {}
    for form in forms:
        kind = _kind(schemas, form) or form["$ref"]
        if mapping.setdefault(kind, form["$ref"]) != form["$ref"]:
            raise DisagreementError(f"{where}: `{kind}` has two shapes, {mapping[kind]} and "
                                    f"{form['$ref']}: name and shape it once")
    if len(forms) == 1:
        return forms[0]
    discriminator = held.get("discriminator") or new.get("discriminator") or {
        "propertyName": "kind"}
    return {"oneOf": forms} if "/queries" in where else {
        "oneOf": forms, "discriminator": {**discriminator, "mapping": mapping}}


def _responses(held: Json, new: Json) -> Json:
    """Every answer of either: where both give one status, any of their shapes."""
    both = copy.deepcopy(held)
    for status, answer in new.items():
        if status not in both:
            both[status] = answer
            continue
        for media, content in answer.get("content", {}).items():
            mine = both[status].setdefault("content", {}).setdefault(media, content)
            forms = _together(_forms(mine["schema"]), _forms(content["schema"]))
            mine["schema"] = forms[0] if len(forms) == 1 else {"anyOf": forms}
    return both


def _joined(where: str, schemas: Json, held: Json, new: Json) -> Json:
    """One route's entry from two servers that each serve a share of it."""
    both = {**new, **held, "responses": _responses(held["responses"], new["responses"])}
    if "requestBody" in held:
        body, other = (entry["requestBody"]["content"]["application/json"]["schema"]
                       for entry in (held, new))
        both["requestBody"] = {"required": True, "content": {"application/json": {
            "schema": _body(where, schemas, body, other)}}}
    for key in ("x-nora-operation-kinds", "x-nora-fresh-proof", "x-nora-collections"):
        if key in held or key in new:
            both[key] = _together(held.get(key, []), new.get(key, []))
    if held["x-nora-kind"] == "query" and held.get("summary") != new.get("summary"):
        both["summary"] = (f"List {' or '.join(sorted(both['x-nora-collections']))} "
                           "by what the body names.")
    if held.get("x-nora-name") != new.get("x-nora-name"):
        name = f"{held['x-nora-contract']}_operations"
        verb = held["operationId"].split("_", 1)[0]
        both |= {"x-nora-name": name, "operationId": f"{verb}_{name}"}
    return both


def _kind_callers(held: Json, new: Json) -> dict[str, list[str]]:
    """Whom each kind is for by both; nothing where all are for the same callers."""
    both: dict[str, set[str]] = {}
    for entry in (held, new):
        for kind in entry.get("x-nora-operation-kinds", ()):
            both.setdefault(kind, set()).update(
                entry.get("x-nora-kind-callers", {}).get(kind, entry["x-nora-callers"]))
    apart = len({frozenset(callers) for callers in both.values()}) > 1
    return {kind: sorted(callers) for kind, callers in both.items()} if apart else {}


def _meaning(entry: Json) -> Json:
    return {key: value for key, value in entry.items() if key not in _ABOUT_CALLERS}


def _route(where: str, path: str, schemas: Json, held: Json, new: Json) -> Json:
    shared = held["x-nora-kind"] == new["x-nora-kind"] in _SHARED
    if shared or (path in TWO_SHAPES and held["responses"]["200"] != new["responses"]["200"]):
        both = _joined(where, schemas, held, new)
    elif _meaning(held) != _meaning(new):
        differing = sorted(key for key in {*_meaning(held), *_meaning(new)}
                           if held.get(key) != new.get(key))
        raise DisagreementError(f"{where}: two servers describe it differently, in "
                                f"{', '.join(differing)}")
    else:
        both = dict(held)
    both["x-nora-callers"] = sorted({*held["x-nora-callers"], *new["x-nora-callers"]})
    both.pop("x-nora-kind-callers", None)
    if apart := _kind_callers(held, new):
        both["x-nora-kind-callers"] = apart
    if opened := [entry[_OPENED] for entry in (held, new) if _OPENED in entry]:
        # Of an operation route the kinds that are open, and of any other that it is.
        both[_OPENED] = opened[0] if opened[0] is True else [
            *dict.fromkeys(kind for kinds in opened for kind in kinds)]
    if "security" in held or "security" in new:
        both["security"] = _together(held.get("security", []), new.get("security", []))
    return both


def _own_answers(whole: Json, server: str, part: Json) -> None:
    """Name `server`'s answers its own where they are named by a path several owners share."""
    schemas, known = part["components"]["schemas"], whole["components"]["schemas"]
    for methods in part["paths"].values():
        for entry in methods.values():
            if entry.get("x-nora-kind") != "operation" or "description" not in entry:
                continue
            for word in ("result", "record"):
                old = f"{entry['x-nora-name']}.{word}"
                if known.get(old, schemas[old]) == schemas[old]:
                    continue
                new = f"{server.replace('-', '_')}_{old}"
                schemas[new] = schemas.pop(old)
                for ref in _refs(part):
                    if ref["$ref"] == _REF + old:
                        ref["$ref"] = _REF + new


def _add(whole: Json, server: str, document: Mapping[str, Any]) -> None:
    part = _renamed(document)
    _own_answers(whole, server, part)
    for group, named in part["components"].items():
        known = whole["components"].setdefault(group, {})
        for name, shape in named.items():
            if known.setdefault(name, shape) != shape:
                raise DisagreementError(f"{server}: `{name}` has another shape in another part")
    for tag in part.get("tags", ()):
        tags = whole.setdefault("tags", [])
        if tag not in tags:
            if any(tag["name"] == known["name"] for known in tags):
                raise DisagreementError(f"{server}: the tag `{tag['name']}` says something else")
            tags.append(tag)
    for path, methods in part["paths"].items():
        for method, entry in methods.items():
            where = f"{method.upper()} {path}"
            if "security" in part:  # how this server is signed in to, which others need not share
                entry.setdefault("security", part["security"])
            unsupported = entry.pop("x-nora-unsupported", None)
            entries = whole["paths"].setdefault(path, {})
            held = entries.get(method)
            servers = [*(held or {}).get("x-nora-servers", []), server]
            lacking = dict((held or {}).get("x-nora-unsupported", {}))
            if held is not None and "x-nora-callers" in entry:
                entry = _route(where, path, whole["components"]["schemas"], held, entry)
            entries[method] = {**entry, "x-nora-servers": servers}
            if unsupported:
                lacking[server] = unsupported
            if lacking:
                entries[method]["x-nora-unsupported"] = lacking


def _one_shape_each(parts: Mapping[str, Mapping[str, Any]]) -> None:
    """At a path of two shapes, whoever finds the people's never finds the other."""
    for path in TWO_SHAPES:
        callers = [set(document["paths"][path]["get"]["x-nora-callers"])
                   for document in parts.values() if path in document["paths"]]
        peoples = set().union(*(asked for asked in callers if "person" in asked))
        if any(asked & peoples for asked in callers if "person" not in asked):
            raise DisagreementError(f"GET {path}: one caller would find two shapes there")


def put_together(parts: Mapping[str, Mapping[str, Any]]) -> Json:
    """The one description, or `DisagreementError` where two parts name or shape a thing apart.
    Each route says in `x-nora-servers` who serves it, and what one of them does not offer."""
    whole: Json = {"openapi": "3.1.0", "info": {"title": "Nora API", "version": "1"},
                   "paths": {}, "components": {"schemas": {}}}
    _one_shape_each(parts)
    for server, document in parts.items():
        _add(whole, server, document)
    named: dict[str, str] = {}
    for path, methods in whole["paths"].items():
        for method, entry in methods.items():
            where = f"{method.upper()} {path}"
            if (other := named.setdefault(entry["operationId"], where)) != where:
                raise DisagreementError(
                    f"{where} and {other} are both called `{entry['operationId']}`")
    return whole


def read_part(server: str) -> Json:
    """The document `server` is committed to serve."""
    document: Json = json.loads(PARTS[server].read_text())
    if server in BRIDGES:
        own = BRIDGES[server]
        document["info"]["description"] = own["about"]
        document["paths"]["/v1/platform/operations"]["post"]["x-nora-unsupported"] = sorted(
            own["unsupported"])
        if "beside" in own:
            beside = json.loads((_CONTRACTS / own["beside"]).read_text())
            document["paths"] |= beside["paths"]
            document["components"]["schemas"] |= beside["components"]["schemas"]
            *tags, door = document["tags"]
            document["tags"] = [*tags, *beside["tags"], door]
    return document


def read_parts() -> dict[str, Json]:
    """Every server's committed document."""
    return {server: read_part(server) for server in PARTS}


def rendered(document: Mapping[str, Any]) -> str:
    """A contract document as it is committed."""
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def main(arguments: Sequence[str] = ()) -> int:
    if list(arguments) == ["--copies"]:
        for server, copy_of in COPIES.items():
            copy_of.write_text(rendered(read_part(server)))
        return 0
    try:
        print(rendered(put_together(read_parts())), end="")
    except DisagreementError as exc:
        print(f"api_contract: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
