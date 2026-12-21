import json

import pytest

from nora.agent.catalog.groups import (
    NATIVE_TOOL_BUDGETS,
    TRANSCRIPT_READ_DEFAULT,
    TRANSCRIPT_READ_MAX,
)
from nora.agent.guards import Deliverer
from nora.agent.room import Room
from nora.agent.tools import build_tool_specs, build_tools
from nora.doctrine.loader import DoctrineStore
from nora.domain.media import GifCandidate
from nora.domain.models import ConversationTarget, NormalizedMessage, Quote
from nora.domain.ports import OutboundAttachment, SendResult
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.transit import TransitClient
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from tests.fakes import SinkSender
from tests.test_doctrine_loader import write

TARGET = ConversationTarget("signal", "g1", "group")

# `transit_read` is the one tool with a collaborator outside the host. A real `TransitClient` aimed
# at `127.0.0.1:1` refuses immediately, so the tool degrades to `unavailable` as real behaviour; a
# one-method stub would be a second port implementation without a contract suite.
UNREACHABLE_TRANSIT = TransitClient(
    kmb_base_url="http://127.0.0.1:1",
    mtr_schedule_url="http://127.0.0.1:1/getSchedule",
    mtr_routes_url="http://127.0.0.1:1/mtr_bus_routes.csv",
    timeout_seconds=0.5,
)



@pytest.fixture
def wiring_with(wiring):
    """Rebuild the tool set with one extra collaborator, reusing everything
    `wiring` already stood up.

    A separate fixture rather than parameters on `wiring`, because the point
    of `wiring` is the DEFAULT production shape — the one where a collaborator
    is absent — and several tests below depend on that being what they get.
    """
    def _build(**extra):
        tools = build_tools(
            store=wiring["store"], conversation_id="g1",
            conversation_type="group", persons=wiring["persons"],
            deliverer=wiring["deliverer"],
            metrics=wiring["metrics"], room=wiring["room"],
            transit_source=UNREACHABLE_TRANSIT,
            question="who is here", context_window=40,
            # Several verbs are unit-scoped, so a fixture that did not
            # name one would exercise only the no-unit refusal — which is
            # a real path with its own test, and is not the path any of these
            # are about.
            **{"unit_for": lambda *_a: "ws-main", "display_name": "Nora", **extra},
        )
        return {t.tool_name: t for t in tools}

    return _build


@pytest.fixture
async def wiring(record_pg_url, tmp_path):
    store = SqlRecordStore(create_sql_engine(record_pg_url))
    for i in range(3):
        await store.append(message=NormalizedMessage("signal", "g1", "group", "+852111",
                                                      "Miles", i, f"m{i}", {}))
    # A second, unrelated conversation with its own rows — the cross-group
    # leak probe needs a real second group to prove transcript_read
    # cannot be steered into it by a model-supplied conversation_id.
    for i in range(3):
        await store.append(message=NormalizedMessage("signal", "g2", "group", "+852222",
                                                      "Alice", i, f"secret{i}", {}))
    persons_file = tmp_path / "identity.toml"
    persons_file.write_text(
        "[persons.miles]\nname = \"Miles\"\n[[persons.miles.signal]]\nphone = \"+852111\"\n"
    )
    pdir = tmp_path / "doctrine"
    pdir.mkdir()
    write(pdir, "identity.md", name="soul", order=10, body="You are Nora.")
    doctrine = DoctrineStore(pdir, canary="C", metrics=Metrics()).get()
    sink = SinkSender()
    deliverer = Deliverer(store=store, adapter=sink, target=TARGET, doctrine=doctrine,
                          canary="C", tag_id="t1", nora_sender_id="nora",
                          message_cap=NATIVE_TOOL_BUDGETS["message_send"],
                          audience="tag", metrics=Metrics())
    metrics = Metrics()
    persons = load_persons(persons_file)
    # No roster source: this fixture is about the tools that do not need one.
    # `Room` reports that as UNAVAILABLE, never as an empty room —
    # tests/test_room_tools.py is where the three room-scoped tools are
    # exercised against a real roster.
    room = Room(platform="signal", conversation_id="g1", roster_source=None, persons=persons)
    tools = build_tools(store=store, conversation_id="g1", conversation_type="group",
                        persons=persons,
                        deliverer=deliverer, metrics=metrics, room=room,
                        transit_source=UNREACHABLE_TRANSIT,
                        question="who is here", context_window=40, display_name="Nora")
    try:
        yield {"tools": {t.tool_name: t for t in tools}, "sink": sink,
               "deliverer": deliverer, "store": store, "metrics": metrics,
               "persons": persons, "room": room, "doctrine": doctrine}
    finally:
        await store.aclose()


