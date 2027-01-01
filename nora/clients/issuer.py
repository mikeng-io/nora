"""What every sign-in of a client asks of Nora's issuer: where it is, a registration of its own and
the end of that registration."""

from __future__ import annotations

import ipaddress
import urllib.parse
from collections.abc import Callable, Sequence
from typing import Any

from .transport import exchange, is_this_device, may_be_called, validated_origin

RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
ISSUER_METADATA_PATH = "/.well-known/oauth-authorization-server"
#: The scope by which a client renews its own token.
RENEWAL_SCOPE = "offline_access"


def origin_of(server: str) -> str | None:
    """`scheme://host` of a server's address, or None where it names more or less than a server."""
    found = validated_origin(server)
    return None if found is None else f"{found[0]}://{found[1]}"


def may_be_asked(origin: str) -> Callable[[str], bool]:
    """Whether an address `origin` names is over TLS, and on this device only if `origin` is too."""
    # So no server elsewhere leads a login to what runs here.
    def may(url: str) -> bool:
        if any(char.isspace() or not char.isprintable() for char in url) or "#" in url:
            return False
        if not url.isascii():  # a letter that is looked up as another one
            return False
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return False
        return may_be_called(f"{parts.scheme}://{parts.netloc}") and (
            is_this_device(origin) or not _leads_here(parts.netloc))

    return may


def _leads_here(netloc: str) -> bool:
    """Whether a host is this device in any way of writing it, or cannot be told from one."""
    host = (urllib.parse.urlsplit(f"//{netloc}").hostname or "").rstrip(".")
    if "%" in netloc or not host or host == "localhost" or host.endswith(".localhost"):
        return True  # an escape is undone before the host is called
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        last = host.rsplit(".", 1)[-1]  # a number, as in `127.1`, is read in more than one way
        return last.isdigit() or last.startswith("0x")
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def discover(
    origin: str, needed: Sequence[str], timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    """The metadata of the issuer this Nora names, with her own name as `resource`, or why there is
    none. Each says who it is, has the `needed` endpoints, and is where `may_be_asked` allows."""
    reply = exchange("GET", origin + RESOURCE_METADATA_PATH, timeout_seconds=timeout)
    if reply.status != 200 or not isinstance(reply.body, dict):
        return None, reply.why or f"resource metadata answered HTTP {reply.status}"
    may = may_be_asked(origin)
    resource, servers = reply.body.get("resource"), reply.body.get("authorization_servers")
    if resource not in (origin, origin + "/") or not isinstance(servers, list):
        return None, "resource metadata does not name this server"
    issuer = servers[0] if servers and isinstance(servers[0], str) else ""
    if origin_of(issuer) is None or not may(issuer):
        return None, "resource metadata names no usable issuer"
    reply = exchange("GET", issuer.rstrip("/") + ISSUER_METADATA_PATH, timeout_seconds=timeout)
    meta = reply.body
    if reply.status != 200 or not isinstance(meta, dict) or meta.get("issuer") != issuer:
        return None, reply.why or "issuer metadata does not name the issuer"
    for key in needed:
        if not isinstance(meta.get(key), str) or not may(meta[key]):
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


def is_removable(origin: str, record: dict[str, Any]) -> bool:
    """Whether a registration made at `origin` names a way to remove it that may be asked."""
    uri, token = record.get("registration_client_uri"), record.get("registration_access_token")
    return (isinstance(uri, str) and isinstance(token, str) and bool(token)
            and may_be_asked(origin)(uri))


def unregister(record: dict[str, Any], timeout: float) -> int | None:
    """Remove a kept registration, which ends its tokens; the issuer's status, or None without."""
    uri, token = record.get("registration_client_uri"), record.get("registration_access_token")
    if not isinstance(uri, str) or not isinstance(token, str):
        return None
    return exchange("DELETE", uri, token=token, timeout_seconds=timeout).status
