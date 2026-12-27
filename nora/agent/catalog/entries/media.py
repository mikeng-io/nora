from __future__ import annotations

from nora.agent.catalog.model import ForPeople, NativeTool
from nora.agent.link_owners import LinkInput

TOOLS = {
    "media_fetch": NativeTool(
        16,
        tool_class="look",
        for_people=ForPeople(
            "media", "Look at a picture or a video",
            "Looks at a picture or a video, or listens to a voice note.",
        ),
        outside=True,
        outlasts_talk=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
        link_inputs=(
            LinkInput(
                "url",
                unless="code",
                not_clause=", not a picture or video file",
                then=", then look at the media it returns",
                verb="read",
                accepts=("file_fetch",),
            ),
        ),
    ),
    "image_create": NativeTool(
        4,
        tool_class="noticed",
        for_people=ForPeople(
            "media", "Make a picture",
            "Draws a picture, or changes one.",
        ),
        outside=True,
        read_only=False,
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
    "video_create": NativeTool(
        4,
        tool_class="delegation",
        for_people=ForPeople(
            "media", "Make a video clip",
            "Makes a short video clip.",
        ),
        outside=True,
        read_only=False,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
    "media_search": NativeTool(
        4,
        tool_class="look",
        for_people=ForPeople(
            "media", "Find a picture or a clip",
            "Finds a picture or a clip that was sent or made before.",
        ),
        as_of=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
}