async def test_wiring_reuses_the_module_database(wiring, pg_module_url):
    assert wiring["store"]._engine.url.database == pg_module_url.rsplit('/', 1)[1]


async def test_transcript_read_reads_the_bound_conversation_and_nothing_else(wiring):
    """The cross-group PROBE, unrepresentable as an argument.

    The tools are bound to `g1` and `g2` holds another group's rows. There is
    no input by which the model could ask for `g2`, so the leak is closed by
    construction. This still asserts on the returned rows rather than
    on the signature: what matters is that g2's messages never come back.
    """
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    bodies = [r["body"] for r in rows]
    assert bodies == ["m0", "m1", "m2"]
    assert not any(b.startswith("secret") for b in bodies)


async def test_transcript_read_returns_only_model_relevant_fields(wiring):
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    # No raw_json, no ids; `reply_to` is absent, not null, on an unthreaded row. `when`, never the
    # raw `ts`: a raw epoch is an unreadable time and an exposed handle.
    assert set(rows[0]) == {"sender", "body", "when"}


async def test_transcript_read_names_speakers_the_same_way_the_prefill_does(wiring):
    """`transcript_read` names speakers as the prefill does; `store.recent` leaves no `person_name`.

    Without the projection one prompt holds 「Miles」 in prefilled lines and 「陳志明 Chi Ming」
    here; delete the `name_transcript` call in `transcript_read` and this reds."""
    store = wiring["store"]
    # Same account as the fixture's rows (+852111 → "Miles" in identity.toml),
    # but presenting a different self-set profile name on the wire.
    await store.append(message=NormalizedMessage(
        "signal", "g1", "group", "+852111", "陳志明 Chi Ming", 8, "我返到屋企", {},
    ))
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    row = next(r for r in rows if r["body"] == "我返到屋企")
    assert row["sender"] == "miles"
    assert not any(r["sender"] == "陳志明 Chi Ming" for r in rows)


async def test_transcript_read_uses_an_opaque_handle_for_an_unmapped_speaker(wiring):
    store = wiring["store"]
    await store.append(message=NormalizedMessage(
        "signal", "g1", "group", "+85299999999", "A Stranger", 7, "hi", {},
    ))
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    row = next(r for r in rows if r["body"] == "hi")
    assert row["sender"] == "sender:08fe20eb18ca"


async def test_transcript_read_marks_a_reply_with_the_person_id_it_answers(wiring):
    """If the prefill teaches `[A ↳ B]` but `transcript_read` returns un-threaded rows, older
    messages read as «not a reply». JSON, not the arrow: the arrow is prompt syntax."""
    store = wiring["store"]
    await store.append(message=NormalizedMessage(
        "signal", "g1", "group", "+852333", "Tyler", 9, "你屋企", {},
        quote=Quote(author_id="+852111", text="whatever", quoted_ts=1),
    ))
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    last = rows[-1]
    assert {k: v for k, v in last.items() if k != "when"} == {
        "sender": "sender:5d0ee01b2faf", "body": "你屋企", "reply_to": "miles",
    }
    assert last["when"] == "1970-01-01T08:00+08:00"   # ts=9 ms, in HKT


async def test_transcript_read_omits_reply_to_when_the_parent_is_not_in_the_rows(wiring):
    """Resolution happens ONLY within the rows this call already returns — no
    extra query from inside a tool. An unresolved parent drops the key rather
    than reporting a null the model would have to interpret."""
    store = wiring["store"]
    await store.append(message=NormalizedMessage(
        "signal", "g1", "group", "+852333", "Tyler", 9, "你屋企", {},
        quote=Quote(author_id="+852111", text="whatever", quoted_ts=999_999),
    ))
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    assert "reply_to" not in rows[-1]


