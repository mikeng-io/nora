"""One HTTP exchange with Nora or her issuer: no redirect is followed, no ambient proxy is used,
and a request goes only to the address it was given."""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .. import __version__
from .strict_json import parse_json

DEFAULT_TIMEOUT_SECONDS = 10.0
#: The most of one answer that is read, many times the largest page or contract document.
MAX_ANSWER_BYTES = 16 * 1024 * 1024
_THIS_DEVICE = frozenset({"127.0.0.1", "localhost", "::1"})
#: Failures of making the connection: the request never left, so nothing can have been done.
_NEVER_SENT = (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError)


@dataclass(frozen=True)
class Reply:
    """What came back. `status` is None when no answer arrived, and `sent` is False only when the
    request certainly never left this device."""

    status: int | None
    body: Any = None
    why: str | None = None
    sent: bool = True


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every HTTP redirect so bearer credentials never leave the configured address."""

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str,
    ) -> None:
        return None


def validated_origin(base_url: str) -> tuple[str, str] | None:
    """`(scheme, netloc)` of an http or https address that names a server and nothing else, not
    even who asks, else None."""
    try:
        parsed = urllib.parse.urlsplit(base_url)
        _ = parsed.port  # raises on a port that is no number
    except ValueError:
        return None
    if any(char.isspace() for char in base_url):
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or "@" in parsed.netloc:
        return None
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return None
    return parsed.scheme, parsed.netloc


def is_this_device(url: str) -> bool:
    """Whether the host `url` names is this very device."""
    return urllib.parse.urlsplit(url).hostname in _THIS_DEVICE


def may_be_called(url: str) -> bool:
    """Whether a sign-in may be sent to the server `url`: over TLS, or to this very device."""
    origin = validated_origin(url)
    return origin is not None and (origin[0] == "https" or is_this_device(url))


def same_origin_url(base_url: str, path: str) -> str | None:
    """The address of `path` at `base_url`, or None unless it is a plain path of the v1 API: no
    other host, no query, no dot segment and no character a server may read in two ways."""
    origin = validated_origin(base_url)
    if origin is None or not path.startswith("/v1/"):
        return None
    if any(char in "\\?#" or char.isspace() or not char.isprintable() for char in path):
        return None
    if any(part in {"", ".", ".."} for part in path.split("/")[1:]):
        return None
    scheme, netloc = origin
    candidate = f"{scheme}://{netloc}{path}"
    parsed = urllib.parse.urlsplit(candidate)
    return candidate if (parsed.scheme, parsed.netloc) == origin else None


def exchange(
    method: str, url: str, *, form: dict[str, str] | None = None, json_body: Any = None,
    token: str | None = None, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Reply:
    """Send one request and read its JSON answer; a failure is told in the reply, never raised."""
    if not url.startswith(("http://", "https://")):
        return Reply(None, why="unsupported scheme", sent=False)
    headers = {
        "Accept": "application/json",
        # Named, because Cloudflare refuses urllib's own name with a 403.
        "User-Agent": f"nora/{__version__}",
    }
    data: bytes | None = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    if token is not None:
        if not token.isascii() or not token.isprintable():
            # Refused here, because the library's own error would print the credential.
            return Reply(None, why="the credential holds a character no header can", sent=False)
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        try:
            with opener.open(req, timeout=timeout_seconds) as resp:
                status, raw = resp.status, resp.read(MAX_ANSWER_BYTES + 1)
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read(MAX_ANSWER_BYTES + 1)
    except Exception as exc:  # noqa: BLE001 — a broken answer raises outside OSError too
        reason = getattr(exc, "reason", exc)
        return Reply(None, why=(str(reason) if isinstance(reason, OSError) else "")
                     or type(reason).__name__, sent=not isinstance(reason, _NEVER_SENT))
    if 300 <= status < 400:
        return Reply(status, why="redirect refused")
    if len(raw) > MAX_ANSWER_BYTES:
        return Reply(status, why="an answer too large to read")
    if not raw.strip():
        return Reply(status)
    try:
        return Reply(status, parse_json(raw))
    except ValueError:
        return Reply(status, why="non-JSON response")
