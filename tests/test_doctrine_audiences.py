"""Check the exact sections each occasion receives and reject empty sections.
Routing alone cannot establish whether a rule has the right meaning."""

import re

import pytest

from nora.doctrine.loader import DoctrineStore
from nora.domain.framing import ParticipationHeader, ProactiveHeader

# All four room audiences share the same rules.
AUTHORED = (
    "identity", "voice", "conduct", "constraints", "room-constraints",
)

# Pin the served sections because loader routing can differ from file declarations.
HER_AUDIENCES: dict[str, tuple[str, ...]] = {
    "tag": AUTHORED,
    "heartbeat": AUTHORED,
    "participation": AUTHORED,
    "proactive": AUTHORED,
    # Public replies cannot inherit a room relationship.
    "summons": (
        "identity", "public-voice", "public-conduct", "constraints", "public-constraints",
    ),
}

# A heading alone must fail even if the version and digest have been updated.
MIN_BODY_CHARS = 400

# This phrase must reach every room audience.
MULTI_MESSAGE = "the depth, medium and grouping follow what the person needs"
# Only optional occasions can count silence as success.
SILENCE = "silence is a complete answer"


def _bodies(store: DoctrineStore, audience: str) -> str:
    """The assembled bodies, section tags removed and whitespace collapsed.

    The collapse is for the NEGATIVE assertions. Doctrine prose is hard-wrapped,
    so a forbidden claim that happens to break across two lines matches nothing
    and `X not in _bodies(...)` passes while X is being served. Falsified: the
    may-speak sentence appended to `conduct.md` (which reaches heartbeat) across
    a line break is caught with the collapse and missed without it.

    It costs nothing on the positive side and makes needles insensitive to
    re-wrapping, which is worth having — but that is the side effect, not the
    reason.
    """
    text = store.get(applies_to=audience).text
    text = re.sub(r"<section[^>]*>|</section>|<nora_doctrine>|</nora_doctrine>", "", text)
    return re.sub(r"\s+", " ", text)


_SECTION_RE = re.compile(
    r'<section [^>]*\bname="(?P<name>[^"]+)"[^>]*>\n(?P<body>.*?)\n</section>',
    re.DOTALL,
)


def _sections_in(store: DoctrineStore, audience: str) -> dict[str, str]:
    """`name` -> that section's body, as the audience actually receives it.

    Parsed out of the ASSEMBLED text rather than read off the files, because
    the assembly is what reaches the model: a section that never got selected
    is simply absent here, and one that arrived empty has an empty body here.
    Both are invisible to `f'name="{x}"' in text`.

    **Fails closed on anything it cannot parse cleanly.** Section BODIES are not
    escaped — only attributes are — so a body containing a literal `</section>`
    followed by a second `<section … name="voice" …>` re-anchors the scan, and a
    plain dict comprehension keeps the LAST match for a duplicate name. That
    shape serves `voice` as a ~10-character section and every assertion below
    would pass. Counting the matches against the open tags, and refusing a
    repeated name, turns a silent pass into a loud failure. Hostile doctrine
    prose is far-fetched; a body that quotes the prompt format while explaining
    it is not.

    The guard counts OPEN tags, so one direction is left: a stray `</section>`
    with no opening partner truncates a parsed body rather than adding a
    section, and the count still matches. That can only produce a false RED —
    a body reading shorter than it was served — which is the safe direction.
    """
    text = store.get(applies_to=audience).doctrine_text
    matches = list(_SECTION_RE.finditer(text))
    assert len(matches) == text.count("<section "), (
        f"the {audience} assembly has {text.count('<section ')} open tags but "
        f"{len(matches)} parseable sections — a body is carrying section markup "
        f"and this helper can no longer say what was served"
    )
    sections: dict[str, str] = {}
    for m in matches:
        assert m["name"] not in sections, (
            f'two sections named {m["name"]!r} in the {audience} assembly'
        )
        sections[m["name"]] = m["body"]
    return sections


