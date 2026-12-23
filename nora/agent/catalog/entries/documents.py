from __future__ import annotations

from nora.agent.catalog.model import ForPeople, NativeTool

TOOLS = {
    "document_publish": NativeTool(
        12,
        tool_class="shared_work",
        for_people=ForPeople(
            "documents", "Make a document",
            "Makes a document that people open in the web app.",
        ),
        read_only=False,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
    "document_read": NativeTool(
        4,
        tool_class="look",
        for_people=ForPeople(
            "documents", "Read a document",
            "Reads a document.",
        ),
        as_of=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "document_list": NativeTool(
        4,
        tool_class="look",
        for_people=ForPeople(
            "documents", "List the documents",
            "Lists the documents.",
        ),
        time_shiftable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "document_revise": NativeTool(
        4,
        tool_class="shared_work",
        for_people=ForPeople(
            "documents", "Change a document",
            "Changes a document that is already there.",
        ),
        time_shiftable=False,
        read_only=False,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "document_set_status": NativeTool(
        4,
        tool_class="shared_work",
        for_people=ForPeople(
            "documents", "Archive or delete a document",
            "Archives, deletes or restores a document.",
        ),
        read_only=False,
        side_effect_state="confirmed",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
}
