"""The one description of Nora's API is put together from every server's document, and the build
fails where two servers disagree (`scripts/api_contract.py`)."""

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from nora.domain.api import ContractName, Read, ReadRequest
from nora.web.v1 import (
    CollectionRoute,
    HealthPart,
    build_contract_document,
    measured_health_route,
)
from scripts.api_contract import (
    BRIDGES,
    COPIES,
    DisagreementError,
    put_together,
    read_part,
    read_parts,
    rendered,
)
from tests.web.api_part_example import NORA, MemberItem, MembersQuery

Document = dict[str, Any]
REF = "#/components/schemas/"


def _reference(name: str) -> Document:
    return {"application/json": {"schema": {"$ref": REF + name}}}


def _bridge(*, unsupported: tuple[str, ...] = ()) -> Document:
    """A small part: one collection asked for by a query, and an operation of two kinds."""
    def _kind(kind: str) -> Document:
        return {"type": "object", "properties": {"kind": {"const": kind}}}

    submit: Document = {
        "operationId": "submit_platform_operations", "x-nora-kind": "operation",
        "x-nora-contract": "platform", "x-nora-name": "platform_operations",
        "x-nora-callers": ["service"], "x-nora-operation-kinds": ["send", "vote"],
        "requestBody": {"required": True, "content": {"application/json": {"schema": {
            "oneOf": [{"$ref": REF + "ops.send"}, {"$ref": REF + "ops.vote"}],
            "discriminator": {"propertyName": "kind", "mapping": {
                "send": REF + "ops.send", "vote": REF + "ops.vote"}}}}}},
        "responses": {"200": {"description": "Ended.", "content": _reference("ops.result")}}}
    if unsupported:
        submit["x-nora-unsupported"] = list(unsupported)
    return {"openapi": "3.1.0", "paths": {
        "/v1/platform/operations": {"post": submit},
        "/v1/platform/own-accounts": {"get": {
            "operationId": "list_own_accounts", "x-nora-kind": "list",
            "x-nora-callers": ["service"], "x-nora-name": "own_accounts",
            "responses": {"200": {"description": "Read.", "content": _reference("Account")}}}},
    }, "components": {"schemas": {
        "ops.send": _kind("send"), "ops.vote": _kind("vote"),
        "ops.result": {"type": "object"}, "Account": {"type": "object"}}}}


def test_the_public_part_is_a_true_part_of_the_whole() -> None:
    whole, public = put_together(read_parts()), read_parts()["public-door"]
    for name, shape in public["components"]["schemas"].items():
        assert whole["components"]["schemas"][name] == shape
    for path, methods in public["paths"].items():
        for method, entry in methods.items():
            held = whole["paths"][path][method]
            assert "public-door" in held["x-nora-servers"]
            assert set(entry.get("x-nora-callers", ())) <= set(held.get("x-nora-callers", ()))
            assert set(entry.get("x-nora-operation-kinds", ())) <= set(
                held.get("x-nora-operation-kinds", ()))
            for answers in entry["responses"].values():
                for content in answers.get("content", {}).values():
                    assert str(content["schema"].get("$ref", "")) in str(held["responses"])


def test_one_contract_served_by_both_doors_holds_the_kinds_of_each() -> None:
    whole = put_together(read_parts())
    submit = whole["paths"]["/v1/intake/operations"]["post"]

    assert submit["x-nora-servers"] == ["public-door", "private-door"]
    assert {"message", "event"} <= set(submit["x-nora-operation-kinds"])
    body = submit["requestBody"]["content"]["application/json"]["schema"]
    assert set(body["discriminator"]["mapping"]) == set(submit["x-nora-operation-kinds"])
    assert len(body["oneOf"]) == len(submit["x-nora-operation-kinds"])


def test_a_kind_is_said_to_be_only_for_whom_some_server_takes_it_from() -> None:
    parts = read_parts()
    doors = {name: parts[name] for name in ("public-door", "private-door")}
    for order in itertools.permutations(doors):
        paths = put_together({name: doors[name] for name in order})["paths"]
        intake = paths["/v1/intake/operations"]["post"]
        assert intake["x-nora-callers"] == ["mcp", "operator", "person", "service"]
        callers = intake["x-nora-kind-callers"]
        assert set(callers) == set(intake["x-nora-operation-kinds"])
        assert (callers["message"], callers["event"], callers["correction"]) == (
            ["person"], ["service"], ["operator"])
        assert callers["stop"] == ["mcp", "person"]
        managed = paths["/v1/management/operations"]["post"]["x-nora-kind-callers"]
        assert (managed["set_setting"], managed["grant"]) == (["operator", "person"], ["person"])
    # Where every kind is for the same callers, the route alone says it.
    bridges = put_together(parts)["paths"]["/v1/platform/operations"]["post"]
    assert "x-nora-kind-callers" not in bridges


def test_the_bridges_are_one_entry_that_says_what_each_lacks() -> None:
    submit = put_together(read_parts())["paths"]["/v1/platform/operations"]["post"]

    assert submit["x-nora-servers"] == list(BRIDGES)
    assert submit["x-nora-unsupported"] == {
        server: own["unsupported"] for server, own in BRIDGES.items()}


def test_an_image_is_built_with_the_document_that_is_committed_for_its_server() -> None:
    for server, copy_of in COPIES.items():
        assert copy_of.read_text() == rendered(read_part(server)), "run `make api-contract`"


