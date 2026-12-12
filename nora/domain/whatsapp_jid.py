"""Parse WhatsApp addresses and normalize their account identifiers."""

from dataclasses import dataclass

PHONE_SERVER = "s.whatsapp.net"
LID_SERVER = "lid"


@dataclass(frozen=True)
class JidParts:
    """One JID decomposed: `<user>[:<device>]@<server>`.

    `device` is Baileys' multi-device suffix (`85290000100:12@…`). It is
    parsed out and then deliberately UNUSED everywhere: two devices of one
    account must resolve to one identity, and matching on a device suffix
    would make a phone upgrade silently unmap a person."""

    user: str
    server: str
    device: str | None = None


def parse_jid(jid: str) -> JidParts | None:
    """`<user>[:<device>]@<server>`, or None for anything that is not that.

    Total by construction: the bridge forwards Baileys' fields unmodified,
    so a malformed value is a real input, not a hypothetical one."""
    if not isinstance(jid, str):
        return None
    user_part, sep, server = jid.rpartition("@")
    if not sep or not user_part or not server:
        return None
    user, colon, device = user_part.partition(":")
    if not user:
        return None
    return JidParts(user=user, server=server, device=device if colon else None)


def phone_form(digits: str) -> str:
    """`"+85290000100"` — the one shape a phone number takes anywhere Nora
    matches on it: `sender_id`, mention values, quote authors, self aliases.

    The SAME shape Signal's E.164 values take, on purpose: an
    `identity.toml` entry reads identically whichever platform it came from."""
    return f"+{digits.strip().lstrip('+')}"


def lid_form(digits: str) -> str:
    """Bare digits — the shape the `lid` id-kind in `nora.domain.identity`
    already declares. A LID is NOT a phone number and never gets a `+`:
    conflating the two would let one account's LID match another's phone."""
    return digits.strip().lstrip("+")
