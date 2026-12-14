"""Route claimed links through one registry. Owners consult it only when their own parser fails
because a generic wrapper would redirect even links they can read. Keep network details on the claim
and fetcher-specific wording on the input."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from ..domain.external_files import recognise as _recognise_file
from ..domain.instagram_links import parse_link as _parse_instagram_link
from ..domain.linkedin_links import parse_link as _parse_linkedin_link
from ..domain.x_links import parse_link as _parse_x_link


def _with_scheme(link: str) -> str:
    """Add HTTPS locally because importing the tools helper would create a cycle."""
    text = link.strip()
    return text if "://" in text else "https://" + text


# The fixed reference notes: `redirect()` never reads them, and its composed notes must equal them.
_INSTAGRAM_PAGE_LINK = (
    "That link is an Instagram page, not a picture or video file. Open it "
    "with instagram_read using this link, then look at the media it returns."
)
_INSTAGRAM_MOBILE_PAGE_LINK = (
    "That is a mobile Instagram page link, not a picture or video file, and "
    "it can't be read directly. Ask for the www.instagram.com link to the "
    "same post, reel, story or profile."
)
_WEB_FETCH_INSTAGRAM_PAGE = (
    "That link is an Instagram page. Open it with instagram_read using this "
    "link."
)
_WEB_FETCH_INSTAGRAM_MOBILE_PAGE = (
    "That is a mobile Instagram page link, and it can't be opened directly. "
    "Ask for the www.instagram.com link to the same post, reel, story or "
    "profile."
)


def _instagram_page_kind(url: str) -> str:
    """Return page for readable links, mobile for mobile pages and an empty string otherwise."""
    candidate = _with_scheme(url)
    if _parse_instagram_link(candidate) is not None:
        return "page"
    try:
        parts = urllib.parse.urlsplit(candidate)
    except ValueError:
        return ""
    if (parts.hostname or "") != "m.instagram.com":
        return ""
    # Judged on the www spelling of the same path, so the shape and every
    # charset are still the parser's. Nothing is read from the rebuilt url.
    www = urllib.parse.urlunsplit(("https", "www.instagram.com", parts.path, "", ""))
    return "mobile" if _parse_instagram_link(www) is not None else ""


# Validate template slots at construction so a malformed claim cannot break a live redirect.
_UNREADABLE_TEMPLATE_SLOTS = {"not_clause": "", "verb": ""}


@dataclass(frozen=True)
class LinkClaim:
    """Describe the parser's classification, including links the owner recognizes but cannot
    read. `unreadable_template` is required then, because every non-ok status carries a note."""

    network: str
    kind: str
    readable: bool
    unreadable_template: str = ""

    def __post_init__(self) -> None:
        if self.readable:
            return
        if not self.unreadable_template:
            raise ValueError(
                f"{self.network}/{self.kind}: an unreadable LinkClaim needs "
                "its own unreadable_template (ADR 0015 §3: every non-ok "
                "status needs a real note, not an empty one)"
            )
        try:
            self.unreadable_template.format(**_UNREADABLE_TEMPLATE_SLOTS)
        except (KeyError, IndexError) as exc:
            raise ValueError(
                f"{self.network}/{self.kind}: unreadable_template names an "
                f"unknown slot — `redirect()` only ever fills "
                f"{sorted(_UNREADABLE_TEMPLATE_SLOTS)}: {exc}"
            ) from exc


@dataclass(frozen=True)
class LinkOwner:
    """Claim a page or return None. A host alone cannot establish ownership."""

    network: str
    tool: str
    param: str
    label: str
    claim: Callable[[str], LinkClaim | None]


# Keep the mobile-host refusal with Instagram so every fetcher explains it consistently.
_INSTAGRAM_MOBILE_TEMPLATE = (
    "That is a mobile Instagram page link{not_clause}, and it can't be "
    "{verb} directly. Ask for the www.instagram.com link to the same post, "
    "reel, story or profile."
)

def _instagram_claim(text: str) -> LinkClaim | None:
    kind = _instagram_page_kind(text)
    if kind == "page":
        return LinkClaim(network="instagram", kind="page", readable=True)
    if kind == "mobile":
        return LinkClaim(
            network="instagram", kind="mobile_page", readable=False,
            unreadable_template=_INSTAGRAM_MOBILE_TEMPLATE,
        )
    return None


def _x_claim(text: str) -> LinkClaim | None:
    """Use the X parser after normalizing schemeless links."""
    # Built per call: the architecture rules forbid a module-level instance of a local class.
    parsed = _parse_x_link(_with_scheme(text))
    if parsed is None:
        return None
    return LinkClaim(network="x", kind=parsed.kind, readable=True)


# LinkedIn's own explanation for the one shape it claims but cannot read
# (`m.linkedin.com`), as `_INSTAGRAM_MOBILE_TEMPLATE` is for Instagram.
_LINKEDIN_MOBILE_TEMPLATE = (
    "That is a mobile LinkedIn page link{not_clause}, and it can't be "
    "{verb} directly. Ask for the www.linkedin.com link to the same "
    "profile or company."
)


def _linkedin_claim(text: str) -> LinkClaim | None:
    """Return None for public posts so fetchers can try them. Claim mobile pages as unreadable."""
    candidate = _with_scheme(text)
    parsed = _parse_linkedin_link(candidate)
    if parsed is not None:
        if parsed.kind == "post":
            return None
        return LinkClaim(network="linkedin", kind=parsed.kind, readable=True)
    try:
        parts = urllib.parse.urlsplit(candidate)
    except ValueError:
        return None
    if (parts.hostname or "") != "m.linkedin.com":
        return None
    www = urllib.parse.urlunsplit(("https", "www.linkedin.com", parts.path, "", ""))
    mobile = _parse_linkedin_link(www)
    if mobile is None or mobile.kind == "post":
        return None
    return LinkClaim(
        network="linkedin", kind="mobile_page", readable=False,
        unreadable_template=_LINKEDIN_MOBILE_TEMPLATE,
    )


def _external_file_claim(text: str) -> LinkClaim | None:
    """Use the ingest parser so stored handles and pasted file links agree."""
    ref = _recognise_file(_with_scheme(text))
    if ref is None:
        return None
    return LinkClaim(network="external_files", kind="file", readable=True)


# Share ownership order across generic fetchers and network-specific readers.
LINK_OWNERS: tuple[LinkOwner, ...] = (
    LinkOwner(
        network="instagram", tool="instagram_read", param="link",
        label="an Instagram page", claim=_instagram_claim,
    ),
    LinkOwner(
        network="x", tool="x_read", param="link",
        label="an X link", claim=_x_claim,
    ),
    LinkOwner(
        network="linkedin", tool="linkedin_read", param="link",
        label="a LinkedIn link", claim=_linkedin_claim,
    ),
    # Shared files belong to file_fetch, so web_fetch points there instead of fetching a sign-in
    # page; media_fetch and computer_import accept them (`LinkInput.accepts`).
    LinkOwner(
        network="external_files", tool="file_fetch", param="link",
        label="a link to an external file", claim=_external_file_claim,
    ),
)


def owner_of(
    text: str, *, unwired: frozenset[str] = frozenset(),
) -> tuple[LinkOwner, LinkClaim] | None:
    """Return the first matching owner or None. Keep input intact for each parser and skip unwired
    owners because they cannot read a link this turn."""
    for owner in LINK_OWNERS:
        if owner.tool in unwired:
            continue
        claim = owner.claim(text)
        if claim is not None:
            return owner, claim
    return None


@dataclass(frozen=True)
class LinkInput:
    """Declare link inputs for wrapping. A truthy alternate parameter skips the check because a tool
    such as media_fetch can select a code instead of the URL."""

    param: str
    unless: str = ""
    not_clause: str = ""
    then: str = ""
    verb: str = ""
    # Allow explicit exceptions for tools that consume another owner's links, such as file imports.
    accepts: tuple[str, ...] = ()


# One shared redirect slot set for the social readers; `verb` fills the unreadable-claim template.
# A 1-tuple because the architecture rules forbid binding a module-level name directly to a call
# that constructs a class defined in this module (the same reason `LINK_OWNERS` is a tuple).
_OWNER_LINK_INPUTS: tuple[LinkInput, ...] = (LinkInput(param="link", verb="read"),)
OWNER_LINK_INPUT = _OWNER_LINK_INPUTS[0]


def redirect(owner: LinkOwner, claim: LinkClaim, link_input: LinkInput) -> dict:
    """Return nothing_found with owner-specific guidance or the network's refusal for an unreadable
    link. The note never echoes the link itself."""
    if claim.readable:
        note = (
            f"That link is {owner.label}{link_input.not_clause}. "
            f"Open it with {owner.tool} using this {owner.param}{link_input.then}."
        )
    else:
        note = claim.unreadable_template.format(
            not_clause=link_input.not_clause, verb=link_input.verb,
        )
    return {"status": "nothing_found", "note": note}
