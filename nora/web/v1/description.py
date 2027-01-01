"""What the contract document says of the whole door: who is let in and how, where it is served,
and what each contract holds (docs/design/api/contracts.md)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nora.domain.api import SERVICE_CREDENTIAL_PREFIX, CallerKind, ContractName

#: The scheme of the browser's session, the one way in of a step that needs it.
SESSION_SCHEME = "session"
SIGN_IN_TAG = "sign-in"
_DOOR_TAG = "door"

#: Relative, so it is the origin that served the document, on every installation.
SERVERS = [{"url": "/", "description": "The origin this document was read from."}]

CONTRACT_DESCRIPTIONS: Mapping[ContractName, str] = {
    ContractName.GRAPH: "What Nora holds, read only.",
    ContractName.INTAKE: "What happened, for Nora to take in.",
    ContractName.PRESENCE:
        "Where people are and have been, and what they are doing online.",
    ContractName.FILES: "Documents, their revisions, exports and media.",
    ContractName.MANAGEMENT:
        "Identities, accounts, sessions, rooms, resources and access statements.",
    ContractName.SYSTEM: "A process's health, tools and skills; its queues, reload and pause.",
    ContractName.PLATFORM: "Sends, reactions, reads and custody on one platform account.",
    ContractName.SOURCES:
        "Reading outside on Nora's behalf, and the social writes that go out the same way.",
    ContractName.VOICE:
        "A voice connection, what it plays and what it reports; the player on it; a venue session.",
    ContractName.MUSIC:
        "The music a group plays: its list, the songs it has played, finding one and its sound.",
    ContractName.COMPUTER: "The computer's commands, files and browser.",
}
_OTHER_TAGS = {
    SIGN_IN_TAG: "The steps by which somebody signs in, or proves again who they are.",
    _DOOR_TAG: "What belongs to no contract: this document, and word of what changed.",
}


@dataclass(frozen=True)
class WayIn:
    """One way a door learns who is calling: its name, whom it proves and its OpenAPI scheme."""

    name: str
    caller: CallerKind
    scheme: Mapping[str, Any]


def ways_in(session_cookie: str | None) -> tuple[WayIn, ...]:
    """How callers prove who they are: people on the door that takes `session_cookie`, else the
    operator and Nora's services on the private one."""
    if session_cookie is None:
        return (
            WayIn("operator", CallerKind.OPERATOR, {
                "type": "http", "scheme": "bearer",
                "description": "The operator's credential, at the host."}),
            WayIn("service", CallerKind.SERVICE, {
                "type": "http", "scheme": "bearer",
                "description": "The credential of one registered service, which begins with "
                f"`{SERVICE_CREDENTIAL_PREFIX}`. It reaches only the contracts, "
                "collections and kinds that service is registered for; any other is not found."}),
        )
    return (
        WayIn(SESSION_SCHEME, CallerKind.PERSON, {
            "type": "apiKey", "in": "cookie", "name": session_cookie,
            "description": "The browser's session, which a sign-in step sets. A change sent with "
            "it must come from the portal's own origin."}),
        WayIn("client_sign_in", CallerKind.PERSON, {
            "type": "http", "scheme": "bearer",
            "description": "The access token of a client sign-in that a person approved, where "
            "this Nora has an issuer. Where the approval names operation kinds, it may submit only "
            "those. The token of a session is taken here too. A request with both this and the "
            "cookie is refused."}),
    )


#: What the document of an MCP client says of the whole door.
ABOUT_OUTSIDE = (
    "What an MCP client may read of Nora for the person who allowed it, and the changes its grant "
    "names. What is answered leaves Nora, so it is less than that person sees themselves.")


def way_in_outside() -> tuple[WayIn, ...]:
    """How an MCP client proves whom it acts for: by the token of its grant alone."""
    return (WayIn("client_sign_in", CallerKind.MCP, {
        "type": "http", "scheme": "bearer",
        "description": "The access token of the grant a person gave this client."}),)


def _about(ways: Sequence[WayIn]) -> str:
    """Who this door is for, for whoever reads the document without its schemes."""
    if any(way.name == SESSION_SCHEME for way in ways):
        return ("How people read Nora and tell her something. A browser calls it with the session "
                "cookie, any other client with a bearer token, and never with both. What is "
                "answered is what the person signed in may see.")
    return ("What one process of Nora's serves on her own network, to the operator and each "
            "registered service, by a bearer credential of its own.")


def _security(ways: Sequence[WayIn]) -> list[dict[str, list[str]]]:
    return [{way.name: []} for way in ways]


def describe_door(
    document: dict[str, Any], ways: Sequence[WayIn], about: str | None = None,
) -> dict[str, Any]:
    """`document` with its servers, ways in, tags and what it is `about`. An operation whose callers
    have fewer ways in than the door says so; every one must already have a `summary`."""
    used: set[str] = set()
    for path, methods in document["paths"].items():
        for method, operation in methods.items():
            if not operation.get("summary"):
                raise ValueError(f"{method} {path} does not say what it does")
            tag = operation.get("x-nora-contract") or (
                SIGN_IN_TAG if operation.get("x-nora-kind") == "sign_in_step" else _DOOR_TAG)
            operation["tags"] = [tag]
            used.add(tag)
            own = [way for way in ways if way.caller in operation.get("x-nora-callers", ())]
            if own and len(own) < len(ways):
                operation["security"] = _security(own)
    described = {**{c.value: said for c, said in CONTRACT_DESCRIPTIONS.items()}, **_OTHER_TAGS}
    return {
        **document,
        "info": {**document["info"], "description": about or _about(ways)},
        "servers": SERVERS,
        "security": _security(ways),
        "tags": [{"name": name, "description": said}
                 for name, said in described.items() if name in used],
        "components": {**document["components"],
                       "securitySchemes": {way.name: dict(way.scheme) for way in ways}},
    }
