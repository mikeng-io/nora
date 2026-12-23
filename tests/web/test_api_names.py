"""The served contract document speaks the one vocabulary of `docs/design/api/conventions.md`, and
each of its rules fails on a document that breaks it."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from tests.web.api_names import DESIGN, EXCEPTIONS, faults, served_document

Document = dict[str, Any]


def test_the_contract_document_speaks_one_vocabulary() -> None:
    assert faults(served_document()) == []


def _fields(document: Document, name: str) -> dict[str, Any]:
    fields: dict[str, Any] = document["components"]["schemas"][name]["properties"]
    return fields


def _rename(name: str, old: str, new: str) -> Callable[[Document], None]:
    def _break(document: Document) -> None:
        fields = _fields(document, name)
        fields[new] = fields.pop(old)
    return _break


def _put(name: str, field: str, schema: dict[str, Any]) -> Callable[[Document], None]:
    def _break(document: Document) -> None:
        _fields(document, name)[field] = schema
    return _break


def _move(old: str, new: str) -> Callable[[Document], None]:
    def _break(document: Document) -> None:
        document["paths"][new] = document["paths"].pop(old)
    return _break


def _parameter(path: str, old: str, **changed: Any) -> Callable[[Document], None]:
    def _break(document: Document) -> None:
        parameters = document["paths"][path]["get"]["parameters"]
        next(p for p in parameters if p["name"] == old).update(changed)
    return _break


def _outcome(document: Document) -> None:
    document["paths"]["/v1/graph/claims"]["get"]["x-nora-outcomes"].append("missing")


def _changed_by_post(document: Document) -> None:
    methods = document["paths"]["/v1/graph/claims"]
    methods["post"] = copy.deepcopy(methods["get"])


def _report_that_is_read(document: Document) -> None:
    methods = document["paths"]["/v1/system/page-faults"]
    methods["get"] = copy.deepcopy(document["paths"]["/v1/graph/claims"]["get"])


def _own_person(document: Document) -> None:
    schemas = document["components"]["schemas"]
    schemas["MusicPerson"] = copy.deepcopy(schemas["PersonRef"])


def _more_of_a_person(document: Document) -> None:
    schemas = document["components"]["schemas"]
    schemas["Singer"] = copy.deepcopy(schemas["PersonRef"])
    schemas["Singer"]["properties"]["picture"] = _TEXT
    _fields(document, "MusicSongItem")["holder"] = {"$ref": "#/components/schemas/Singer"}


def _notice(document: Document) -> None:
    _fields(document, "changes.graph_notice")["collection"]["enum"].append("beliefs")


_TEXT = {"type": "string"}
_NUMBER = {"type": "integer"}
_INSTANT = {"type": "string", "format": "date-time"}
_TEXTS = {"type": "array", "items": _TEXT}

BROKEN: dict[str, tuple[Callable[[Document], None], str]] = {
    "a path outside the contracts": (
        _move("/v1/graph/claims", "/claims"), "/v1/{contract}/{collection}"),
    "a verb below a resource": (
        _move("/v1/graph/threads/{id}", "/v1/graph/threads/{id}/stop"), "a plural noun"),
    "three levels of collections": (
        _move("/v1/files/documents/{id}/revisions/{n}",
              "/v1/files/documents/{id}/revisions/{n}/pictures"), "one sub-collection and its id"),
    "a path below an operation": (
        _move("/v1/music/operations/{id}", "/v1/music/operations/{id}/list"), "no path like this"),
    "one of a thing": (_move("/v1/graph/claims", "/v1/graph/claim"), "a plural noun"),
    "words of a collection not joined by a hyphen": (
        _move("/v1/graph/claims", "/v1/graph/own_claims"), "joined by a hyphen"),
    "a collection that is changed by a method": (_changed_by_post, "a change is an operation"),
    "a report that is read as well": (_report_that_is_read, "a change is an operation"),
    "a collection the design does not name": (
        _move("/v1/graph/claims", "/v1/graph/beliefs"),
        "put the collection `beliefs` in contracts.md's table under `graph`"),
    "a collection under another contract": (
        _move("/v1/presence/positions", "/v1/files/positions"),
        "put the collection `positions` in contracts.md's table under `files`"),
    "a notice of a collection the design does not name": (
        _notice, "put the collection `beliefs` in contracts.md's table"),
    "another word for the text looked for, in a query": (
        _rename("documents.query", "words", "query"), "is `words`"),
    "another word for the text looked for, as a filter": (
        _parameter("/v1/graph/threads", "unit", name="q"), "call the filter `q` `words`"),
    "a filter that names no field": (
        _parameter("/v1/graph/threads", "unit", name="chosen"), "the filter `chosen` is neither"),
    "a filter that is no instant": (
        _parameter("/v1/graph/holdings", "since", schema=_TEXT), "`since` is an instant"),
    "an id of any length": (
        _parameter("/v1/graph/threads", "unit", schema=_TEXT), "at most 128 characters"),
    "an id that is too long": (
        _parameter("/v1/graph/threads", "unit", schema={"type": "string", "maxLength": 200}),
        "at most 128 characters"),
    "an id of a body that is too long": (
        _put("intake_operations.dispute", "subject", {"type": "string", "maxLength": 256}),
        "the id `subject` has at most 128"),
    "an id inside a body's own shape that is too long": (
        _put("ReplyTo", "unit", {"type": "string", "maxLength": 256}),
        "ReplyTo.unit: the id `unit` has at most 128"),
    "another word for a name": (_rename("IdentityItem", "name", "display_name"), "call it `name`"),
    "a person of a route's own": (_own_person, "use `PersonRef` or `RoomRef`"),
    "a person of a route's own that says more": (
        _more_of_a_person, "Singer: use `PersonRef` or `RoomRef`"),
    "a user's id": (_put("ThreadItem", "user_id", _TEXT), "call it `person`"),
    "a sender's id": (_put("ThreadItem", "sender_id", _TEXT), "call it `person`"),
    "an owner": (_put("ThreadItem", "owner", _TEXT), "call it `person`"),
    "ids of people": (_put("ThreadItem", "person_ids", _TEXTS), "call it `people`"),
    "ids of rooms": (_put("ThreadItem", "room_ids", _TEXTS), "call it `rooms`"),
    "rooms by name alone": (_put("ThreadItem", "rooms", _TEXTS), "a list of `RoomRef`"),
    "members by name alone": (_put("ThreadItem", "members", _TEXTS), "a list of `PersonRef`"),
    "a day that is an instant": (
        _parameter("/v1/graph/threads", "unit", name="date", schema=_INSTANT), "one whole day"),
    "a standard's name in a shape that is not its object": (
        _put("ThreadItem", "userHandle", _TEXT), "ThreadItem.userHandle: a field is in lower"),
    "a bare id of a person": (
        _rename("PositionItem", "person", "person_id"), "call it `person`"),
    "a person by name alone": (_put("PositionItem", "person", _TEXT), "is a `PersonRef`"),
    "whoever did it by name alone": (_put("DocumentItem", "created_by", _TEXT), "is a `PersonRef`"),
    "people by name alone": (
        _put("ThreadItem", "people", _TEXTS), "a list of `PersonRef`"),
    "a room by name alone": (_put("ThreadItem", "room", _TEXT), "a room is a `RoomRef`"),
    "a person who is a room": (
        _put("PositionItem", "person", {"$ref": "#/components/schemas/RoomRef"}),
        "is a `PersonRef`"),
    "an author by name": (_put("MessageItem", "author", _TEXT), "`author` is `nora` or `person`"),
    "another word for an instant": (
        _rename("DocumentItem", "changed_at", "updated_at"), "call it `changed_at`"),
    "an instant with no such name": (
        _put("SessionItem", "expiry", _INSTANT), "call an instant `<what happened>_at`"),
    "an instant that is a number": (
        _put("SessionItem", "opened_at", _NUMBER), "are instants with their offset"),
    "a length of time in another unit": (
        _put("MusicSongItem", "length_ms", _NUMBER), "a number of `seconds`"),
    "a source without its kind": (_put("ClaimItem", "source", _TEXT), "told apart by its `kind`"),
    "a field in another case": (_put("RoomItem", "unitName", _TEXT), "a field is in lower case"),
    "a choice in another case": (
        _put("ClaimItem", "state", {"type": "string", "enum": ["Current"]}),
        "write the choice `Current` in lower case"),
    "an operation with two ways to say what": (
        _rename("music_operations.add", "subject", "song"), "what `add` is about is its `subject`"),
    "an operation without an identity": (
        lambda d: _fields(d, "music_operations.add").pop("id"), "has an `id` and one `kind`"),
    "a kind the design does not name": (
        _put("music_operations.add", "kind", {"type": "string", "const": "queue_up"}),
        "put the kind `queue_up` in contracts.md's table under `music`"),
    "a kind in another case": (
        _put("music_operations.add", "kind", {"type": "string", "const": "queue-up"}),
        "joined by underscores"),
    "a read-back that does not say what it was about": (
        lambda d: _fields(d, "DocumentOperationItem").pop("subject"), "says its `subject`"),
    "an outcome of its own, read back": (
        _put("DocumentOperationItem", "outcome", {"type": "string", "enum": ["done"]}),
        "`done` is no outcome"),
    "an outcome of its own, of a read": (_outcome, "`missing` is no outcome"),
    "another word for what does not exist": (
        _put("DocumentOperationItem", "reason", {"type": "string", "enum": ["unknown_document"]}),
        "`no_such_<thing>`"),
    "another word for a conflict": (
        _put("DocumentOperationItem", "reason", {"type": "string", "enum": ["id_conflict"]}),
        "`operation_conflict`"),
}


@pytest.mark.parametrize(("break_it", "said"), BROKEN.values(), ids=BROKEN)
def test_a_document_that_breaks_a_rule_is_told_what_to_do(
    break_it: Callable[[Document], None], said: str,
) -> None:
    document = served_document()
    break_it(document)

    assert any(said in fault for fault in faults(document))


def test_a_name_the_design_adds_is_built_or_listed() -> None:
    contracts = (DESIGN / "contracts.md").read_text().replace("`threads`", "`threads`, `moods`")

    assert faults(served_document(), contracts=contracts) == [
        "collection graph/moods: contracts.md names it and the document does not: correct the "
        "name, or list it in NOT_BUILT until its route is there"]


def test_a_name_that_is_built_leaves_the_list_of_those_that_are_not() -> None:
    document = served_document()
    document["paths"]["/v1/presence/activity"] = document["paths"]["/v1/presence/positions"]

    assert faults(document) == [
        "collection presence/activity: it is built or no longer in contracts.md: take it off "
        "NOT_BUILT"]


def test_an_exception_that_nothing_needs_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(EXCEPTIONS, "filter graph/claims mood", "a habit")

    assert faults(served_document()) == [
        "filter graph/claims mood: nothing needs this exception any more: remove it"]


def _place_with_a_name(document: Document) -> None:
    schemas = document["components"]["schemas"]
    schemas["EventPlace"] = copy.deepcopy(schemas["PersonRef"])
    _fields(document, "ThreadItem")["place"] = {"$ref": "#/components/schemas/EventPlace"}


def _passkey(document: Document) -> None:
    document["components"]["schemas"] |= {
        "Passkey": {"type": "object", "properties": {
            "id": _TEXT, "rawId": _TEXT, "type": {"type": "string", "const": "public-key"},
            "response": {"$ref": "#/components/schemas/PasskeyResponse"}}},
        "PasskeyResponse": {"type": "object", "properties": {
            "clientDataJSON": _TEXT, "attestationObject": _TEXT}},
    }


def _bytes_sent(document: Document) -> None:
    methods = document["paths"]["/v1/files/blobs/{key}"]
    methods["put"] = {**copy.deepcopy(methods["get"]), "x-nora-kind": "operation", "requestBody": {
        "content": {"application/octet-stream": {"schema": {"type": "string"}}}}}
    methods["put"]["x-nora-outcomes"] = ["complete"]


@pytest.mark.parametrize("add", [
    _place_with_a_name, _passkey, _bytes_sent,
    _parameter("/v1/graph/threads", "unit", name="date",
               schema={"type": "string", "format": "date"}),
], ids=["a place's id and name", "WebAuthn's own names", "a body that is not JSON", "a day"])
def test_what_the_vocabulary_allows_is_no_fault(add: Callable[[Document], None]) -> None:
    document = served_document()
    add(document)

    assert faults(document) == []


@pytest.mark.parametrize(("break_it", "key"), [
    (_own_person, "shape MusicPerson"),
    (_put("ThreadItem", "owner", _TEXT), "field ThreadItem.owner"),
    (_put("ClaimItem", "tone", {"type": "string", "enum": ["Warm"]}), "field ClaimItem.tone"),
    (_put("ReplyTo", "unit", {"type": "string", "maxLength": 256}), "id ReplyTo.unit"),
], ids=["a shape", "a field", "a choice", "an id"])
def test_an_exception_that_is_written_down_holds(
    break_it: Callable[[Document], None], key: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = served_document()
    break_it(document)
    assert len(faults(document)) == 1

    monkeypatch.setitem(EXCEPTIONS, key, "a reason")
    assert faults(document) == []
