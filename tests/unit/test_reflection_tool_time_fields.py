"""The reflection's save tools tell her what a time must look like."""

from tests.tool_view import _wake_specs


def _fields(schema: dict, name: str) -> list[dict]:
    owners = (schema, *schema.get("$defs", {}).values())
    return [owner["properties"][name] for owner in owners if name in owner.get("properties", {})]


def test_every_time_field_she_saves_names_its_format():
    specs = _wake_specs()
    for tool, names in (
        ("graph_propose", ("valid_from", "valid_to", "window_end")),
        ("graph_commit", ("deadline", "review_time", "at", "until")),
    ):
        schema = specs[tool]["inputSchema"]["json"]
        for name in names:
            fields = _fields(schema, name)
            assert fields, (tool, name)
            described = [field.get("description", "") for field in fields]
            assert all("ISO time with offset" in text for text in described), (tool, name)


def test_whoever_saves_or_revises_a_claim_has_to_say_what_it_is_about():
    schema = _wake_specs()["graph_propose"]["inputSchema"]["json"]
    owners = [owner for owner in schema["$defs"].values()
              if "entities" in owner.get("properties", {})]
    assert len(owners) == 2, "one that creates a claim and one that revises it"
    for owner in owners:
        assert "entities" in owner["required"]
        assert "an empty list when" in owner["properties"]["entities"]["description"]


def test_a_time_she_writes_is_read_in_the_form_she_reads():
    from nora.memory.adapters.tools.intentions import resolve_operation_handles

    op = resolve_operation_handles({
        "op": "create_claim", "valid_from": "2026-10-02T17:45+08:00",
        "valid_to": "2026-10-03", "window_end": "2026-10-02T18:00:00+00:00",
        "condition": {"form": "deadline", "value": "2026-10-04"},
        "trigger": {"kind": "time", "at": "2026-10-02T19:00+08:00"},
        "content": "unchanged 2026-10-02",
    })
    assert op["valid_from"] == "2026-10-02T17:45:00+08:00"
    assert op["valid_to"] == "2026-10-03T23:59:59.999999+08:00"
    assert op["window_end"] == "2026-10-02T18:00:00+00:00"
    assert op["condition"]["value"] == "2026-10-04T23:59:59.999999+08:00"
    assert op["trigger"] == {"kind": "time", "at": "2026-10-02T19:00:00+08:00",
                             "zone": "Asia/Hong_Kong"}
    assert op["content"] == "unchanged 2026-10-02"
    assert resolve_operation_handles({"valid_from": "soon"})["valid_from"] == "soon"
