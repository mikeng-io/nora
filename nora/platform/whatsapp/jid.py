"""Normalize WhatsApp JIDs for exact policy and identity matching. Phone form is "+" and digits,
like Signal's E.164, so identity.toml reads the same on both; lid form is bare digits."""

from __future__ import annotations

from nora.domain.whatsapp_jid import LID_SERVER, PHONE_SERVER, lid_form, parse_jid, phone_form

# Status broadcasts and newsletters are feeds outside conversation scope.
GROUP_SERVER = "g.us"
NEWSLETTER_SERVER = "newsletter"


def is_group_jid(jid: str) -> bool:
    parts = parse_jid(jid)
    return parts is not None and parts.server == GROUP_SERVER


def is_lid_jid(jid: str) -> bool:
    parts = parse_jid(jid)
    return parts is not None and parts.server == LID_SERVER


def is_phone_jid(jid: str) -> bool:
    parts = parse_jid(jid)
    return parts is not None and parts.server == PHONE_SERVER


def is_broadcast(jid: str) -> bool:
    """`status@broadcast` (or any other `@broadcast`) — a feed, not a room."""
    parts = parse_jid(jid)
    return parts is not None and parts.server == "broadcast"


def is_newsletter(jid: str) -> bool:
    parts = parse_jid(jid)
    return parts is not None and parts.server == NEWSLETTER_SERVER


def conversation_id_for(chat_jid: str, resolved_phone: str | None) -> str:
    """Keep group JIDs verbatim. Prefer a known phone JID for direct chats and fall back to the raw
    LID so exact admission and outbound addressing agree."""
    if is_group_jid(chat_jid):
        return chat_jid
    if resolved_phone:
        return f"{lid_form(resolved_phone)}@{PHONE_SERVER}"
    return chat_jid


def sender_form(
    sender_jid: str, sender_phone: str | None, sender_lid: str | None
) -> str:
    """Prefer phone then LID for stability when Baileys switches forms. An unresolved raw JID
    matches no identity."""
    if sender_phone:
        return phone_form(sender_phone)
    if sender_lid:
        return lid_form(sender_lid)
    return sender_jid
