"""What a refused plan for another chat says where its person may have words prepared for that
chat (docs/design/identity/direct-messages.md «When Nora writes first»)."""

from typing import Any

from nora.memory.domain.asked_change import other_chats

DRAFT_NOW = (
    "What you plan here arrives in this private chat only, and this names another chat. If it is "
    "to be written there, do not plan it: tell the person now that from here you cannot write "
    "there later, and offer what you can do now. If it is a reminder for this person themselves, "
    "state it again without the room. draft_create prepares words for that chat now, and they go "
    "out once approved.")


async def may_draft(deps: Any, plan: dict) -> bool:
    """Whether this turn has `draft_create` and its person may use it for every chat of `plan`."""
    relay = getattr(deps, "relay", None)
    if relay is None or deps.relay_turn or (
            deps.grant is not None and "draft_create" not in deps.grant):
        return False
    here = {"from_platform": deps.relay_platform, "from_conversation_id": deps.conversation_id}
    chats = {room for _, room in other_chats(plan, ":".join(here.values()))}
    return bool(chats) and all(
        [await relay.may_draft(room, deps.relay_requester, **here) for room in chats])
