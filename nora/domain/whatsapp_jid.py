"""Parse WhatsApp addresses and normalize their account identifiers."""

from dataclasses import dataclass

PHONE_SERVER = "s.whatsapp.net"
LID_SERVER = "lid"


@dataclass(frozen=True)
class JidParts:
    """Ignore the device suffix for identity because replacing a phone must not change the
    account.
    """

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
    """Canonicalize phone numbers to the same international form as Signal so identity entries
    compare across platforms.
    """
    return f"+{digits.strip().lstrip('+')}"


def lid_form(digits: str) -> str:
    """Bare digits — the shape the `lid` id-kind in `nora.domain.identity`
    already declares. A LID is NOT a phone number and never gets a `+`:
    conflating the two would let one account's LID match another's phone."""
    return digits.strip().lstrip("+")


def direct_identifier(platform: str, address: str) -> str | None:
    """The identifier a direct conversation's address names: WhatsApp's jid in phone or
    LID form, any other platform's address as it is."""
    if platform != "whatsapp":
        return address
    jid = parse_jid(address)
    if jid is None or jid.server not in (PHONE_SERVER, LID_SERVER):
        return None
    return phone_form(jid.user) if jid.server == PHONE_SERVER else lid_form(jid.user)


def direct_addresses(platform: str, identifier: str) -> tuple[str, ...]:
    """The conversation ids a direct room may be stored under, for one of its identifiers."""
    if platform != "whatsapp":
        return (identifier,)
    server = PHONE_SERVER if identifier.startswith("+") else LID_SERVER
    return (identifier, f"{identifier.lstrip('+')}@{server}")
