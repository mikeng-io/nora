"""What is kept of a pass's tool calls, and what a later graph read shows of them."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import json
from dataclasses import replace
from datetime import timedelta
from itertools import count, pairwise

import pytest

from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.item_registration import RegistrationScope
from nora.language.context_render import render_graph_result
from nora.memory.app.acts import ActEnvelope
from nora.memory.domain.exchanges import MAX_EXCHANGE_TEXT_BYTES
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_pass_leftovers import AUTHORITY, CONTEXT, send, tool_use, wiring
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT, scenario, write_edge  # noqa: F401
from tests.infra.test_wake_claims import GROUP, POLICY, claim_store
from tests.infra.test_wake_runner import WakeModel, runner

PHRASE = "Generated telescope alignment"


@pytest.fixture
async def room(scenario):
    """A room with one claim about it, a search as Nora is answered, and where calls are kept."""
    async with scenario.engine.begin() as conn:
        await RegistrationScope(scenario.policy, scenario.persons).register_pointers_in(conn)
    await scenario.claim("claim:here", content={"text": PHRASE})
    await write_edge(scenario, "claim:here", pointer_id(UNIT, "room", ROOM), "about")
    seconds = count(1)
    _, store = wiring(scenario, clock=lambda: AT + timedelta(seconds=next(seconds)))
    search = specs(scenario)["graph_search"]

    async def ask() -> str:
        return render_graph_result("graph_search", await search(PHRASE))

    return ask, store


def pass_(number: int):
    return replace(AUTHORITY, pass_context=replace(CONTEXT, pass_id=f"pass-{number}"))


def calls(answer: str) -> list[str]:
    return [line for line in answer.splitlines() if "Decision tool_call" in line]


async def test_a_search_repeated_many_times_never_answers_with_an_earlier_answer(room):
    ask, store = room
    sizes = []
    for number in range(12):
        answer = await ask()
        assert len(calls(answer)) == number
        assert "claim:here" not in "".join(calls(answer))
        sizes.append(len(answer))
        await ActEnvelope(store).record_tool(
            pass_(number), 0, tool_use("graph_search", query="lens"), "ok",
            {"content": [{"text": answer}]}, native=True)
    # Each search adds the one line that says it was made, and that line does not grow.
    steps = [after - before for before, after in pairwise(sizes)]
    assert max(steps) < 600, sizes


async def test_what_a_pass_did_is_kept_and_found_without_the_rows_it_read(scenario, room):
    ask, store = room
    envelope = ActEnvelope(store)
    answer = await ask()
    await envelope.record_tool(
        pass_(0), 0, tool_use("graph_search", query="lens cover"), "partial",
        {"content": [{"text": answer}]}, native=True)
    await envelope.record_tool(
        pass_(1), 0, tool_use("graph_commit", operations=["open"]), "refused",
        {"content": [{"text": json.dumps({"status": "refused", "operations": [
            {"status": "refused", "note": "Give a deadline.",
             "neighbourhood": {"status": "ok", "rows": PHRASE}}]})}]}, native=True)
    kept = {}
    async with scenario.engine.connect() as conn:
        for number in (0, 1):
            [item] = await store.read_pass_items(conn, UNIT, f"pass-{number}")
            kept[number] = item.content[0]
    assert PHRASE not in kept[0] + kept[1]
    assert "Give a deadline." in kept[1]
    commit, search = calls(await ask())
    assert all(said in search for said in (
        '"tool": "graph_search"', '"query": "lens cover"', '"status": "partial"',
        f'"bytes": {len(answer.encode())}'))
    assert "Give a deadline." in commit
    assert PHRASE not in commit + search


@pytest.mark.parametrize("tool", ["graph_search", "web_search"])
async def test_a_large_call_kept_earlier_is_shown_short_with_how_it_ended(room, tool):
    ask, store = room
    kept = {"tool": tool, "native": True, "arguments": {"query": "lens cover"}, "status": "partial",
            "bytes": 3_000_000, "result": [f"{PHRASE} " * 100_000]}
    await store.append_pass(pass_(0), "tool_call", [json.dumps(kept)], ordinal=0)
    [line] = calls(await ask())
    assert len(line) < MAX_EXCHANGE_TEXT_BYTES + 500
    assert all(said in line for said in (f'"tool": "{tool}"', '"status": "partial"', "lens cover"))
    assert (PHRASE in line) is (tool == "web_search")


async def test_a_fact_far_down_a_web_answer_reaches_reflection_and_lengthens_no_search(
    scenario, room,
):
    ask, store = room
    fact = "Entries close on the ninth."
    await ActEnvelope(store).record_tool(
        AUTHORITY, 0, tool_use("web_search", query="lens cover"), "ok",
        {"content": [{"text": "Generated filler. " * 1000 + fact}]}, native=True)
    await send(store)
    await store.settle_pass(AUTHORITY)
    claim = await claim_store(scenario).claim(GROUP, AT + timedelta(minutes=3), POLICY)
    model = WakeModel([])
    await runner(scenario, model).run(claim)
    assert fact in model.prompt()
    [line] = calls(await ask())
    assert fact not in line
    assert len(line) < MAX_EXCHANGE_TEXT_BYTES + 500


@pytest.mark.parametrize(("chars", "cut"), [(1_200, False), (6_000, True)])
async def test_a_search_outside_reflection_is_cut_only_past_the_safe_length(scenario, chars, cut):
    for index in range(20):
        await scenario.item(f"item-{index}", "observatory " + "x" * chars)
    found = await specs(scenario)["graph_search"](exact_terms=["observatory"], kind="message")
    assert len(json.dumps(found, ensure_ascii=False)) <= 64 * 1024
    assert ("rows_omitted" in found) is cut
    assert len(found["keys"]) + found.get("rows_omitted", 0) == 20
    if cut:
        assert found["status"] == "partial"
        assert f"{found['rows_omitted']} rows left out to fit" in found["note"]