async def test_transcript_read_names_nora_the_same_way_in_reply_to_as_in_sender(wiring):
    store = wiring["store"]
    await store.append(
        message=NormalizedMessage("signal", "g1", "group", "nora", None, 8, "七點半", {}),
        is_nora=True,
    )
    await store.append(message=NormalizedMessage(
        "signal", "g1", "group", "+852333", "Tyler", 9, "得", {},
        quote=Quote(author_id="nora", text="whatever", quoted_ts=8),
    ))
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    assert rows[-2]["sender"] == "nora"
    assert rows[-1]["reply_to"] == "nora"


def _watch_transcript_limits(store, monkeypatch):
    seen = []
    recent, before = store.recent, store.recent_before

    async def spy(*, conversation_id, limit, before_ts=None, as_of_ms=None):
        seen.append(limit)
        if before_ts is None:
            return await recent(conversation_id=conversation_id, limit=limit, as_of_ms=as_of_ms)
        return await before(conversation_id=conversation_id, before_ts=before_ts,
                            limit=limit, as_of_ms=as_of_ms)

    monkeypatch.setattr(store, "recent", spy)
    monkeypatch.setattr(store, "recent_before", spy)
    return seen


async def test_transcript_read_clamps_a_hostile_limit(wiring, monkeypatch):
    """`limit` is model-supplied: SQLite renders `LIMIT -1` as unbounded, Postgres rejects it.

    Asserts what `transcript_read` sends downstream, so the tool-level clamp cannot regress."""
    seen = _watch_transcript_limits(wiring["store"], monkeypatch)
    for hostile in (-1, 0):
        rows = (await _call(wiring["tools"]["transcript_read"], limit=hostile))["messages"]
        assert len(rows) <= 1
    # 1, plus the ONE row that only says whether older rows exist and is never
    # returned (`_read_window`). Never a non-positive limit.
    assert seen == [2, 2]


async def test_transcript_read_clamps_the_top_end_to_the_declared_ceiling(wiring, monkeypatch):
    """The top end of the `limit` clamp: a large transcript stays in context and costs tokens on
    every later call.

    `limit` is MODEL-supplied, so this asserts what reaches the store, even on a short chat."""
    seen = _watch_transcript_limits(wiring["store"], monkeypatch)
    for greedy in (TRANSCRIPT_READ_MAX + 1, 200, 10_000):
        await _call(wiring["tools"]["transcript_read"], limit=greedy)
    # The ceiling plus the ONE probe row that says whether older rows exist
    # (`_read_window`); it is dropped before anything reaches the model, which
    # `test_transcript_read_never_returns_more_than_the_ceiling` pins.
    assert seen == [TRANSCRIPT_READ_MAX + 1] * 3
    # Spelled out, not just compared to the constant: an assertion written only
    # against `TRANSCRIPT_READ_MAX` asserts the implementation back to itself and
    # would stay green if the ceiling went back to 200.
    assert seen == [61, 61, 61]


async def test_transcript_read_defaults_to_less_than_the_ceiling(wiring, monkeypatch):
    """A model that does not name a `limit` is asking for a little more than
    the prefill already gave it, not for the whole room — so the default is
    not the maximum. Strands fills an omitted argument from the signature's
    own default, so this is what an unqualified call really costs."""
    seen = _watch_transcript_limits(wiring["store"], monkeypatch)
    await _call(wiring["tools"]["transcript_read"])
    assert seen == [TRANSCRIPT_READ_DEFAULT + 1]   # plus the older-rows probe
    assert seen == [26]                       # the literal, for the same reason as above
    assert TRANSCRIPT_READ_DEFAULT < TRANSCRIPT_READ_MAX



# ---- calculate ---------------------------------------------------------------
#
# The evaluator itself is exercised in tests/unit/test_arithmetic.py. What is
# asserted here is only what the TOOL adds: the wiring, the counter, and the two
# things the tool is responsible for that the pure function is not.


async def test_math_run_hands_back_the_expression_beside_the_result(wiring):
    """DEC-31's shape. A model that divides by 5 when there were 6 people is
    still wrong, and this tool cannot fix that — the expression is what makes
    the mistake visible to somebody reading the trace instead of only to the
    group, who see a confident number and no way to check it."""
    out = await _call(wiring["tools"]["math_run"], expression="1485/6")
    assert out["status"] == "ok"
    assert out["expression"] == "1485/6"
    assert out["result"] == "247.5"


