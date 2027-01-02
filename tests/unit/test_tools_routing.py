import json
import re

from nora.agent.catalog.groups import (
    NATIVE_TOOL_BUDGETS,
    TRANSCRIPT_READ_DEFAULT,
    TRANSCRIPT_READ_MAX,
)
from nora.agent.markdown import render_markdown
from nora.agent.outbound import OutboundComposer
from nora.agent.tool_deps import (
    ConversationDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.domain.models import NormalizedMessage, PersonRef, Quote
from nora.domain.utf16 import utf16_len
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import (
    FakeRosterSource,
)
from tests.builders import HONG_KONG
from tests.tool_helpers import (
    _DOCTRINE,
    JORDAN_ACI,
    OTHER_ACI,
    _call,
    _flat,
    _GifSource,
    _watch_transcript_limits,
)
from tests.tool_helpers import (
    wiring as wiring,
)
from tests.tool_helpers import (
    wiring_with as wiring_with,
)


def test_every_declared_tool_is_built(wiring):
    assert set(wiring["tools"]) == {
        # Verbatim attribution over recorded history.
        "transcript_search",
        "clock_read",
        "transcript_read",
        "message_send",
        "poll_create",
        # Built here like every closure; offered only while `[cards]` is on.
        "draft_create", "offer_create",
        "gif_search",
        # The room tools.
        "room_list",
        "member_update",
        "recognition_cancel",
        # The observation Record's task reads (docs/design/platform/observations.md
        # 05): built like every closure; with no observation store wired they
        # answer `unavailable` rather than `nothing_found`.
        "poll_list",
        "poll_read",
        "poll_vote",
        "observation_query",
        # Built here like every closure; only a Dreamer loop is OFFERED them
        # (`nora.agent.surface.DREAMER_LOOP_TOOLS`).
        "social_read",
        "member_list",
        "member_search",
        "math_run",
        "route_search",
        "place_read",
        "place_list",
        "location_read",
        # : the fetch surface — coordinate to place, the read half.
        # : the derived-presence history tool (where someone HAS BEEN).
        "location_query",
        # Where someone usually is, from the Tier 4 forecast.
        "routine_read",
        # Live digital activity (online / playing / voice).
        "activity_read",
        "activity_query",
        "media_fetch",
        # A shared file link, read as text.
        "file_fetch",
        "image_create",
        "media_search",
        "web_search",
        "web_fetch",
        "social_fetch",
        "social_search",
        "social_engage",
        "social_relation",
        # The six music verbs are built here too. The Discord-only cut
        # is `ToolScope`'s, pinned by
        # `test_non_discord_catalog_omits_music_tools`.
        "music_play",
        "music_cancel",
        "music_update",
        "music_read",
        # The loader. Built for every turn;
        # `surface()` hands it to the model only when something is deferred.
        "tool_load",
        # Nora's computer ().
        "computer_run",
        "computer_read",
        "computer_write",
        "computer_edit",
        "computer_export",
        "computer_import",
        "computer_session_list",
        # Built here; offered only with a browser runner.
        "web_browse",
        # Scoped-computer pair: built here like every closure; offered only
        # with `[computer.scoped]` wiring (the queue and the browser manager).
        "computer_capture",
        "computer_cancel",
        # A document is published to the web app, read back to edit.
        "document_publish",
        "document_read",
        "document_set_status",
        "document_list",
        "document_revise",
        # Subagents ().
        "subagent_create",
        "subagent_list",
        "subagent_read",
        "subagent_cancel",
        # Built here; offered only when `[video_gen]` is wired.
        "video_create",
        # The worker's own place-keeper.
        "checkpoint_update",
        # Running build context plus public release metadata and notes.
        "version_list",
        "version_read",
        # The note tier's four verbs.
        # : one kept memo of the unit.
    }

def test_read_peer_card_is_gone_from_the_table():
    """: `read_peer_card` was 's last structural violation — its only parameter was a raw
    platform id the model is never shown, and it was not room-scoped, so a model that
    guessed another person's id pulled their card across conversation boundaries."""
    from nora.agent.catalog.entries import NATIVE_TOOLS

    assert "read_peer_card" not in NATIVE_TOOLS
    assert "read_peer_card" not in NATIVE_TOOL_BUDGETS

def test_exactly_these_tools_are_cacheable():
    from nora.agent.catalog.entries import NATIVE_TOOLS
    cacheable = {name for name, spec in NATIVE_TOOLS.items() if spec.cacheable}
    assert cacheable == {
        "place_read", "route_search", "web_search", "web_fetch",
        # social_fetch and social_search : a public social read carries no
        # room/person disclosure decision baked into the moment it ran, the
        # same exemption shape as `web_search`/`web_fetch`.
        "music_read", "social_fetch", "social_search",
        # location_query is deliberately NOT cacheable: its disclosure gate runs against the live
        # roster, and the recall log replays verbatim with no guard re-check.
    }

def test_every_tool_has_a_model_facing_docstring(wiring):
    for name, tool in wiring["tools"].items():
        doc = tool.__doc__ or ""
        assert len(doc.strip()) > 40, f"{name} needs a docstring written for the model"

async def test_transcript_read_returns_rows_oldest_first(wiring):
    rows = (await _call(wiring["tools"]["transcript_read"], limit=40))["messages"]
    assert [r["body"] for r in rows] == ["m0", "m1", "m2"]

def test_no_tool_asks_the_model_which_conversation_it_is_in(wiring):
    """, asserted on the SCHEMA rather than on the signature."""
    for name, tool in wiring["tools"].items():
        properties = set(tool.tool_spec["inputSchema"]["json"].get("properties") or {})
        assert not properties & {"conversation_id", "conversation_type"}, (
            f"{name} makes the model invent a conversation nothing reads"
        )
    # `before` is not a value she must invent:
    # it is a time the person SAID («yesterday») or one printed on a row she
    # was handed (`when`), the same class as `reply_to` below. A value nobody

    # can read, or a time after now, reads the newest rows exactly as before.
    transcript_schema = wiring["tools"]["transcript_read"].tool_spec["inputSchema"]["json"]
    assert set(transcript_schema["properties"]) == {"limit", "before", "thread", "kind", "room"}
    assert "room" not in transcript_schema.get("required", [])
    # `reply_to` is the one thing  permits that looks like what it
    # forbids. The rule is against a parameter the model must INVENT — a
    # conversation id it cannot know, a limit nothing downstream honours

    # better than the window's own size. `reply_to` is the opposite: `#n` is
    # printed on the transcript line in front of it, the range is closed
    # (1..N), and an out-of-range value resolves to None and sends unthreaded

    # rather than reaching some other row. It is `note_handle`'s shape — a
    # handle the model can READ — not an id it has to produce.
    assert set(
        wiring["tools"]["message_send"].tool_spec["inputSchema"]["json"]["properties"]
    ) == {"text", "room", "reply_to", "media", "reaction", "caption", "more", "heads_up",
          "handoff_note"}

def test_conduct_limits_reminders_to_parts_still_owed():
    conduct = _flat("conduct")
    assert "Leave settled parts out of a reminder; send the parts still owed." in conduct

def test_the_three_reply_defects_live_in_the_doctrine_not_the_reply_send_schema(wiring):
    """Decisions belong in doctrine. The delivery schema carries no second copy."""
    conduct = _flat("conduct")
    law = " ".join((_DOCTRINE / "rooms" / "constraints.md").read_text().split())
    assert "Give decisive details and reasons when asked" in conduct
    assert "Never offer, promise or volunteer an action that your tools and skills " \
           "do not give you" in law
    assert (
        "For actions beyond your capabilities, say what they must do themselves "
        "and help with what you have."
    ) in law
    assert "A challenge is another claim" in law
    assert "Never fake agreement or invent a mistake to concede" in law
    # The dropped link ('s prose half).
    assert "A link a lookup gave you goes in the message, pasted exactly" in law

    # The other half: one copy. The schema carries no style block and none of
    # the moved lines.
    spec = json.dumps(wiring["tools"]["message_send"].tool_spec, ensure_ascii=False)
    for moved in ("SHOULD", "pasted exactly", "One or two sentences",
                  "does not lose to an assertion", "earn its place", "有咩再搵我"):
        assert moved not in spec, moved

def test_strands_drops_an_out_of_schema_argument_instead_of_rejecting_the_call(wiring):
    """The SDK behaviour 's scope counter is built on, pinned here."""
    for name, supplied, expected in (
        # `reply_to: None` comes back because it is an OPTIONAL parameter with
        # a default, so validation fills it in. The property under test is
        # that the two CONVERSATION keys were dropped, not that the result has

        # exactly one key.
        ("message_send", {"conversation_id": "gEVIL", "conversation_type": "group",
                        "text": "hi"}, {"text": "hi", "reply_to": None, "more": False,
                                       "heads_up": False, "room": None, "media": None,
                                       "reaction": None, "caption": None,
                                       "handoff_note": None}),
        ("transcript_read", {"conversation_id": "gEVIL", "limit": 5},
         {"limit": 5, "before": None, "thread": None, "kind": "all", "room": None}),
    ):
        assert wiring["tools"][name]._metadata.validate_input(supplied) == expected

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

async def test_reply_send_delegates_to_the_deliverer(wiring):
    assert await _call(wiring["tools"]["message_send"], text="hello") == {"status": "ok"}
    assert wiring["sink"].texts == ["hello"]
    assert wiring["deliverer"].delivered is True

def test_strip_media_markers_covers_all_marker_shapes():
    """[image <handle>] / [sticker ...] conventions are Nora-internal custody markers () —
    never legitimate in a visible reply."""
    from nora.agent.toolkit.transcript import _strip_media_markers as strip

    cases = (
        ("改完 [image c6a9cd]", "改完 "),
        ("[image c6a9cd] 開頭", " 開頭"),
        ("[image] 未 custody", " 未 custody"),
        ("[sticker 199010: A man wearing glasses, with a puzzled expression] 後記", " 後記"),
        ("[video b9d4e7] 片", " 片"),
        ("[FILE abc123] 大楷", " 大楷"),
        ("[Image c6A9Cd] 混合大小楷", " 混合大小楷"),
        ("[audio] [voice note] [document abc123] [file] 其他種類", "    其他種類"),
        ("正常文字", "正常文字"),
        ("[image a3f2c1][image bbccdd] 連續", " 連續"),
        # A shared item's still picture. The alternation is built
        # from `LABELS`, so a label the transcript can carry is one a reply
        # cannot leak.
        ("[cover image c0de01] 封面", " 封面"),
        ("[Cover Image c0de01: a beach at dusk] 封面", " 封面"),
    )
    for raw, expected in cases:
        assert strip(raw) == expected, f"{raw!r} -> {strip(raw)!r}"

async def test_reply_send_strips_media_markers_before_delivery(wiring):
    """Integration: the stripped text (not the model's raw text) reaches the
    deliverer. Two sends stay under the  6-message turn latch."""
    result = await _call(wiring["tools"]["message_send"], text="改完 [image c6a9cd]")
    assert result == {"status": "ok"}
    assert wiring["sink"].texts[-1] == "改完 "
    assert await _call(wiring["tools"]["message_send"], text="[image] 佔位") == {"status": "ok"}
    assert wiring["sink"].texts[-1] == " 佔位"

async def test_the_tag_form_the_model_is_told_to_write_is_the_one_the_composer_resolves(
    wiring,
):
    """The @-mention mechanism and the model's knowledge of it are joined, and the join can rot.

    `message_send`'s SCHEMA carries a worked `@handle` on `text` (doctrine omits handles, and a
    matched surface moves behaviour), and `OutboundComposer` must RESOLVE that exact form."""
    description = (wiring["tools"]["message_send"].tool_spec["inputSchema"]["json"]
                   ["properties"]["text"]["description"])
    handles = re.findall(r"@\w+", description)
    assert handles, (
        "message_send's schema shows the model no @handle example, so DEC-86's "
        "mention mechanism is unreachable from the model's side"
    )
    assert "this conversation" in description.lower(), (
        "the schema must say a tag reaches only somebody in THIS room"
    )

    for handle in handles:
        name = handle[1:]
        persons = Persons(
            by_person={"jordan": PersonRef(person_id="jordan", name=name, first_name=name)},
            index={("signal", JORDAN_ACI): "jordan"},
        )
        # The example as the whole line the schema shows her writing, not the
        # bare handle, so the boundary rule is exercised rather than side-stepped.
        line = next(q for q in re.findall(r'"([^"]+)"', description) if handle in q)

        # A roster that reports exactly the members it was told about, not a
        # stub that says yes: 's whole gate is that «in identity.toml»
        # and «in this room» are different questions, so a roster answering

        # the same way for both would make the positive half assert nothing.
        present = OutboundComposer(
            platform="signal", conversation_id="g1", persons=persons,
            metrics=Metrics(),
            roster_source=FakeRosterSource(groups={"g1": (frozenset({JORDAN_ACI}),)}),
        )
        #  made `compose` take a `Styled` — the reply and its style
        # ranges never travel separately — so the advertised line goes
        # through the same one-interpretation path a real reply does.
        out = await present.compose(render_markdown(line))
        (mention,) = out.mentions
        assert out.text == line                        # the text is never rewritten
        assert mention.recipient == JORDAN_ACI
        assert mention.start == utf16_len(line[:line.index(handle)])
        assert mention.length == utf16_len(handle)
        assert JORDAN_ACI not in out.text                # : the id is never text

        absent = OutboundComposer(
            platform="signal", conversation_id="g1", persons=persons,
            metrics=Metrics(),
            roster_source=FakeRosterSource(groups={"g1": (frozenset({OTHER_ACI}),)}),
        )
        assert (await absent.compose(render_markdown(line))).mentions == ()

def test_a_second_message_must_earn_its_place():
    """A second send must contribute something new, even when budget remains."""
    section = " ".join(
        (_DOCTRINE / "rooms" / "conduct.md").read_text()
        .split("# Choose a contribution", 1)[1].split("\n# ", 1)[0].split()
    ).lower()
    assert "the depth, medium and grouping follow what the person needs" in section
    assert "an additional message earns attention by adding something useful" in section
    assert "avoid follow-ups that merely repeat a point" in section

async def test_reply_send_is_the_only_tool_that_can_send(wiring):
    await _call(wiring["tools"]["transcript_read"], limit=40)
    await _call(wiring["tools"]["member_list"])
    await _call(wiring["tools"]["member_search"], name="Miles")
    assert wiring["sink"].sent == []

async def test_a_tool_never_raises_into_the_agent_loop(wiring, monkeypatch):
    async def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(wiring["store"], "recent", boom)
    monkeypatch.setattr(wiring["store"], "recent_before", boom)
    dead = await _call(wiring["tools"]["transcript_read"], limit=40)
    assert dead["messages"] == [] and dead["status"] == "unavailable"

async def test_the_tools_without_a_counter_of_their_own_now_have_one(wiring):
    """Tools lacking a counter use the same `{tool, status}` shape as `nora_room_lookups_total`,
    so "did she ever call transcript_read" is answerable from `/metrics`."""
    tools, metrics = wiring["tools"], wiring["metrics"]
    await _call(tools["clock_read"])
    await _call(tools["transcript_read"], limit=40)
    await _call(tools["message_send"], text="hello")
    for tool in ("clock_read", "transcript_read", "message_send"):
        assert metrics.get("nora_tool_calls_total", tool=tool, status="ok") == 1, tool

async def test_the_new_counter_never_double_counts_a_room_scoped_tool(wiring):
    """Metric names are append-only and `nora_room_lookups_total` is alerted on, so its two tools
    keep that counter: a tool in both series would double tool-volume dashboards."""
    tools, metrics = wiring["tools"], wiring["metrics"]
    await _call(tools["member_list"])
    await _call(tools["member_search"], name="Miles")
    for tool in ("member_list", "member_search"):
        assert metrics.get("nora_tool_calls_total", tool=tool) == 0, tool
    assert metrics.get("nora_room_lookups_total") == 2

async def test_a_tool_that_could_not_answer_is_counted_apart_from_one_that_did(
    wiring, monkeypatch,
):
    """The counted tools distinguish a down store from `ok`: a green `nora_tool_calls_total` over a
    dead `transcript_read` would be the `peer_card` failure again."""
    metrics = wiring["metrics"]

    async def boom(*a, **kw):
        raise RuntimeError("db down")

    await _call(wiring["tools"]["transcript_read"], limit=40)
    monkeypatch.setattr(wiring["store"], "recent", boom)
    monkeypatch.setattr(wiring["store"], "recent_before", boom)
    await _call(wiring["tools"]["transcript_read"], limit=40)
    assert metrics.get("nora_tool_calls_total", tool="transcript_read", status="ok") == 1
    assert metrics.get("nora_tool_calls_total", tool="transcript_read", status="unavailable") == 1

async def test_a_refused_send_is_not_counted_as_a_sent_one(wiring):
    """Deliveries up to the cap succeed; the one past it is refused and reaches nothing.

    A refusal counted `ok` would inflate reported deliveries; the cap is read, not a literal."""
    from nora.agent.registry import ToolRegistry

    tools, metrics = wiring["tools"], wiring["metrics"]
    cap = ToolRegistry(zone=HONG_KONG).budgets()["message_send"]
    sent = [f"msg{i}" for i in range(cap)]
    for text in sent:
        assert await _call(tools["message_send"], text=text) == {"status": "ok"}
    assert (await _call(tools["message_send"], text="one too many"))["status"] == "refused"
    assert metrics.get("nora_tool_calls_total", tool="message_send", status="ok") == cap
    assert metrics.get("nora_tool_calls_total", tool="message_send", status="refused") == 1
    assert wiring["sink"].texts == sent

async def test_math_run_hands_back_the_expression_beside_the_result(wiring):
    """'s shape."""
    out = await _call(wiring["tools"]["math_run"], expression="1485/6")
    assert out["status"] == "ok"
    assert out["expression"] == "1485/6"
    assert out["result"] == "247.5"

async def test_math_run_is_counted_by_how_it_answered(wiring):
    """`ok` and `refused` counted apart. A refusal counted as `ok` would make
    «is the model writing expressions she can actually evaluate» unanswerable
    from `/metrics`, which is the  failure in a new place."""
    tools, metrics = wiring["tools"], wiring["metrics"]
    await _call(tools["math_run"], expression="(1200 + 285) / 5")
    await _call(tools["math_run"], expression="__import__('os').system('x')")
    assert metrics.get("nora_tool_calls_total", tool="math_run", status="ok") == 1
    assert metrics.get("nora_tool_calls_total", tool="math_run", status="refused") == 1

async def test_math_run_never_raises_into_the_agent_loop(wiring):
    """The rule the whole module is built around: an exception here costs the
    entire reply, and a turn that dies is silent rather than wrong ()."""
    for expression in ("2**9999999999", "(1).__class__", "1 +", "", "1/0",
                       "x", "lambda: 1", "(" * 5000 + "1" + ")" * 5000):
        out = await _call(wiring["tools"]["math_run"], expression=expression)
        assert out["status"] == "refused", expression
        assert out["note"], expression

async def test_math_run_does_not_echo_an_identifier_back_at_the_model(wiring):
    """`expression` is MODEL-SUPPLIED, and `+85290000101 + 0` is real arithmetic — a unary
    plus on an integer."""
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
    """ §3/§6: the description only NAMES `refused`; what to do with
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

async def test_gif_tools_bind_turn_candidate_and_audit_a_gif_only_reply(wiring):
    source = _GifSource()
    tools = {tool.tool_name: tool for tool in build_tools(
                                                deps=ToolDeps(
                                                    zone=HONG_KONG,
                                                    turn=TurnDeps(
                                                        store=wiring["store"],
                                                        conversation_id="g1",
                                                        conversation_type="group",
                                                        persons=wiring["persons"],
                                                        deliverer=wiring["deliverer"],
                                                        metrics=wiring["metrics"],
                                                        room=wiring["room"],
                                                    ),
                                                    collaborators=ToolCollaborators(conversation=ConversationDeps(giphy_source=source)),
                                                ),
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
