"""The words the commands share: what can be chosen, and how an address of the web app is read."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

PLATFORMS = ("discord", "telegram", "whatsapp", "signal", "instagram")
CAPABILITIES = ("rustfs", "voice", "presence", "analytics", "embedder", "face-recogniser",
                "firecrawl")
PORTAL = "portal"
#: Those whose bridge asks Nora for a token that somebody gave her in the web app.
CONNECTS = ("discord", "telegram")
DEFAULT_ORIGIN = "http://localhost:3401"
DEFAULT_REGISTRY = "ghcr.io/mikeng-io/nora-"
HEALTH_PORT, PORTAL_PORT = 9100, 3401

_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_REGISTRY = re.compile(r"[a-z0-9][a-z0-9.:/_-]*")
_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)*")


class HostError(Exception):
    """What stops a command, in words for whoever typed it. They hold no secret."""


def chosen(text: str, among: tuple[str, ...], what: str) -> tuple[str, ...]:
    """The names in a list by commas, each once and in the order of `among`."""
    named = {word.strip().lower() for word in text.split(",") if word.strip()} - {"none"}
    if unknown := sorted(named - set(among)):
        raise HostError(f"no such {what}: {', '.join(unknown)}. There are {', '.join(among)}.")
    return tuple(name for name in among if name in named)


def checked_tag(tag: str) -> str:
    if not _TAG.fullmatch(tag):
        raise HostError(f"{tag!r} is no release: write one such as v8.0.119, or latest")
    return tag


def checked_registry(prefix: str) -> str:
    if not _REGISTRY.fullmatch(prefix):
        raise HostError(f"{prefix!r} is not the beginning of an image's name")
    return prefix


@dataclass(frozen=True)
class Origin:
    """Where people open the web app. A passkey belongs to it, so it is chosen for good."""

    scheme: str
    host: str
    port: int | None

    @classmethod
    def parse(cls, text: str) -> Origin:
        """Refuses an address at which no browser makes a passkey."""
        try:
            found = urlsplit(text.strip())
            host, port = (found.hostname or "").lower(), found.port
        except ValueError:
            raise HostError(f"{text!r} is not an address") from None
        if (found.scheme not in ("http", "https") or not _HOST.fullmatch(host)
                or "@" in found.netloc or found.path not in ("", "/")
                or found.query or found.fragment):
            raise HostError(f"{text!r} is not an address such as https://nora.example")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise HostError("a passkey belongs to a name and not to a number: write "
                            "http://localhost:3401, or https:// and a name")
        if found.scheme == "http" and host != "localhost":
            raise HostError("no browser makes a passkey there: it takes https://, or "
                            "http://localhost for this computer alone")
        return cls(found.scheme, host, None if port == cls._usual(found.scheme) else port)

    @staticmethod
    def _usual(scheme: str) -> int:
        return 443 if scheme == "https" else 80

    @property
    def text(self) -> str:
        return f"{self.scheme}://{self.host}" + (f":{self.port}" if self.port else "")

    @property
    def published_port(self) -> int:
        """The port here that answers for it: its own on this computer, else the tunnel's end."""
        return (self.port or 80) if self.scheme == "http" else PORTAL_PORT

    @property
    def plain(self) -> bool:
        """Whether compose.yaml says it right by the host's name alone."""
        return self.text == f"https://{self.host}"