def test_two_servers_of_one_part_are_one_entry_that_says_what_each_lacks() -> None:
    whole = put_together({"first": _bridge(), "second": _bridge(unsupported=("vote",))})
    submit = whole["paths"]["/v1/platform/operations"]["post"]

    assert submit["x-nora-servers"] == ["first", "second"]
    assert submit["x-nora-unsupported"] == {"second": ["vote"]}
    assert submit["x-nora-operation-kinds"] == ["send", "vote"]
    assert submit["requestBody"] == _bridge()["paths"]["/v1/platform/operations"]["post"][
        "requestBody"]


def test_how_each_server_is_signed_in_to_is_said_of_its_own_routes() -> None:
    first, second = _bridge(), _bridge()
    first["security"], second["security"] = [{"session": []}], [{"service": []}]
    del second["paths"]["/v1/platform/own-accounts"]

    paths = put_together({"first": first, "second": second})["paths"]

    assert paths["/v1/platform/own-accounts"]["get"]["security"] == [{"session": []}]
    assert paths["/v1/platform/operations"]["post"]["security"] == [
        {"session": []}, {"service": []}]


def _with_health(document: Document) -> Document:
    """A bridge's document, with the health every server serves for itself."""
    route = measured_health_route(_measure, source="bridge")
    own = build_contract_document((route,))
    return {**document,
            "paths": {**document["paths"], **{
                path: entry for path, entry in own["paths"].items() if "health" in path}},
            "components": {"schemas": {
                **document["components"]["schemas"], **own["components"]["schemas"]}}}


async def _measure() -> tuple[datetime, tuple[HealthPart, ...]]:
    raise AssertionError("a document reads nothing")


def test_two_bridges_join_both_doors_in_any_order() -> None:
    doors = {server: read_part(server) for server in ("public-door", "private-door")}
    parts = {**doors, "first": _with_health(_bridge()),
             "second": _with_health(_bridge(unsupported=("vote",)))}
    for order in itertools.permutations(parts):
        whole = put_together({server: parts[server] for server in order})

        health = whole["paths"]["/v1/system/health"]["get"]
        assert set(health["x-nora-servers"]) == set(parts)
        assert health["x-nora-callers"] == ["mcp", "operator", "person", "service"]
        assert whole["paths"]["/v1/platform/operations"]["post"]["x-nora-unsupported"] == {
            "second": ["vote"]}
        assert sorted(str(form) for form in health["responses"]["200"]["content"][
            "application/json"]["schema"]["anyOf"]) == sorted(
                str({"$ref": REF + name}) for name in ("health.list", "measured_health.list"))


async def _nobody(_request: ReadRequest) -> Read[Any]:
    raise AssertionError("a document reads nothing")


def _asked_for(collection: str) -> Document:
    """The document of a server that serves one collection of `platform`, by a query."""
    return build_contract_document((CollectionRoute(
        contract=ContractName.PLATFORM, collection=collection, stable_name=collection,
        item_type=MemberItem, callers=NORA, query_body_type=MembersQuery, query_handler=_nobody,
        summary="List them."),))


def test_a_query_path_two_servers_share_says_what_each_of_them_lists() -> None:
    parts = {name: _asked_for(name) for name in ("rooms", "members")}
    for order in itertools.permutations(parts):
        query = put_together({name: parts[name] for name in order})["paths"][
            "/v1/platform/queries"]["post"]

        assert query["summary"] == "List members or rooms by what the body names."


def _another_shape(document: Document) -> None:
    document["components"]["schemas"]["Account"]["properties"] = {"id": {"type": "string"}}


def _another_answer(document: Document) -> None:
    document["paths"]["/v1/platform/own-accounts"]["get"]["parameters"] = [{"name": "limit"}]


def _another_name_for_a_kind(document: Document) -> None:
    schemas = document["components"]["schemas"]
    schemas["other.send"] = schemas.pop("ops.send")
    body = document["paths"]["/v1/platform/operations"]["post"]["requestBody"]["content"][
        "application/json"]["schema"]
    body["oneOf"][0] = {"$ref": REF + "other.send"}
    body["discriminator"]["mapping"]["send"] = REF + "other.send"


def _a_body_without_a_name(document: Document) -> None:
    body = document["paths"]["/v1/platform/operations"]["post"]["requestBody"]["content"][
        "application/json"]["schema"]
    body["oneOf"][0] = {"type": "object", "properties": {"kind": {"const": "send"}}}


def _one_name_for_two_routes(document: Document) -> None:
    paths = document["paths"]
    paths["/v1/platform/rooms"] = paths.pop("/v1/platform/own-accounts")


@pytest.mark.parametrize(("change", "message"), [
    (_another_shape, "`Account` has another shape"),
    (_another_answer, "describe it differently, in parameters"),
    (_another_name_for_a_kind, "`send` has two shapes"),
    (_a_body_without_a_name, "give each kind's a name"),
    (_one_name_for_two_routes, "are both called `list_own_accounts`"),
], ids=["a shape", "a filter", "a kind's name", "a body's name", "a route's name"])
def test_two_parts_that_disagree_are_not_put_together(
    change: Callable[[Document], None], message: str,
) -> None:
    other = copy.deepcopy(_bridge())
    change(other)

    with pytest.raises(DisagreementError, match=message):
        put_together({"first": _bridge(), "second": other})


def test_health_has_a_second_shape_only_for_callers_who_do_not_see_the_first() -> None:
    parts = read_parts()
    entry = put_together(parts)["paths"]["/v1/system/health"]["get"]
    assert entry["responses"]["200"]["content"]["application/json"]["schema"] == {"anyOf": [
        {"$ref": REF + "health.list"}, {"$ref": REF + "measured_health.list"}]}

    parts["public-door"]["paths"]["/v1/system/health"]["get"]["x-nora-callers"].append("operator")
    with pytest.raises(DisagreementError, match="one caller would find two shapes"):
        put_together(parts)
