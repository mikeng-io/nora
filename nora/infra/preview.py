"""Fetch Signal previews on the sender's network. Validate each destination because outsiders
control links and redirects. Return None on failure so the message can go without a card.
"""

from __future__ import annotations

import asyncio
import base64
import html
import ipaddress
import logging
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import aiohttp

from nora.domain.ports import LinkPreview
from nora.domain.stream_read import read_limited
from nora.infra.public_http import PublicTCPConnector, is_public_address

log = logging.getLogger("nora.preview")

__all__ = ["OpenGraphPreviewSource"]

# Bound publisher-controlled fields because they persist in audit records beyond the client
# display.
MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 400

# How much of the document to read. `<head>` is at the top by construction, so
# this is generous rather than tight; the point is that it is FINITE.
DEFAULT_MAX_BYTES = 262_144

# An image big enough to look right in a card and small enough that base64ing
# it into a JSON-RPC body is not a problem. Signal re-encodes it anyway.
DEFAULT_IMAGE_MAX_BYTES = 262_144

# Two hops covers a link that redirects once to the real page. A third
# is a chain, and a chain is not something a preview should be chasing on the
# reply path.
MAX_REDIRECTS = 2

_HTML_TYPES = ("text/html", "application/xhtml+xml")


class _OpenGraph(HTMLParser):
    """Parse head metadata as HTML because regex can mistake comments or scripts for real tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title: str = ""
        self._in_title = False
        self._done = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        if tag == "title":
            self._in_title = True
            return
        if tag != "meta":
            return
        values = {k.lower(): (v or "") for k, v in attrs}
        # Accept both property and name because ordinary pages often expose only standard
        # description metadata.
        key = (values.get("property") or values.get("name") or "").strip().lower()
        content = values.get("content", "").strip()
        if key and content and key not in self.meta:
            self.meta[key] = content

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "head":
            self._done = True

    def handle_data(self, data: str) -> None:
        if self._done or not self._in_title:
            return
        # Clamped while accumulating, not only at the end: `_clean` would trim
        # a 4 MB title down to 200 characters perfectly well, having first held
        # all 4 MB in memory on the reply path.
        if len(self.title) < MAX_TITLE_CHARS * 2:
            self.title += data


def _clean(value: str, limit: int) -> str:
    """One meta value as it may appear in a card: unescaped, unwrapped, clamped."""
    text = html.unescape(value).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:limit].strip()


def card_from_html(url: str, body: str, *, image_src_out: list[str]) -> LinkPreview | None:
    """Extract a usable card from supplied markup independently of network access. None means
    the page lacks usable metadata.
    """
    parser = _OpenGraph()
    parser.feed(body)
    meta = parser.meta
    title = _clean(
        meta.get("og:title") or meta.get("twitter:title") or parser.title,
        MAX_TITLE_CHARS,
    )
    if not title:
        # `--preview-title` is mandatory (signal-cli(1)). A card with no title
        # is not a degraded card, it is an invalid one — so a page that offers
        # nothing usable yields no preview rather than a blank chip in the group.
        log.info("no usable preview title for %s", url)
        return None
    src = meta.get("og:image") or ""
    if src:
        image_src_out.append(src)
    return LinkPreview(
        url=url,
        title=title,
        description=_clean(
            meta.get("og:description") or meta.get("twitter:description")
            or meta.get("description") or "",
            MAX_DESCRIPTION_CHARS,
        ),
    )


def next_hop(status: int, location: str | None, current: str) -> str | None:
    """Resolve relative redirect targets before validation because each hop needs its own
    destination check.
    """
    if status not in (301, 302, 303, 307, 308) or not location:
        return None
    return urljoin(current, location)


async def _is_global_host(host: str, port: int) -> bool:
    """Require all addresses to be public because the connector can choose any answer."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=1,     # SOCK_STREAM; one entry per address, not three
        )
    except OSError as exc:
        log.info("preview host %r does not resolve (%s)", host, type(exc).__name__)
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        try:
            address = ipaddress.ip_address(str(sockaddr[0]))
        except ValueError:
            return False
        if not is_public_address(str(address)):
            log.warning("refusing a preview fetch: %r resolves to %s", host, address)
            return False
    return True


