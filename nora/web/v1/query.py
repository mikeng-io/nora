"""Query-string and paging parsing for the v1 door; None means refuse the request."""

from __future__ import annotations

from typing import Any

from aiohttp import web
from pydantic import BaseModel, ValidationError

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    InvalidCursorError,
    decode_cursor,
)


def _parse_limit_str(raw: str, maximum: int) -> int | None:
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > 4:
        return None
    if len(raw) > 1 and raw[0] == "0":
        return None
    value = int(raw)
    return value if 1 <= value <= maximum else None


def parse_limit_json(raw: Any, maximum: int = MAX_PAGE_LIMIT) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if 1 <= raw <= maximum else None


def parse_query_params(
    request: web.Request,
    *,
    query_type: type[BaseModel] | None,
    paged: bool,
    max_limit: int = MAX_PAGE_LIMIT,
) -> tuple[Any, str | None, int | None] | None:
    """Parse typed query params and paging controls; return None on any malformed or extra key."""
    if len(request.query) != len(set(request.query)):
        return None
    raw = dict(request.query)
    cursor: str | None = None
    limit: int | None = None
    if paged:
        raw_limit = raw.pop("limit", None)
        if raw_limit is None:
            limit = DEFAULT_PAGE_LIMIT
        else:
            limit = _parse_limit_str(raw_limit, max_limit)
            if limit is None:
                return None
        raw_cursor = raw.pop("cursor", None)
        if raw_cursor is not None:
            try:
                decode_cursor(raw_cursor)
            except InvalidCursorError:
                return None
            cursor = raw_cursor
    if query_type is not None:
        if set(raw) - set(query_type.model_fields):
            return None
        try:
            params: Any = query_type.model_validate(raw)
        except ValidationError:
            return None
        return params, cursor, limit
    if raw:
        return None
    return None, cursor, limit
