import json
import re
from pathlib import Path
from uuid import UUID

from nora.agent.catalog.groups import (
    NATIVE_TOOL_BUDGETS,
)
from nora.agent.guards import Deliverer
from nora.agent.markdown import render_markdown
from nora.agent.outbound import OutboundComposer
from nora.agent.tools import build_tools
from nora.domain.models import PersonRef
from nora.domain.notes import note_handle
from nora.domain.utf16 import utf16_len
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import (
    FakeRosterSource,
)
from tests.fakes import SinkSender
from tests.test_tools import (
    TARGET,
    UNREACHABLE_TRANSIT,
    _assert_noted,
    _call,
    _GifSource,
    _Picker,
    _tools_over,
)
from tests.test_tools import (
    wiring as wiring,
)
from tests.test_tools import (
    wiring_with as wiring_with,
)


def test_every_declared_tool_is_built(wiring):
    assert set(wiring["tools"]) == {
        # Verbatim attribution over recorded history.
        "transcript_search",
        "clock_read",
        "transcript_read",
        "message_send",
        "gif_search",
        # The room tools.
        "room_list",
        "member_update",
        # The observation Record's task reads (docs/design/platform/observations.md
        # 05): built like every closure; with no observation store wired they
        # answer `unavailable` rather than `nothing_found`.
        "poll_list",
        "poll_read",
        "observation_query",
        # Built here like every closure; only a Dreamer loop is OFFERED them
        # (`nora.agent.surface.DREAMER_LOOP_TOOLS`).
        "social_read",
        "member_list",
        "member_search",
        "math_run",
        "transit_read",
        "route_search",
        "place_read",
        "place_list",
        "location_read",
        # the fetch surface — coordinate to place, the read half.
        # the derived-presence history tool (where someone HAS BEEN).
        "location_query",
        # Where someone usually is, from the Tier 4 forecast.
        "routine_read",
        # Live digital activity (online / playing / voice).
        "activity_read", "activity_query",
        "media_fetch",
        # A shared file link, read as text.
        "file_fetch",
        "image_create",
        "media_search",
        "web_search",
        "web_fetch",
        # x_read and x_search:
        # READ-ONLY X via the host bridge.
        "x_read",
        "x_search",
        # linkedin_read and linkedin_search: READ-ONLY LinkedIn via
        # the same host bridge, inert unless [social.linkedin] enabled.
        "linkedin_read",
        "linkedin_search",
        # instagram_read: a person's Instagram
        # profile or story, over the instagram-bridge.
        "instagram_read",
        # instagram_search: Instagram
        # accounts matching free text, over the instagram-bridge.
        "instagram_search",
        "social_engage",
        "social_relation",
        "weather_read",
        # TD open-data parking vacancy (data.gov.hk hk-td-tis_5).
        "parking_read",
        # Google Nearby Search parking discovery around a named place/position.
        "parking_search",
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
        # Nora's computer.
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
        # Subagents.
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
        # one kept memo of the unit.
    }


def test_read_peer_card_is_gone_from_the_table():
    """An unscoped lookup by platform identifier would expose people outside the room."""
    from nora.agent.catalog.entries import NATIVE_TOOLS

    assert "read_peer_card" not in NATIVE_TOOLS
    assert "read_peer_card" not in NATIVE_TOOL_BUDGETS


