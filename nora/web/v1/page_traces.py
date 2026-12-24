"""Whose requests are drawn together as one page visit: those of a browser session this process has
seen signed in, sent by the portal's own pages. The trace they share is Nora's choice. The page
only says which of its requests belong together, by the W3C `traceparent` it sends."""

from __future__ import annotations

import hmac
import re
import secrets
from collections import OrderedDict

from aiohttp import web
from opentelemetry.context import Context
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, set_span_in_context

from .body import CALLER_KEY, COOKIE_AUTH_KEY, proves_same_origin

#: Version 0, recorded. Any other form is no visit.
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-01")
#: How many sessions are kept in mind; the one unused for longest goes first.
_SESSIONS = 1024


class PageTraces:
    """Gives a page's requests the trace they share. Its id is a keyed hash of the session and of
    the id the page sent, so nobody can name a trace, find another person's or join one of Nora's.
    The key is this process's own: after a restart a session's first request is on its own."""

    def __init__(self, *, portal_origin: str, session_cookie: str) -> None:
        self._portal_origin, self._cookie = portal_origin, session_cookie
        self._key = secrets.token_bytes(32)
        self._signed_in: OrderedDict[bytes, None] = OrderedDict()

    def trace_for(self, request: web.Request) -> Context | None:
        """The trace and the parent span this request goes under, or None for a trace of its own."""
        cookie = request.cookies.get(self._cookie)
        sent = request.headers.getall("traceparent", [])
        if not cookie or len(sent) != 1 or "Authorization" in request.headers:
            return None
        told = _TRACEPARENT.fullmatch(sent[0])
        if told is None or not proves_same_origin(request, self._portal_origin):
            return None
        if self._hash(cookie) not in self._signed_in:
            return None
        parent = SpanContext(
            trace_id=int.from_bytes(self._hash(cookie, told[1])[:16]), span_id=int(told[2], 16),
            is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED))
        return set_span_in_context(NonRecordingSpan(parent), Context()) if parent.is_valid else None

    def answered(self, request: web.Request, status: int) -> None:
        """Keep in mind whether the session of an answered request is signed in."""
        cookie = request.cookies.get(self._cookie)
        if not cookie:
            return
        session = self._hash(cookie)
        if CALLER_KEY in request and request.get(COOKIE_AUTH_KEY):
            self._signed_in[session] = None
            self._signed_in.move_to_end(session)
            if len(self._signed_in) > _SESSIONS:
                self._signed_in.popitem(last=False)
        elif status == 401:
            self._signed_in.pop(session, None)

    def _hash(self, cookie: str, named: str = "") -> bytes:
        # The page's id has one length and comes first, so no two pairs give the same text.
        return hmac.digest(self._key, f"{named}|{cookie}".encode("utf-8", "replace"), "sha256")
