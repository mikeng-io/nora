from __future__ import annotations

from nora.agent.catalog.entries.agenda import TOOLS as _T_AGENDA
from nora.agent.catalog.entries.computer import TOOLS as _T_COMPUTER
from nora.agent.catalog.entries.conversation import TOOLS as _T_CONVERSATION
from nora.agent.catalog.entries.documents import TOOLS as _T_DOCUMENTS
from nora.agent.catalog.entries.location import TOOLS as _T_LOCATION
from nora.agent.catalog.entries.media import TOOLS as _T_MEDIA
from nora.agent.catalog.entries.memory import TOOLS as _T_MEMORY
from nora.agent.catalog.entries.people import TOOLS as _T_PEOPLE
from nora.agent.catalog.entries.runtime import TOOLS as _T_RUNTIME
from nora.agent.catalog.entries.social import TOOLS as _T_SOCIAL
from nora.agent.catalog.entries.subagents import TOOLS as _T_SUBAGENTS
from nora.agent.catalog.entries.voice import TOOLS as _T_VOICE

_ALL = {
    **_T_RUNTIME,
    **_T_LOCATION,
    **_T_PEOPLE,
    **_T_CONVERSATION,
    **_T_MEMORY,
    **_T_SOCIAL,
    **_T_MEDIA,
    **_T_COMPUTER,
    **_T_VOICE,
    **_T_AGENDA,
    **_T_DOCUMENTS,
    **_T_SUBAGENTS,
}
_KEY_ORDER = [
    "clock_read",
    "math_run",
    "route_search",
    "location_read",
    "place_read",
    "place_list",
    "location_query",
    "routine_read",
    "activity_read",
    "activity_query",
    "transcript_search",
    "transcript_read",
    "room_list",
    "poll_list",
    "poll_read",
    "poll_create",
    "poll_vote",
    "observation_query",
    "social_read",
    "member_list",
    "member_search",
    "member_update",
    "recognition_cancel",
    "graph_read",
    "graph_search",
    "graph_commit",
    "media_fetch",
    "file_fetch",
    "image_create",
    "video_create",
    "media_search",
    "web_search",
    "web_fetch",
    "x_read",
    "x_search",
    "linkedin_read",
    "linkedin_search",
    "instagram_read",
    "instagram_search",
    "social_engage",
    "social_relation",
    "music_play",
    "music_cancel",
    "music_update",
    "music_read",
    "graph_dispute",
    "computer_run",
    "computer_read",
    "computer_write",
    "computer_edit",
    "computer_export",
    "computer_import",
    "computer_session_list",
    "web_browse",
    "computer_capture",
    "computer_cancel",
    "document_publish",
    "document_read",
    "document_list",
    "document_revise",
    "document_set_status",
    "subagent_create",
    "subagent_list",
    "subagent_read",
    "subagent_cancel",
    "checkpoint_update",
    "version_list",
    "version_read",
    "message_send",
    "gif_search",
    "tool_load",
    "skills",
]
NATIVE_TOOLS = {k: _ALL[k] for k in _KEY_ORDER}
#: The tools core declares; an enabled plugin's entries join `NATIVE_TOOLS` at startup, never this.
CORE_TOOL_NAMES: frozenset[str] = frozenset(NATIVE_TOOLS)


def is_own_tool(name: str) -> bool:
    """Whether Nora's own code chose this name; an outside server chooses its tools' names."""
    return name in NATIVE_TOOLS or name == "graph_propose"  # a wake's, declared beside its surface