def test_exactly_these_tools_are_cacheable():
    from nora.agent.catalog.entries import NATIVE_TOOLS
    cacheable = {name for name, spec in NATIVE_TOOLS.items() if spec.cacheable}
    assert cacheable == {
        "place_read", "route_search", "web_search", "web_fetch", "weather_read", "transit_read",
        # x_read and x_search: a public social read carries no
        # room/person disclosure decision baked into the moment it ran, the
        # same exemption shape as `web_search`/`web_fetch`.
        "music_read", "x_read", "x_search",
        # instagram_search: free text in,
        # public accounts out, no roster or Tier 0 decision in the answer.
        "instagram_search",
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


_DOCTRINE = Path(__file__).resolve().parents[2] / "nora" / "doctrine"

# name -> scope folder, same table as tests/test_doctrine_content.py::_SCOPE_FOLDER.
_DOCTRINE_SCOPE_FOLDER = {
    "identity": "core", "constraints": "core",
    "voice": "rooms", "conduct": "rooms",
    "reaction": "instruments",
}


def _flat(name: str) -> str:
    folder = _DOCTRINE_SCOPE_FOLDER[name]
    return " ".join((_DOCTRINE / folder / f"{name}.md").read_text().split())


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
    """A stray conversation argument must leave delivery bound to the invoking room."""
    for name, supplied, expected in (
        ("message_send", {"conversation_id": "gEVIL", "conversation_type": "group",
                        "text": "hi"}, {"text": "hi", "reply_to": None, "more": False,
                                       "heads_up": False, "room": None, "media": None,
                                       "reaction": None, "caption": None,
                                       "handoff_note": None}),
        ("transcript_read", {"conversation_id": "gEVIL", "limit": 5},
         {"limit": 5, "before": None, "thread": None, "kind": "all", "room": None}),
    ):
        assert wiring["tools"][name]._metadata.validate_input(supplied) == expected


async def test_reply_send_delegates_to_the_deliverer(wiring):
    assert await _call(wiring["tools"]["message_send"], text="hello") == {"status": "ok"}
    assert wiring["sink"].texts == ["hello"]
    assert wiring["deliverer"].delivered is True


def test_strip_media_markers_covers_all_marker_shapes():
    """The visible reply must omit custody handles for delivered attachments."""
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


JORDAN_ACI = str(UUID(int=1))
OTHER_ACI = str(UUID(int=2))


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
        "message_send's schema shows the model no @handle example, so the "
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

        present = OutboundComposer(
            platform="signal", conversation_id="g1", persons=persons,
            metrics=Metrics(),
            roster_source=FakeRosterSource(groups={"g1": (frozenset({JORDAN_ACI}),)}),
        )
        # The composer takes a `Styled` — the reply and its style
        # ranges never travel separately — so the advertised line goes
        # through the same one-interpretation path a real reply does.
        out = await present.compose(render_markdown(line))
        (mention,) = out.mentions
        assert out.text == line                        # the text is never rewritten
        assert mention.recipient == JORDAN_ACI
        assert mention.start == utf16_len(line[:line.index(handle)])
        assert mention.length == utf16_len(handle)
        assert JORDAN_ACI not in out.text                # the id is never text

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


# ---- every tool call is counted, by outcome ---------------------------------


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
    cap = ToolRegistry().budgets()["message_send"]
    sent = [f"msg{i}" for i in range(cap)]
    for text in sent:
        assert await _call(tools["message_send"], text=text) == {"status": "ok"}
    assert (await _call(tools["message_send"], text="one too many"))["status"] == "refused"
    assert metrics.get("nora_tool_calls_total", tool="message_send", status="ok") == cap
    assert metrics.get("nora_tool_calls_total", tool="message_send", status="refused") == 1
    assert wiring["sink"].texts == sent

async def test_parking_search_unavailable_without_route_source(wiring):
    """No RouteClient wired (`route_source` None — every offline/eval
    composition) → the tool answers `unavailable`, never a crash."""
    tools = wiring["tools"]
    assert "parking_search" in tools
    out = await tools["parking_search"](place="銅鑼灣")
    assert out["status"] == "unavailable"


# A held send and a refusal both return False but have different tool outcomes.


def _held_tools(wiring):
    """The same tool set, over a Deliverer that holds every send."""
    store, doctrine = wiring["store"], wiring["doctrine"]
    held = Deliverer(
        store=store, adapter=SinkSender(), target=TARGET, doctrine=doctrine,
        canary="C", tag_id="t-held", nora_sender_id="nora",
        message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="summons",
        metrics=Metrics(), send_permitted=False,
    )
    tools = build_tools(
        store=store, conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=held,
        metrics=Metrics(), room=wiring["room"],
        transit_source=UNREACHABLE_TRANSIT, question="who is here",
        context_window=40, unit_for=lambda *_a: "ws-main",
    )
    return {t.tool_name: t for t in tools}, held


async def test_reply_send_tells_a_held_message_apart_from_a_refused_one(wiring):
    tools, held = _held_tools(wiring)

    answer = await _call(tools["message_send"], text="天水圍而家 28 度。")

    assert answer["status"] == "held_for_review", (
        "a held reply that reads as a failure is what makes the model rewrite "
        "it and call again"
    )
    assert held.held_texts == ("天水圍而家 28 度。",)


async def test_reply_send_still_says_refused_when_a_guard_stops_it(wiring):
    """The contrast that keeps the fix honest: a REAL refusal must not read as
    a hold, or the model would stop retrying things it should retry."""
    sink = SinkSender()
    capped = Deliverer(
        store=wiring["store"], adapter=sink, target=TARGET,
        doctrine=wiring["doctrine"],
        canary="C", tag_id="t-capped", nora_sender_id="nora",
        message_cap=1, audience="tag", metrics=Metrics(),
    )
    tools = {t.tool_name: t for t in build_tools(
        store=wiring["store"], conversation_id="g1", conversation_type="group",
        persons=wiring["persons"], deliverer=capped,
        metrics=Metrics(), room=wiring["room"],
        transit_source=UNREACHABLE_TRANSIT, question="who is here",
        context_window=40, unit_for=lambda *_a: "ws-main",
    )}

    assert await _call(tools["message_send"], text="first") == {"status": "ok"}
    assert (await _call(tools["message_send"], text="second"))["status"] == "refused"
    assert capped.held_count == 0


# ---- a note title survives the trip through the index -----------------------


def test_the_handle_still_ignores_case_and_surrounding_space():
    """The properties that hold alongside it — a
    model that types the line back with a trailing space, or in another case,
    has not named a different note."""
    assert note_handle("  Dinner & Drinks  ") == note_handle("dinner & drinks")


def test_a_quote_finds_the_platform_id_under_EITHER_spelling():
    """Discord and WhatsApp key the platform's own message id `id`; Instagram's
    bridge event keys it `message_id`. Reading only `id` would send every threaded
    reply the model makes on Instagram out UNTHREADED — delivered, marked
    `sent`, no visual thread, and nothing logged, because a missing quote id is
    a documented degradation rather than an error.

    PROBE: drop `message_id` from the tuple and the Instagram case reds.
    """
    from nora.conversation.adapters.tools.shared import platform_message_id_of

    assert platform_message_id_of({"id": "1234567890"}) == "1234567890"
    assert platform_message_id_of({"message_id": "mid.$gAASG4nv"}) == "mid.$gAASG4nv"
    # `id` wins when both are present: it is the older spelling and the one
    # three platforms already store, so a row carrying both is not Instagram's.
    assert platform_message_id_of({"id": "a", "message_id": "b"}) == "a"


def test_a_quote_id_is_never_guessed_from_an_unusable_row():
    """A quote is an enhancement. Threading a reply onto the WRONG message is
    worse than not threading it, so anything unusable is None rather than
    coerced — including `True`, which `str()` would happily turn into the
    message id "True"."""
    from nora.conversation.adapters.tools.shared import platform_message_id_of

    assert platform_message_id_of({}) is None
    assert platform_message_id_of({"id": ""}) is None
    assert platform_message_id_of({"id": True, "message_id": "mid.$real"}) == "mid.$real"
    assert platform_message_id_of("not a dict") is None
    assert platform_message_id_of(None) is None


async def test_room_send_with_no_relay_wired_carries_a_note(wiring):
    """`room_send`'s own unwired path; every relay outcome is pinned in
    `tests/test_relay.py`."""
    out = await _call(_tools_over(wiring, wiring["deliverer"])["message_send"],
                      room="signal", text="we're starting")
    _assert_noted("message_send/unwired", out, "unavailable")


def test_reply_send_accepts_a_null_more_instead_of_failing_the_send(wiring):
    """A model that writes `"more": null` must still get its reply sent, and a
    "true" string is the same True the guard reads."""
    validate = wiring["tools"]["message_send"]._metadata.validate_input
    assert validate({"text": "hi", "more": None})["more"] is None
    assert validate({"text": "hi", "more": "true"})["more"] is True


class _RecordingRelay:
    """Records every `send` the tool makes, and answers `ok` the way a relay with a room would."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def send(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        return {"status": "ok", "note": "passed on"}


async def test_room_send_on_a_relayed_turn_is_refused_and_relays_nothing(wiring):
    """A relayed turn refuses a second destination before contacting the relay."""
    relay = _RecordingRelay()
    tools = _tools_over(wiring, wiring["deliverer"], relay=relay, relay_turn=True)
    out = await _call(tools["message_send"], room="signal", text="pass this on")
    assert out["status"] == "refused"
    assert relay.calls == []


async def test_room_send_on_an_ordinary_turn_still_reaches_the_relay(wiring):
    """The positive control: the same call off a relayed turn is handed to the relay."""
    relay = _RecordingRelay()
    tools = _tools_over(wiring, wiring["deliverer"], relay=relay, relay_turn=False)
    out = await _call(tools["message_send"], room="signal", text="pass this on")
    assert out["status"] == "ok"
    assert len(relay.calls) == 1
    assert relay.calls[0]["room"] == "signal"
    assert "platform" not in relay.calls[0]
    schema = tools["message_send"].tool_spec["inputSchema"]["json"]
    assert schema["properties"]["room"]["type"] == "string"
    assert "enum" not in schema["properties"]["room"]
    assert "platform" not in schema["properties"]


async def test_the_reaction_picker_reads_the_canonical_public_name(wiring, wiring_with):
    from nora.domain.models import DeliveryStatus, TranscriptRow

    own = TranscriptRow(id=100, sender_id="self", sender_name="PreviousLabel", ts=1,
                        body="I checked it", is_nora=True,
                        delivery_status=DeliveryStatus.SENT, raw_json=None)
    picker = _Picker(None)
    tools = wiring_with(display_name="AgentAlpha", transcript=(own,),
                        giphy_source=_GifSource(), reaction_picker=picker)
    assert await _call(tools["message_send"], text="係囉") == {"status": "ok"}
    assert picker.asked == ["係囉"]
    assert picker.recent == ["AgentAlpha: I checked it"]
