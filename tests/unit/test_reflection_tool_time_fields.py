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
            assert all("UTC offset" in text for text in described), (tool, name)
