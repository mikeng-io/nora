"""What `docs/design/api/conventions.md` «Names» asks of the contract document, as code.

`faults` reads a contract document and the design's tables and returns one sentence for each name
that is not the vocabulary's, saying what to do about it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from scripts.api_contract import PARTS, ROOT, put_together, read_parts

DESIGN = ROOT / "docs" / "design" / "api"

#: Every name that departs from the vocabulary, with the reason it must; one nothing needs any more
#: is a fault. `field Shape.field` covers its name, shape and choices, `shape Shape` the shape, and
#: `length contract/kind.field` and `id Shape.field` how long an id in a body and in its shape is.
EXCEPTIONS: dict[str, str] = {
    "id About.id": "a thread's address holds its unit and its row: it is as long as a cursor",
    "id PasskeyCreation.id": "the browser's own id for a passkey: WebAuthn lets it take 1023 bytes",
    "filter graph/holdings open": "the design's one exception: thousands of rows, asked for whole",
    "filter graph/holdings ids": "the design's one exception: rows are named to get their words",
    "field Holding.by": "the design's one exception: it points into the row's own `people`",
    "field HoldingDetail.by": "the design's one exception: it points into the row's own `people`",
    "field sign_in.app.request.code_challenge_method": "PKCE's own name of the one method taken",
    "field ThreadClosed.closed_by": "a row of the graph closes a matter, and its `by` is a person",
    "field calls.to_page.Line.by": "which of the two speaks, `person` or `nora`: it names nobody",
    "field live_passes.from_host.Said.by":
        "which of the two speaks, `person` or `nora`: it names nobody",
    "field live_passes.from_host.Open.person": "a service sends it, and names a person by id",
    "length intake/stop.subject": "a thread's address holds its unit and its anchor",
    "subject intake/message": "what is said is new: its line gets its id from this operation",
    "subject intake/save_place": "the place is new: it gets its id from this operation",
    "subject intake/event": "the event is new to Nora, and its envelope says what it is about",
    "subject platform/relink": "the account it links is signed out, so nothing names it",
    "filter platform/activity people": "one question for everybody it is asked about",
    "length platform/edit.subject": "a message's id is the platform's own, and may be longer",
    "length platform/react.subject": "a message's id is the platform's own, and may be longer",
    "length platform/withdraw.subject": "a message's id is the platform's own, and may be longer",
    "id QuotedMessage.id": "a message's id is the platform's own, and may be longer",
    "subject management/profile": "it is always about the caller",
    "subject management/add_unit": "the group is new: it gets its id from this operation",
    "subject management/add_space": "a server is added by its platform's id, and gets its own here",
    "subject management/add_room": "a room is added by its platform's id, and gets its own here",
    "subject management/add_notified_device": "the browser that asks: its device gets its id here",
    "subject management/turn_off_recognition": "it is always about the caller",
    "subject management/turn_on_recognition": "it is always about the caller",
    "subject management/acknowledge_recognition": "it is always about the caller",
    "subject management/turn_off_social_reading": "it is always about the caller",
    "subject management/turn_on_social_reading": "it is always about the caller",
    "subject music/pause": "it is about the unit's one list, which `unit` names",
    "subject music/resume": "it is about the unit's one list, which `unit` names",
    "field page_faults.report.kind": "JavaScript's own names of its errors",
    "field page_faults.report.language": "the web app's languages, by their standard tags",
    "field PageVisitRequest.method": "HTTP's own names of its methods",
    "read-back MessageOperationItem.reason": "only a message she took is recorded",
    "read-back BridgeEventItem.subject": "it names the recorded event by `event_id`",
    "read-back BridgeEventItem.outcome": "only an event she recorded is read back",
    "read-back BridgeEventItem.recorded_at": "only an event she recorded is read back",
    "reasons BridgeEventItem": "why an envelope is refused, as every bridge reads it today",
    "read-back MusicOperationItem.subject": "its record keeps no subject: a migration",
}

#: The names a published standard gives its own object, which passes through as it is. A shape is
#: that object, or a part of it, when it has one of the first names; then all of them pass in it.
STANDARDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "WebAuthn's credential: a browser makes it and the identity service reads it": (
        frozenset({"rawId", "clientDataJSON"}),
        frozenset({"rawId", "clientDataJSON", "attestationObject", "authenticatorData",
                   "userHandle", "public-key"}),
    ),
}

#: What the design's tables name and no route serves yet. It only shrinks: a name leaves it in the
#: pull request that builds it.
NOT_BUILT: frozenset[str] = frozenset({
    "collection computer/files", "collection computer/terminals",
    "collection graph/lessons", "collection graph/rooms", "collection graph/situations",
    "collection intake/unplaced-events",
    "collection management/connections", "collection management/passes",
    "collection management/settings", "collection management/usage",
    "collection presence/activity",
    "collection sources/comments", "collection sources/follow-requests",
    "collection sources/memberships", "collection sources/mentions", "collection sources/places",
    "collection sources/posts", "collection sources/profiles", "collection sources/stories",
    "collection voice/venue-sessions",
    "kind computer/browse", "kind computer/cancel", "kind computer/edit", "kind computer/import",
    "kind computer/run", "kind computer/write",
    "kind intake/correction", "kind intake/reading", "kind intake/roster_observation",
    "kind management/claim_account", "kind management/connect", "kind management/disconnect",
    "kind management/mark_agent", "kind management/pause_connection", "kind management/register",
    "kind management/rename_room",
    "kind management/resume_connection", "kind management/set", "kind management/set_nickname",
    "kind management/suspend", "kind management/unmark_agent", "kind management/unset",
    "kind sources/engage", "kind sources/publish", "kind sources/refresh", "kind sources/relate",
    "kind system/clear_halt", "kind system/maintain", "kind system/pause", "kind system/reload",
    "kind system/resume",
})

_FILTERS = frozenset({"unit", "room", "person", "resource", "within", "since", "until", "date",
                      "state", "cursor", "limit"})
_IDS = frozenset({"id", "subject", "unit", "room", "person", "resource", "within"})
_LONGEST_ID = 128
#: The contracts whose collections are asked for by a platform's own word (contracts.md «Between
#: Nora's own parts»).
_PLATFORM_WORDS = frozenset({"platform", "sources"})
_NO_PLURAL = frozenset({"activity", "health", "media", "people"})
#: Another word for something the vocabulary names already, and the word to use.
_OTHER_WORDS: Mapping[str, str] = {
    "display_name": "name", "q": "words", "query": "words", "search": "words",
    "person_id": "person", "person_name": "person", "user": "person", "user_id": "person",
    "owner": "person", "sender_id": "person", "person_ids": "people", "user_ids": "people",
    "room_id": "room", "room_name": "room", "room_ids": "rooms", "unit_id": "unit",
    "said_at": "sent_at", "updated_at": "changed_at", "modified_at": "changed_at",
    "said_by": "author` or `sent_by", "written_by": "author", "updated_by": "changed_by",
    "sha256": "hash", "mime_type": "media_type", "content_type": "media_type",
    "size_bytes": "size", "duration": "seconds",
}
_COLLECTION = re.compile(r"[a-z]+(-[a-z]+)*")
_WORD = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")
#: Said by a shape's name or by the field that holds it: what it stands for is a person or a room.
_PERSON_OR_ROOM = re.compile(
    r"by|(.*_)?(person|people|member|creator|author|holder|sender|speaker|user|owner|room)s?"
    r"|.*_by")
_OTHER_UNIT = re.compile(r".*_(ms|millis|minutes|hours|days|duration)")
_OTHER_PATHS = re.compile(r"/v1/(changes|contract)|/v1/sign-in/[a-z]+(-[a-z]+)*|/\.well-known/.+")
#: The shapes every answer has around its payload (conventions.md «Answers»), which are not a
#: resource's.
_ENVELOPE = frozenset({"ReadSourcePayload", "ScopePayload"})
_READ_BACK = ("id", "kind", "subject", "outcome", "reason", "recorded_at")

Schema = Mapping[str, Any]


def design_names(text: str) -> dict[str, dict[str, set[str]]]:
    """The collections and kinds in code type in `contracts.md`'s table of owners, by contract."""
    found: dict[str, dict[str, set[str]]] = {}
    rows = text.split("| contract | collections | operation kinds | owner |", 1)[1]
    contract = ""
    for row in rows.splitlines()[2:]:
        if not row.startswith("|"):
            break
        name, collections, kinds, _owner = (cell.strip() for cell in row.strip("|").split("|"))
        contract = name.strip("`") or contract
        held = found.setdefault(contract, {"collection": set(), "kind": set()})
        held["collection"].update(re.findall(r"`([^`]+)`", collections))
        held["kind"].update(re.findall(r"`([^`]+)`", kinds))
    return found


