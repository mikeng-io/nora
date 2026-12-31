"""What every sign-in of a client asks of Nora's issuer: where it is, a registration of its own and
the end of that registration."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .transport import exchange, validated_origin

RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
ISSUER_METADATA_PATH = "/.well-known/oauth-authorization-server"
#: The scope by which a client renews its own token.
RENEWAL_SCOPE = "offline_access"


def origin_of(server: str) -> str | None:
    """`scheme://host` of a server's address, or None where it names more or less than a server."""
    found = validated_origin(server)
    return None if found is None else f"{found[0]}://{found[1]}"


def is_web_address(url: str) -> bool:
    """Whether `url` is an address of the web at all."""
    return url.startswith(("http://", "https://"))


def discover(
    origin: str, needed: Sequence[str], timeout: float,
    may_be_asked: Callable[[str], bool] = is_web_address,
) -> tuple[dict[str, Any] | None, str]:
    """The metadata of the issuer this Nora names, with her own name as `resource`, or why there is
    none. Each says who it is, has the `needed` endpoints, and is only where `may_be_asked`."""
    reply = exchange("GET", origin + RESOURCE_METADATA_PATH, timeout_seconds=timeout)
    if reply.status != 200 or not isinstance(reply.body, dict):
        return None, reply.why or f"resource metadata answered HTTP {reply.status}"
    resource, servers = reply.body.get("resource"), reply.body.get("authorization_servers")
    if resource not in (origin, origin + "/") or not isinstance(servers, list):
        return None, "resource metadata does not name this server"
    issuer = servers[0] if servers and isinstance(servers[0], str) else ""
    if origin_of(issuer) is None or not may_be_asked(issuer):
        return None, "resource metadata names no usable issuer"
    reply = exchange("GET", issuer.rstrip("/") + ISSUER_METADATA_PATH, timeout_seconds=timeout)
    meta = reply.body
    if reply.status != 200 or not isinstance(meta, dict) or meta.get("issuer") != issuer:
        return None, reply.why or "issuer metadata does not name the issuer"
    for key in needed:
        if not isinstance(meta.get(key), str) or not may_be_asked(meta[key]):
            return None, f"issuer offers no {key.replace('_', ' ')}"
    return {**meta, "resource": resource}, ""


def register(
    meta: dict[str, Any], client: dict[str, Any], timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    """Register a public client for this Nora: what is kept of the registration, or why not."""
    reply = exchange("POST", meta["registration_endpoint"], timeout_seconds=timeout, json_body={
        "token_endpoint_auth_method": "none", "audience": [meta["resource"]], **client})
    said = reply.body
    if reply.status != 201 or not isinstance(said, dict) or not said.get("client_id"):
        return None, reply.why or str(reply.status)
    return {"resource": meta["resource"], "token_endpoint": meta["token_endpoint"],
            "client_id": said["client_id"],
            "registration_client_uri": said.get("registration_client_uri"),
            "registration_access_token": said.get("registration_access_token")}, ""


def unregister(record: dict[str, Any], timeout: float) -> int | None:
    """Remove a kept registration, which ends its tokens; the issuer's status, or None without."""
    uri, token = record.get("registration_client_uri"), record.get("registration_access_token")
    if not isinstance(uri, str) or not isinstance(token, str):
        return None
    return exchange("DELETE", uri, token=token, timeout_seconds=timeout).status