@pytest.mark.parametrize("audience", sorted(HER_AUDIENCES))
def test_no_audience_of_hers_is_degenerate(doctrine_store, audience: str):
    """Every audience she reads gets the full authored set, and every section
    it gets arrives with a body.

    Without the authored files she delivers with no profile and no constraints,
    and `LeakGuard`'s verbatim-leak corpus (R-6) is built from whatever the
    audience resolves to, so a thin audience is a thin corpus on exactly the
    path that speaks.

    `proactive` is the sharpest case: it speaks UNCALLED, off her own earlier
    intention, so an audience that resolved to almost nothing would go unnoticed.
    """
    sections = _sections_in(doctrine_store, audience)

    assert set(sections) == set(HER_AUDIENCES[audience]), (
        f"the {audience} audience resolved to {sorted(sections)}, expected "
        f"{sorted(HER_AUDIENCES[audience])} — a file's `applies_to` moved, or "
        f"`get()` stopped selecting it"
    )
    for name, body in sorted(sections.items()):
        assert len(body.strip()) >= MIN_BODY_CHARS, (
            f"{name} reaches the {audience} audience as {len(body.strip())} "
            f"characters (floor {MIN_BODY_CHARS}). A section tag with nothing "
            f"behind it is not doctrine — the audience is degenerate even "
            f"though the tag is emitted."
        )


def test_the_right_to_stay_silent_comes_with_the_offered_turn(doctrine_store):
    """A participation turn and a proactive one are OFFERED: silence answers them.
    A heartbeat turn is OBLIGED to speak, so the may-speak claim is false there.

    What a turn IS belongs with the turn, so the claim lives only in
    `ParticipationHeader` and `ProactiveHeader`, and no doctrine any audience
    reads may carry it, or it reaches the heartbeat, which assembles from the
    same authored files."""
    for header in (ParticipationHeader(), ProactiveHeader(rows=())):
        text = " ".join(header.render().split())
        assert "silence is a complete answer here, not a failure" in text, header
    # The base rate is the proactive turn's only (ParticipationHeader's
    # docstring says why).
    assert "most turns like this one end that way" in ProactiveHeader(rows=()).render()
    assert "most turns" not in ParticipationHeader().render()
    for audience in ("tag", "heartbeat", "participation", "proactive"):
        assert 'name="silence"' not in doctrine_store.get(applies_to=audience).text
        assert SILENCE not in _bodies(doctrine_store, audience), audience


def test_the_gate_instrument_is_not_in_the_participation_audience(doctrine_store):
    text = doctrine_store.get(applies_to="participation").text
    assert "When nobody called you" in text
    assert 'name="participation"' not in text


def test_the_multi_message_rule_survives_in_both_audiences(doctrine_store):
    """DEC-40 is not a silence rule and is true on a turn nobody called, so it
    must reach both the tag and heartbeat audiences.

    The needle is a fragment that does NOT span a line break — a longer phrase
    fails on whitespace, not on meaning.
    """
    assert MULTI_MESSAGE in " ".join(_bodies(doctrine_store, "tag").split()).lower()
    assert MULTI_MESSAGE in " ".join(_bodies(doctrine_store, "heartbeat").split()).lower()



_ROOM_RUNTIME_CONTEXT = (
    "<runtime_context>\n"
    "display_name: Nora\n"
    "trigger: nora.000\n"
    "language: zh-HK\n"
    "canary: test-canary\n"
    "</runtime_context>"
)


def test_the_summons_is_told_no_language_and_every_room_occasion_still_is(doctrine_store):
    """The language hint is the configured GROUP default, and a public comment
    is not the group. A summons that carried `language: yue-Hant-HK` in its
    runtime context would answer an English comment in Cantonese. The language
    follows the comment (public/voice.md), so the summons gets no `language:`
    line at all, and every room occasion keeps its block byte-identical.
    """
    summons = doctrine_store.get(applies_to="summons")
    assert not [line for line in summons.text.splitlines() if line.startswith("language:")]
    assert "language:" not in summons.runtime_context
    assert "canary: test-canary" in summons.runtime_context
    for audience in ("tag", "heartbeat", "participation", "proactive"):
        doctrine = doctrine_store.get(applies_to=audience)
        assert doctrine.runtime_context == _ROOM_RUNTIME_CONTEXT, audience
        assert doctrine.text.endswith(_ROOM_RUNTIME_CONTEXT), audience


def test_the_summons_carries_no_room_media_mechanics(doctrine_store):
    """Only room occasions receive media and transcript instructions."""
    summons = doctrine_store.get(applies_to="summons").text
    assert "Pictures, clips and voice notes" not in summons
    assert "transcript" not in summons
    assert "[image a3f2c1" not in summons
    for audience in ("tag", "heartbeat", "participation", "proactive"):
        doctrine = doctrine_store.get(applies_to=audience)
        assert "# Pictures, clips and voice notes" in doctrine.text, audience
        assert "[image a3f2c1" in doctrine.text, audience
        names = [s.name for s in doctrine.sections]
        assert names[-2:] == ["constraints", "room-constraints"], (audience, names)