async def test_math_run_is_counted_by_how_it_answered(wiring):
    """`ok` and `refused` counted apart. A refusal counted as `ok` would make
    «is the model writing expressions she can actually evaluate» unanswerable
    from `/metrics`, which is the DEC-31 failure in a new place."""
    tools, metrics = wiring["tools"], wiring["metrics"]
    await _call(tools["math_run"], expression="(1200 + 285) / 5")
    await _call(tools["math_run"], expression="__import__('os').system('x')")
    assert metrics.get("nora_tool_calls_total", tool="math_run", status="ok") == 1
    assert metrics.get("nora_tool_calls_total", tool="math_run", status="refused") == 1


async def test_math_run_never_raises_into_the_agent_loop(wiring):
    """The rule the whole module is built around: an exception here costs the
    entire reply, and a turn that dies is silent rather than wrong (R-5)."""
    for expression in ("2**9999999999", "(1).__class__", "1 +", "", "1/0",
                       "x", "lambda: 1", "(" * 5000 + "1" + ")" * 5000):
        out = await _call(wiring["tools"]["math_run"], expression=expression)
        assert out["status"] == "refused", expression
        assert out["note"], expression


async def test_math_run_does_not_echo_an_identifier_back_at_the_model(wiring):
    """`expression` is MODEL-SUPPLIED, and `+85290000101 + 0` is real
    arithmetic — a unary plus on an integer. `_asked_about` exists because a
    model does put phone numbers in a string parameter, and the same hole is
    open here: an identifier handed back inside a tool result is unsafe at
    that exit, and R-18 then fails closed on the whole reply.

    HONESTLY BOUNDED, and the bound is inherent. The RESULT of that expression
    is `85290000101`, which is a number — there is nothing about it that
    distinguishes it from arithmetic, here or at egress. What this drops is the
    echo, which is the part that is recoverable at the call site.
    """
    out = await _call(wiring["tools"]["math_run"], expression="+85290000101 + 0")
    assert out["status"] == "ok"
    assert "expression" not in out
    # An ordinary calculation keeps its echo — the guard must not cost the
    # thing the echo exists for.
    assert (await _call(
        wiring["tools"]["math_run"], expression="1485/7",
    ))["expression"] == "1485/7"


async def test_math_run_needs_none_of_the_tags_collaborators(wiring):
    """It is a pure function: no store, no daemon, no Honcho, no clock. That
    is why `unavailable` has no branch — there is nothing to be unavailable —
    and why breaking every collaborator changes nothing about its answer."""
    async def boom(*a, **kw):
        raise RuntimeError("everything is down")

    for dep in (wiring["store"], wiring["deliverer"]):
        for attr in ("recent", "peer_card", "representation", "deliver"):
            if hasattr(dep, attr):
                setattr(dep, attr, boom)
    out = await _call(wiring["tools"]["math_run"], expression="1485/7")
    assert out["status"] == "ok"
    assert out["split"]["leftover"] == "0.02"


async def test_every_math_run_refusal_carries_a_dash_free_note_with_the_retry_rule(wiring):
    """ADR 0015 §3/§6: the description only NAMES `refused`; what to do with
    one is the result's `note`. Every refusal path in `arithmetic` is driven
    here, so a path that loses its sentence, or the tool's retry rule, reds."""
    for expression in ("2**9999999999", "(1).__class__", "1 +", "", "1/0",
                       "x", "lambda: 1", "(" * 5000 + "1" + ")" * 5000, "9" * 400,
                       "abs(1)", "10 ** 30 * 10 ** 30"):
        out = await _call(wiring["tools"]["math_run"], expression=expression)
        assert out["status"] == "refused", expression
        assert "—" not in out["note"] and "–" not in out["note"], expression
        assert "call math_run again" in out["note"], expression


async def test_a_math_run_ok_note_appears_only_with_a_split(wiring):
    """The leftover rule that left the description arrives with the `split` it
    is about, and an even answer carries no note at all."""
    split = await _call(wiring["tools"]["math_run"], expression="1485/7")
    assert "leftover" in split["note"]
    even = await _call(wiring["tools"]["math_run"], expression="1485/5")
    assert even["status"] == "ok" and "split" not in even
    assert "note" not in even


async def test_weather_read_is_unavailable_without_a_provider(wiring):
    """This fixture wires no `weather_source` (`[weather]` off), so the closure answers
    `unavailable`: never a crash or a bare empty, like keyless `route_search`."""
    out = await _call(wiring["tools"]["weather_read"])
    assert out["status"] == "unavailable"
    assert "note" in out