class OpenGraphPreviewSource:
    """Share the preview source across concurrent turns because it holds no per-turn state."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 3.0,
        max_bytes: int = DEFAULT_MAX_BYTES,
        fetch_image: bool = True,
        image_max_bytes: int = DEFAULT_IMAGE_MAX_BYTES,
    ) -> None:
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        #: The WHOLE-card budget, enforced in `fetch` — see the note there
        #: for why the session timeout alone is not that bound.
        self._total_seconds = timeout_seconds
        self._max_bytes = max_bytes
        self._fetch_image = fetch_image
        self._image_max_bytes = image_max_bytes

    async def preview_for(self, *, url: str) -> LinkPreview | None:
        """Preserve the authored URL because Signal displays previews only for links present in
        the message. Return None on failure.
        """
        try:
            # Share one deadline across redirects and image reads because per-request timeouts
            # multiply reply latency.
            async with asyncio.timeout(self._total_seconds):
                return await self._build(url)
        except asyncio.CancelledError:
            raise                          # shutdown is not a preview failure
        except (TimeoutError, aiohttp.ClientError) as exc:
            log.info("preview unavailable for %s (%s)", url, type(exc).__name__)
            return None
        except Exception:
            log.exception("preview failed for %s", url)
            return None

    async def _build(self, url: str) -> LinkPreview | None:
        async with aiohttp.ClientSession(
            timeout=self._timeout, connector=PublicTCPConnector(),
        ) as session:
            fetched = await self._get(session, url, html_only=True)
            if fetched is None:
                return None
            final_url, body = fetched
            image_src: list[str] = []
            card = card_from_html(url, body, image_src_out=image_src)
            if card is None:
                return None
            image = await self._image(
                session, image_src[0] if image_src else None, base=final_url,
            )
        return LinkPreview(
            url=card.url, title=card.title, description=card.description,
            image_data_uri=image,
        )

    async def _image(
        self, session: aiohttp.ClientSession, src: str | None, *, base: str,
    ) -> str | None:
        """Use an inline data URI because signal-cli has no shared filesystem with Nora."""
        if not self._fetch_image or not src:
            return None
        absolute = urljoin(base, html.unescape(src.strip()))
        fetched = await self._get_bytes(session, absolute)
        if fetched is None:
            return None
        content_type, data = fetched
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{content_type};base64,{encoded}"

    async def _get(
        self, session: aiohttp.ClientSession, url: str, *, html_only: bool,
    ) -> tuple[str, str] | None:
        """Fetch `url` as text, following at most `MAX_REDIRECTS` validated hops."""
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not await _safe(current):
                return None
            async with session.get(
                current, allow_redirects=False, headers=_HEADERS,
            ) as response:
                hop = next_hop(response.status, response.headers.get("Location"), current)
                if hop is not None:
                    # Recheck each redirect before connecting because automatic following
                    # validates only the first destination.
                    current = hop
                    continue
                if response.status in (301, 302, 303, 307, 308):
                    return None          # a redirect with no Location goes nowhere
                if response.status != 200:
                    log.info("preview fetch got HTTP %s for %s", response.status, current)
                    return None
                content_type = (response.headers.get("Content-Type") or "").lower()
                if html_only and not any(t in content_type for t in _HTML_TYPES):
                    log.info("preview target is not html (%s)", content_type or "unset")
                    return None
                raw = await response.content.read(self._max_bytes)
            # Replace undecodable bytes because missing charset metadata should degrade the
            # title without breaking the reply.
            return current, raw.decode("utf-8", errors="replace")
        log.info("preview redirect chain too long for %s", url)
        return None

    async def _get_bytes(
        self, session: aiohttp.ClientSession, url: str,
    ) -> tuple[str, bytes] | None:
        if not await _safe(url):
            return None
        async with session.get(url, allow_redirects=False, headers=_HEADERS) as response:
            if response.status != 200:
                return None
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip()
            if not content_type.lower().startswith("image/"):
                return None
            data = await _read_limited(response.content, self._image_max_bytes)
        if len(data) > self._image_max_bytes:
            log.info("preview image over %d bytes, dropping it", self._image_max_bytes)
            return None
        if not data:
            # Reject empty bytes before encoding because a header-only data URI is truthy but
            # signal-cli rejects it and fails the entire send.
            log.info("preview image body was empty, dropping it")
            return None
        return content_type, data


async def _read_limited(stream: aiohttp.StreamReader, limit: int) -> bytes:
    """Read to EOF or overflow because a short packet need not end the response."""
    return await read_limited(stream, limit)


# Anonymous requests; no caller credentials are forwarded.
_HEADERS = {
    "User-Agent": "nora-link-preview/1.0",
    "Accept": "text/html,application/xhtml+xml",
}


async def _safe(url: str) -> bool:
    """Scheme + destination check for ONE hop. See the module docstring."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        log.warning("refusing a preview fetch with scheme %r", parts.scheme)
        return False
    host = parts.hostname
    if not host:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return await _is_global_host(host, port)
