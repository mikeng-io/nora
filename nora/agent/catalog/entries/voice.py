from __future__ import annotations

from nora.agent.catalog.model import ForPeople, NativeTool

TOOLS = {
    "music_play": NativeTool(
        4,
        tool_class="noticed",
        for_people=ForPeople(
            "music", "Play a song",
            "Plays a song for the group.",
        ),
        outside=True,
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
        hot_on=frozenset({"voice"}),
    ),
    "music_cancel": NativeTool(
        4,
        tool_class="noticed",
        for_people=ForPeople(
            "music", "Skip or stop the music",
            "Skips a song, or turns the music off.",
        ),
        hot_on=frozenset({"voice"}),
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "music_update": NativeTool(
        4,
        tool_class="noticed",
        for_people=ForPeople(
            "music", "Change what comes next",
            "Changes which song comes next, or how loud the music is.",
        ),
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
        hot_on=frozenset({"voice"}),
    ),
    "music_read": NativeTool(
        4,
        tool_class="look",
        for_people=ForPeople(
            "music", "What is playing",
            "Tells what is playing and what comes next.",
        ),
        source_tier="confirmed",
        cacheable=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
        hot_on=frozenset({"voice"}),
    ),
}