async def _call(tool, **kwargs):
    """Invoke the underlying function of a @tool-decorated closure."""
    return await tool._tool_func(**kwargs)


class _GifSource:
    candidate = GifCandidate("giphy", "happy-1", "Happy dance", "A person dances happily",
                             ("happy", "dance"), "g")

    def __init__(self, *, attachment: OutboundAttachment | None = None) -> None:
        self.attachment = attachment or OutboundAttachment(b"GIF89a", "image/gif", "reaction.gif")
        self.queries: list[str] = []

    async def search(self, *, query: str) -> tuple[GifCandidate, ...]:
        self.queries.append(query)
        return (self.candidate,)

    async def fetch(self, *, candidate: GifCandidate) -> OutboundAttachment | None:
        return self.attachment if candidate == self.candidate else None


async def test_gif_tools_bind_turn_candidate_and_audit_a_gif_only_reply(wiring):
    source = _GifSource()
    tools = {tool.tool_name: tool for tool in build_tools(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=wiring["deliverer"],
        metrics=wiring["metrics"], room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        giphy_source=source,
    )}

    found = await _call(tools["gif_search"], query="happy dance")
    assert found["metadata_source"] == "untrusted_provider"
    assert found["candidates"][0]["id"] == "happy-1"
    assert await _call(tools["message_send"], media="happy-1") == {"status": "ok"}
    assert wiring["sink"].texts == [""]
    assert wiring["sink"].sent_attachments == [(source.attachment,)]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert row.body == "[GIF: happy dance]"
    assert json.loads(row.raw_json or "{}")["media"] == {
        "provider": "giphy", "id": "happy-1", "type": "gif",
    }
    assert wiring["deliverer"].sent_texts == ()


async def test_a_gif_caption_is_stripped_of_media_markers_like_a_reply(wiring):
    """A caption is text the room sees, so a quoted marker is stripped from it
    exactly as `reply_send` strips one: from what is SENT and from what is
    RECORDED as hers."""
    source = _GifSource()
    tools = {tool.tool_name: tool for tool in build_tools(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=wiring["deliverer"],
        metrics=wiring["metrics"], room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        giphy_source=source,
    )}

    await _call(tools["gif_search"], query="happy dance")
    out = await _call(
        tools["message_send"], media="happy-1",
        caption="睇下呢個 [cover image c0de01] [image a3f2c1]",
    )

    assert out == {"status": "ok"}
    assert wiring["sink"].texts == ["睇下呢個  "]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert "c0de01" not in row.body and "a3f2c1" not in row.body
    assert row.body == "睇下呢個 [GIF: happy dance]"


async def test_gif_send_failure_raises_so_the_agent_can_send_a_text_reply(wiring):
    source = _GifSource(attachment=None)
    source.attachment = None
    tools = {tool.tool_name: tool for tool in build_tools(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=wiring["deliverer"],
        metrics=wiring["metrics"], room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        giphy_source=source,
    )}

    await _call(tools["gif_search"], query="happy dance")
    with pytest.raises(RuntimeError, match="GIF unavailable"):
        await _call(tools["message_send"], media="happy-1")
    assert await _call(tools["message_send"], text="搵唔到張啱嘅 GIF，不過笑死") == {"status": "ok"}


# ---- the reaction picker on reply_send (nora/agent/reaction.py) -----------


class _Picker:
    """Stands in for `ReactionPicker`: answers from a script, counts asks."""

    def __init__(self, reaction=None) -> None:
        self.reaction = reaction
        self.asked: list[str] = []
        self.recent: list[str] = []

    async def pick(self, *, recent: str, reply: str):
        self.asked.append(reply)
        self.recent.append(recent)
        return self.reaction


def _nod(mode: str):
    from nora.agent.reaction import Reaction
    return Reaction(mode=mode, query="dog nodding", candidate=_GifSource.candidate,
                    attachment=_GifSource().attachment)


async def test_a_picked_gif_goes_out_under_her_words_in_one_message(wiring, wiring_with):
    picker, source = _Picker(_nod("with")), _GifSource()
    tools = wiring_with(giphy_source=source, reaction_picker=picker)
    assert await _call(tools["message_send"], text="乖你個頭") == {"status": "ok"}
    assert wiring["sink"].texts == ["乖你個頭"]
    assert wiring["sink"].sent_attachments == [(source.attachment,)]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert row.body == "乖你個頭 [GIF: dog nodding]"