def design_outcomes(text: str) -> tuple[set[str], set[str]]:
    """The outcomes of a read and of an operation, from `conventions.md`'s two tables."""
    read, operation = (
        {word.replace(" ", "_") for word in re.findall(
            r"^\| \*\*([a-z ]+)\*\* \|", part.split("\n\n", 2)[1], re.MULTILINE)}
        for part in (text.split("A read ends in one of three outcomes:", 1)[1],
                     text.split("An operation ends in one of these outcomes:", 1)[1])
    )
    return read, operation


class _Reading:
    """One document held to the vocabulary: its faults, and the exceptions it needed."""

    def __init__(self, document: Mapping[str, Any], contracts: str, conventions: str) -> None:
        self._paths: Mapping[str, Any] = document["paths"]
        self._schemas: Mapping[str, Schema] = document["components"]["schemas"]
        self._table = design_names(contracts)
        self._read_outcomes, self._operation_outcomes = design_outcomes(conventions)
        self._asked = {
            ref for methods in self._paths.values() for operation in methods.values()
            if "requestBody" in operation
            for body in self._json_body(operation) for ref in self._refs(body)
        }
        self._held_by: dict[str, set[str]] = {}
        for schema in self._schemas.values():
            for field, value in schema.get("properties", {}).items():
                for ref in self._refs(value.get("items", value)):
                    self._held_by.setdefault(ref, set()).add(field)
        self._built: set[str] = set()
        self.faults: list[str] = []
        self.needed: set[str] = set()

    def _fault(self, where: str, what: str) -> None:
        self.faults.append(f"{where}: {what}")

    def _excepted(self, key: str) -> bool:
        if key in EXCEPTIONS:
            self.needed.add(key)
            return True
        return False

    def _unless_excepted(self, key: str, before: int) -> None:
        """Drop what was found since `before` when `key` is written down as an exception."""
        if len(self.faults) > before and self._excepted(key):
            del self.faults[before:]

    # What a schema says, through its references and its nullable forms.

    def _forms(self, schema: Schema) -> list[Schema]:
        """The non-null forms a value may take, each reference followed."""
        if ref := schema.get("$ref"):
            return self._forms(self._schemas[ref.rsplit("/", 1)[1]])
        several = schema.get("anyOf") or schema.get("oneOf")
        if several:
            return [form for part in several for form in self._forms(part)]
        return [] if schema.get("type") == "null" else [schema]

    @staticmethod
    def _refs(schema: Schema) -> list[str]:
        """The names of the shapes a value may take, itself or as its elements, null left out."""
        parts = schema.get("anyOf") or schema.get("oneOf") or [schema]
        return [part["$ref"].rsplit("/", 1)[1] if "$ref" in part else ""
                for part in parts if part.get("type") != "null"]

    def _is(self, schema: Schema, **wanted: str) -> bool:
        forms = self._forms(schema)
        return bool(forms) and all(
            all(form.get(key) == value for key, value in wanted.items()) for form in forms)

    def _fields_of(self, schema: Schema) -> Iterator[str]:
        """Every field name of a row, however deep, and that row's own."""
        seen: set[int] = set()
        waiting = [schema]
        while waiting:
            for form in self._forms(waiting.pop()):
                if id(form) in seen:
                    continue
                seen.add(id(form))
                for name, value in form.get("properties", {}).items():
                    yield name
                    waiting.append(value)
                if "items" in form:
                    waiting.append(form["items"])

    # The rules.

    def read(self) -> None:
        for path, methods in self._paths.items():
            self._path(path, methods)
            for method, operation in methods.items():
                self._operation(f"{method.upper()} {path}", operation)
        for name, schema in self._schemas.items():
            self._words(name, schema)
            if name not in _ENVELOPE and not self._wraps(schema):
                self._shape(name, schema)

    @staticmethod
    def _wraps(schema: Schema) -> bool:
        return {"outcome", "when", "from"} <= set(schema.get("properties", {}))

    def _known(self, contract: str, what: str, name: str, where: str) -> None:
        self._built.add(f"{what} {contract}/{name}")
        if name not in self._table.get(contract, {}).get(what, set()):
            self._fault(where, f"put the {what} `{name}` in contracts.md's table under "
                               f"`{contract}`, with its owner, or use the name it has there")

    def _path(self, path: str, methods: Mapping[str, Any]) -> None:
        if _OTHER_PATHS.fullmatch(path):
            return
        parts = path.strip("/").split("/")
        if len(parts) < 3 or parts[0] != "v1":
            self._fault(path, "a path is /v1/{contract}/{collection}, and nothing beside it")
            return
        contract, collection, rest = parts[1], parts[2], parts[3:]
        if collection in ("queries", "operations", "blobs"):
            fits: dict[str, list[list[str]]] = {
                "queries": [[]], "operations": [[], ["{id}"]], "blobs": [["{key}"]]}
            if rest not in fits[collection]:
                self._fault(path, f"`{collection}` has no path like this below it")
            return
        reported = not rest and [op.get("x-nora-kind") for op in methods.values()] == ["report"]
        if set(methods) != ({"post"} if reported else {"get"}):
            self._fault(path, "a collection is only read: a change is an operation")
        named = [collection, *rest[1:2]]
        if len(rest) > 3 or any(not part.startswith("{") for part in rest[::2]) or any(
                part.startswith("{") for part in named):
            self._fault(path, "a path is a collection, an id, one sub-collection and its id")
            return
        for name in named:
            if not _COLLECTION.fullmatch(name):
                self._fault(path, f"write `{name}` in lower case, its words joined by a hyphen")
            if name not in _NO_PLURAL and not any(
                    part.endswith("s") and not part.endswith("ss") for part in name.split("-")):
                self._fault(path, f"a collection is a plural noun, and `{name}` is not one")
            self._known(contract, "collection", name, path)

    def _operation(self, where: str, operation: Mapping[str, Any]) -> None:
        kind, contract = operation.get("x-nora-kind"), operation.get("x-nora-contract", "")
        allowed = self._operation_outcomes if kind == "operation" else self._read_outcomes
        for outcome in set(operation.get("x-nora-outcomes", ())) - allowed:
            self._fault(where, f"`{outcome}` is no outcome of conventions.md")
        if kind in ("list", "sub_list"):
            parameters = {p["name"]: p["schema"] for p in operation.get("parameters", ())
                          if p["in"] == "query"}
            self._filters(where, contract, operation, parameters)
        elif kind == "query":
            for body in self._bodies(operation):
                filters = {name: schema for name, schema in body["properties"].items()
                           if name not in ("collection", "words")}
                # A bridge and a reader are asked by the platform's own word for a thing instead.
                if "words" not in body["properties"] and contract not in _PLATFORM_WORDS:
                    self._fault(where, "the text a query looks for is `words`")
                asked = body["properties"]["collection"]["const"]
                self._filters(where, contract, operation, filters, asked)
                self._known(contract, "collection", asked, where)
        elif kind == "operation":
            for body in self._bodies(operation):
                self._submitted(where, contract, body)
        elif kind == "operation_record":
            self._read_back(where, operation)

    def _bodies(self, operation: Mapping[str, Any]) -> list[Schema]:
        return [form for body in self._json_body(operation) for form in self._forms(body)]

    @staticmethod
    def _json_body(operation: Mapping[str, Any]) -> list[Schema]:
        """The body's schema, or nothing for one that is not JSON, such as the bytes of a file."""
        content = operation["requestBody"]["content"]
        return [content["application/json"]["schema"]] if "application/json" in content else []

    def _filters(self, where: str, contract: str, operation: Mapping[str, Any],
                 parameters: Mapping[str, Schema], asked: str = "") -> None:
        answer = operation["responses"]["200"]["content"]["application/json"]["schema"]
        fields = {name for form in self._forms(answer)
                  for name in self._fields_of(form["properties"]["payload"])}
        collection = asked or operation.get("x-nora-collection", "")
        for name, schema in parameters.items():
            if name in _OTHER_WORDS:
                self._fault(where, f"call the filter `{name}` `{_OTHER_WORDS[name]}`")
            elif name not in _FILTERS | fields and not self._excepted(
                    f"filter {contract}/{collection} {name}"):
                self._fault(where, f"the filter `{name}` is neither one of conventions.md's nor "
                                   "the name of a field it filters")
            if name in ("since", "until") and not self._is(schema, format="date-time"):
                self._fault(where, f"`{name}` is an instant with its offset")
            if name == "date" and not self._is(schema, format="date"):
                self._fault(where, "`date` is one whole day, without a time")
            self._short_id(where, name, schema)

    def _short_id(self, where: str, name: str, schema: Schema) -> None:
        if name not in _IDS:
            return
        for form in self._forms(schema):
            bound = re.search(r"\{\d+,(\d+)\}\$$", form.get("pattern", ""))
            longest = form.get("maxLength", int(bound[1]) if bound else None)
            if form.get("format") == "uuid" or "enum" in form or "const" in form:
                continue
            if longest is None or longest > _LONGEST_ID:
                self._fault(where, f"the id `{name}` has at most {_LONGEST_ID} characters: say so")

    def _submitted(self, where: str, contract: str, body: Schema) -> None:
        fields = body["properties"]
        if not {"id", "kind"} <= set(fields) or "const" not in fields["kind"]:
            self._fault(where, "an operation's body has an `id` and one `kind`")
            return
        kind = fields["kind"]["const"]
        if not _WORD.fullmatch(kind):
            self._fault(where, f"write the kind `{kind}` in lower case joined by underscores")
        self._known(contract, "kind", kind, where)
        if "subject" not in fields and not self._excepted(f"subject {contract}/{kind}"):
            self._fault(where, f"what `{kind}` is about is its `subject`")
        for name, schema in fields.items():
            before = len(self.faults)
            self._short_id(f"{where} {kind}", name, schema)
            self._unless_excepted(f"length {contract}/{kind}.{name}", before)
            for shape in filter(None, self._refs(schema.get("items", schema))):
                for inner, value in self._schemas[shape].get("properties", {}).items():
                    before = len(self.faults)
                    self._short_id(f"{shape}.{inner}", inner, value)
                    self._unless_excepted(f"id {shape}.{inner}", before)

    def _read_back(self, where: str, operation: Mapping[str, Any]) -> None:
        envelope = operation["responses"]["200"]["content"]["application/json"]["schema"]
        for form in self._forms(envelope):
            for name in self._refs(form["properties"]["payload"]):
                fields = self._schemas[name]["properties"]
                for field in _READ_BACK:
                    if field not in fields and not self._excepted(f"read-back {name}.{field}"):
                        self._fault(where, f"what is read back, {name}, says its `{field}`")
                outcome = fields.get("outcome", {})
                for word in set(self._choices(outcome)) - self._operation_outcomes:
                    self._fault(where, f"`{word}` is no outcome of conventions.md")
                before = len(self.faults)
                for reason in self._choices(fields.get("reason", {})):
                    if reason.startswith("unknown_") or reason.endswith("_not_found"):
                        self._fault(where, f"call the reason `{reason}` `no_such_<thing>`")
                    if "conflict" in reason and reason != "operation_conflict":
                        self._fault(where, f"call the reason `{reason}` `operation_conflict`")
                self._unless_excepted(f"reasons {name}", before)

    def _choices(self, schema: Schema) -> Iterable[str]:
        for form in self._forms(schema):
            yield from form.get("enum", [form["const"]] if "const" in form else [])

    def _words(self, name: str, schema: Schema) -> None:
        """Every closed set, wherever it stands, and what a notice names."""
        standard = self._standard(schema)
        for field, value in schema.get("properties", {}).items():
            before = len(self.faults)
            pattern = _COLLECTION if field == "collection" else _WORD
            element = value.get("items", value) if value.get("type") == "array" else value
            for word in set(self._choices(element)) - standard:
                if not isinstance(word, str) or not pattern.fullmatch(word):
                    self._fault(f"{name}.{field}", f"write the choice `{word}` in lower case, "
                                                   "its words joined by underscores")
            self._unless_excepted(f"field {name}.{field}", before)
            if field == "collection" and "contract" in schema["properties"]:
                contract = schema["properties"]["contract"]["const"]
                for word in self._choices(value):
                    self._known(contract, "collection", word, name)
        before = len(self.faults)
        if "enum" in schema and any(not _WORD.fullmatch(str(w)) for w in schema["enum"]):
            self._fault(name, "write its choices in lower case, joined by underscores")
        self._unless_excepted(f"shape {name}", before)

    @staticmethod
    def _standard(schema: Schema) -> frozenset[str]:
        """The names a standard allows in this shape: none unless it is that standard's object."""
        fields = set(schema.get("properties", {}))
        return frozenset().union(*(names for marks, names in STANDARDS.values() if marks & fields))

    def _copies(self, name: str, fields: Mapping[str, Schema]) -> bool:
        # A row of its own collection, an `Item`, is the person or the room itself.
        if not {"id", "name"} <= set(fields) or name in ("PersonRef", "RoomRef") or (
                name.endswith("Item") or name in self._asked):
            return False
        own = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
        called = {own, *own.split("_"), *self._held_by.get(name, ())}
        return any(_PERSON_OR_ROOM.fullmatch(word) for word in called)

    def _shape(self, name: str, schema: Schema) -> None:
        fields = schema.get("properties", {})
        before = len(self.faults)
        if self._copies(name, fields):
            self._fault(name, "use `PersonRef` or `RoomRef` of nora.web.v1, not a copy of it; "
                              "what else is said of them stands beside it")
        self._unless_excepted(f"shape {name}", before)
        standard = self._standard(schema)
        for field, value in fields.items():
            before = len(self.faults)
            self._field(name, field, value, standard)
            self._unless_excepted(f"field {name}.{field}", before)

    def _field(self, name: str, field: str, value: Schema, standard: frozenset[str]) -> None:
        where = f"{name}.{field}"
        if not _WORD.fullmatch(field) and field not in standard:
            self._fault(where, "a field is in lower case, its words joined by underscores")
        if field in _OTHER_WORDS:
            self._fault(where, f"call it `{_OTHER_WORDS[field]}`")
            return
        if _OTHER_UNIT.fullmatch(field) and self._forms(value)[0].get("type") in (
                "integer", "number"):
            self._fault(where, "a length of time is a number of `seconds`")
        self._instant(where, field, value)
        if name not in self._asked:  # what a caller sends names a person or a room by id
            self._reference(where, field, value)

    def _instant(self, where: str, field: str, value: Schema) -> None:
        named = field in ("at", "since", "until") or field.endswith("_at")
        instant = self._is(value, format="date-time")
        if named and not instant:
            self._fault(where, "`at`, `since`, `until` and `<what>_at` are instants with their "
                               "offset; a length of time is `seconds`")
        if instant and not named:
            self._fault(where, "call an instant `<what happened>_at`, or `since` and `until`")

    def _reference(self, where: str, field: str, value: Schema) -> None:
        if field in ("people", "rooms", "members"):
            wanted = "RoomRef" if field == "rooms" else "PersonRef"
            elements = [ref for form in self._forms(value) for ref in self._refs(
                form.get("items", {}))]
            if not elements or set(elements) != {wanted}:
                self._fault(where, f"`{field}` is a list of `{wanted}`")
        elif field in ("person", "by") or field.endswith("_by"):
            if set(self._refs(value)) != {"PersonRef"}:
                self._fault(where, "a person is a `PersonRef`, an id with a name, or null")
        elif field == "room":
            if set(self._refs(value)) != {"RoomRef"}:
                self._fault(where, "a room is a `RoomRef`, an id with a name, or null")
        elif field == "author":
            if not set(self._choices(value)) or not set(self._choices(value)) <= {"nora", "person"}:
                self._fault(where, "`author` is `nora` or `person`; who it was is a person")
        elif field == "source":
            if not all("kind" in form.get("properties", {}) for form in self._forms(value)):
                self._fault(where, "a `source` is an object told apart by its `kind`")

    def complete(self) -> None:
        """What the design's tables name is built, or listed as not built."""
        table = {f"{what} {contract}/{name}" for contract, held in self._table.items()
                 for what, names in held.items() for name in names}
        missing = table - self._built
        for name in sorted(missing - NOT_BUILT):
            self._fault(name, "contracts.md names it and the document does not: correct the name, "
                              "or list it in NOT_BUILT until its route is there")
        for name in sorted(NOT_BUILT - missing):
            self._fault(name, "it is built or no longer in contracts.md: take it off NOT_BUILT")


def faults(
    document: Mapping[str, Any], *, contracts: str | None = None, conventions: str | None = None,
    part: bool = False,
) -> list[str]:
    """One sentence for each name in `document` that is not the vocabulary's. Of one server's
    `part`, what it leaves out of the design's tables is no fault."""
    reading = _Reading(
        document,
        (DESIGN / "contracts.md").read_text() if contracts is None else contracts,
        (DESIGN / "conventions.md").read_text() if conventions is None else conventions,
    )
    reading.read()
    if part:
        return reading.faults
    reading.complete()
    unused = [f"{key}: nothing needs this exception any more: remove it"
              for key in sorted(set(EXCEPTIONS) - reading.needed)]
    return [*reading.faults, *unused]


def served_document() -> dict[str, Any]:
    """The contract document as the public door serves it, which the portal's copy is held to."""
    document: dict[str, Any] = json.loads(PARTS["public-door"].read_text())
    return document


def whole_document() -> dict[str, Any]:
    """The one description of Nora's API, put together from every server's document."""
    return put_together(read_parts())