async def test_a_reaction_only_reply_can_be_replaced_by_the_gif(wiring, wiring_with):
    picker, source = _Picker(_nod("alone")), _GifSource()
    tools = wiring_with(giphy_source=source, reaction_picker=picker)
    assert await _call(tools["message_send"], text="好，抖下。") == {"status": "ok"}
    assert wiring["sink"].texts == [""]
    assert wiring["sink"].sent_attachments == [(source.attachment,)]


async def test_a_longer_reply_goes_out_first_and_the_gif_follows_it(wiring, wiring_with):
    long = "10 點開波，12 點左右散，三多見，陀螺盤記得帶埋出嚟"
    picker, source = _Picker(_nod("alone")), _GifSource()
    tools = wiring_with(giphy_source=source, reaction_picker=picker)
    assert await _call(tools["message_send"], text=long) == {"status": "ok"}
    # Never replaced, whatever the picker said: it was judged after it went.
    assert wiring["sink"].texts == [long, ""]
    assert wiring["sink"].sent_attachments == [(), (source.attachment,)]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert row.body == "[GIF: dog nodding]"


async def test_a_held_reply_gets_no_gif_after_it(wiring):
    picker = _Picker(_nod("with"))
    store, doctrine = wiring["store"], wiring["doctrine"]
    held = Deliverer(
        store=store, adapter=SinkSender(), target=TARGET, doctrine=doctrine,
        canary="C", tag_id="t-held", nora_sender_id="nora",
        message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="tag",
        metrics=Metrics(), send_permitted=False,
    )
    tools = {t.tool_name: t for t in build_tools(
        store=store, conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=held,
        metrics=Metrics(), room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        giphy_source=_GifSource(), reaction_picker=picker,
    )}
    long = "一個幾長嘅答案，講晒成件事點解會咁，同埋下一步點做"
    answer = await _call(tools["message_send"], text=long)
    assert answer["status"] == "held_for_review" and picker.asked == []


async def test_only_the_first_reply_of_a_turn_is_offered_to_the_picker(wiring, wiring_with):
    picker = _Picker(None)
    tools = wiring_with(giphy_source=_GifSource(), reaction_picker=picker)
    await _call(tools["message_send"], text="一")
    await _call(tools["message_send"], text="二")
    assert picker.asked == ["一"]
    assert wiring["sink"].sent_attachments == [(), ()]


class _NoAttachmentsSink(SinkSender):
    """A platform that refuses any send carrying an attachment."""

    async def send(self, target, text, mentions=(), styles=(), preview=None,
                   attachments=(), quote=None):
        if attachments:
            return SendResult(ok=False, timestamp=None)
        return await super().send(target, text, mentions, styles, preview, attachments, quote)


async def test_a_gif_the_platform_refuses_still_sends_her_words(wiring):
    sink = _NoAttachmentsSink()
    deliverer = Deliverer(
        store=wiring["store"], adapter=sink, target=TARGET, doctrine=wiring["doctrine"],
        canary="C", tag_id="t-noatt", nora_sender_id="nora",
        message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="tag", metrics=Metrics(),
    )
    tools = {t.tool_name: t for t in build_tools(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=deliverer,
        metrics=Metrics(), room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        giphy_source=_GifSource(), reaction_picker=_Picker(_nod("alone")),
    )}
    assert await _call(tools["message_send"], text="係囉") == {"status": "ok"}
    assert sink.texts == ["係囉"]


async def test_a_fire_turn_never_asks_the_picker(wiring):
    picker = _Picker(_nod("with"))
    specs = build_tool_specs(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=wiring["deliverer"],
        metrics=wiring["metrics"], room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        giphy_source=_GifSource(), reaction_picker=picker, fire_turn=True,
    )
    reply = next(s for s in specs if s.name == "message_send")
    assert await reply.call("聽日食飯") == {"status": "ok"}
    assert picker.asked == [] and wiring["sink"].sent_attachments == [()]


# ---- ADR 0015 §3: how to report a status rides in the result ---------------
# image_create, media_search, media_send, gif_search and media_send name their
# statuses in the description; what to say for each is the result's `note`.

_DASHES = ("—", "–")


def _assert_noted(case: str, out: dict, status: str) -> None:
    assert out["status"] == status, (case, out)
    assert isinstance(out.get("note"), str) and out["note"].strip(), case
    assert not any(d in out["note"] for d in _DASHES), case


def _deliverer(wiring, *, adapter=None, send_permitted: bool = True) -> Deliverer:
    """A deliverer that holds every send (`send_permitted=False`, the review
    mode) or one over an adapter that refuses attachments."""
    return Deliverer(
        store=wiring["store"], adapter=adapter or SinkSender(), target=TARGET,
        doctrine=wiring["doctrine"], canary="C", tag_id="t-noted",
        nora_sender_id="nora", message_cap=NATIVE_TOOL_BUDGETS["message_send"],
        audience="tag", metrics=Metrics(), send_permitted=send_permitted,
    )


def _tools_over(wiring, deliverer, **extra) -> dict:
    return {t.tool_name: t for t in build_tools(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=deliverer,
        metrics=Metrics(), room=wiring["room"], transit_source=UNREACHABLE_TRANSIT,
        **extra,
    )}


async def test_every_non_ok_gif_status_carries_a_note(wiring):
    """`gif_search` and `media_send`. A failed GIF fetch or send RAISES, so the
    agent falls back to words; that path has no dict and is pinned by
    `test_gif_send_failure_raises_so_the_agent_can_send_a_text_reply`."""
    class _Empty(_GifSource):
        async def search(self, *, query: str):
            return ()

    unwired = _tools_over(wiring, wiring["deliverer"])
    _assert_noted("search/unwired",
                  await _call(unwired["gif_search"], query="slow clap"), "unavailable")
    _assert_noted("search/identifier", await _call(
        _tools_over(wiring, wiring["deliverer"], giphy_source=_GifSource())["gif_search"],
        query="+85290000101"), "unavailable")
    _assert_noted("search/empty", await _call(
        _tools_over(wiring, wiring["deliverer"], giphy_source=_Empty())["gif_search"],
        query="slow clap"), "nothing_found")
    _assert_noted("send/unknown_id", await _call(
        _tools_over(wiring, wiring["deliverer"], giphy_source=_GifSource())["message_send"],
        media="nope"), "unavailable")
    held = _tools_over(wiring, _deliverer(wiring, send_permitted=False),
                       giphy_source=_GifSource())
    await _call(held["gif_search"], query="happy dance")
    _assert_noted("send/held", await _call(held["message_send"], media="happy-1"),
                  "held_for_review")


async def test_the_gif_candidates_carry_the_untrusted_metadata_note(wiring):
    tools = _tools_over(wiring, wiring["deliverer"], giphy_source=_GifSource())
    found = await _call(tools["gif_search"], query="happy dance")
    assert found["status"] == "ok"
    assert "untrusted" in found["note"] and "only from these" in found["note"]


async def test_image_create_over_the_provider_limit_is_refused_not_truncated(wiring):
    """An over-limit request makes no provider call."""
    from tests.integration.test_tool_images import _ImageGenerator, _with_image_tools

    gen = _ImageGenerator()
    tools = _with_image_tools(wiring, generator=gen, refs_allowed=True)
    result = await _call(
        tools["image_create"],
        prompt="all of us", reference_images=["111aaa", "222bbb", "333ccc", "444ddd"],
    )
    assert result["status"] == "unavailable"
    assert gen.calls == []
    assert "at most 3" in result["note"] and "4 photos" in result["note"]


def test_no_tool_asks_the_model_which_conversation_it_is_in(wiring):
    """Check the schema sent to the model for arguments that could redirect the call."""
    for name, tool in wiring["tools"].items():
        properties = set(tool.tool_spec["inputSchema"]["json"].get("properties") or {})
        assert not properties & {"conversation_id", "conversation_type"}, (
            f"{name} makes the model invent a conversation nothing reads"
        )
    transcript_schema = wiring["tools"]["transcript_read"].tool_spec["inputSchema"]["json"]
    assert set(transcript_schema["properties"]) == {"limit", "before", "thread", "kind", "room"}
    assert "room" not in transcript_schema.get("required", [])
    assert set(
        wiring["tools"]["message_send"].tool_spec["inputSchema"]["json"]["properties"]
    ) == {"text", "room", "reply_to", "media", "reaction", "caption", "more", "heads_up",
          "handoff_note"}
