"""Keto v26.2.0 client over `POST /relation-tuples/batch/check`, `PATCH /admin/relation-tuples`
and paginated `GET /relation-tuples`. Transport errors and malformed answers stay unavailable.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import aiohttp

from nora.domain.managed import (
    CheckResult,
    Outcome,
    allowed,
    check_denied,
    check_unavailable,
    complete,
    unavailable,
)
from nora.infra.ory.http import HttpStatus, request

#: Matches `limit.max_batch_check_size` in dev and release Keto configs (v26.2.0 default is 10).
DEFAULT_MAX_BATCH_CHECK_SIZE = 256
_ALL_TUPLES_PAGE_SIZE = "500"
# ponytail: 1024 pages x 500 = 512k tuples; raise or stream if a store ever grows past that.
_ALL_TUPLES_MAX_PAGES = 1024


@dataclass(frozen=True)
class RelationTuple:
    """Preserve typed relationship subjects. An empty relation on a subject set denotes the
    entire parent object.
    """

    namespace: str
    object: str
    relation: str
    subject_id: str | None = None
    subject_set: tuple[str, str] | None = None  # (namespace, object)
    subject_set_relation: str = ""

    def write_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "namespace": self.namespace,
            "object": self.object,
            "relation": self.relation,
        }
        if self.subject_set is not None:
            body["subject_set"] = {
                "namespace": self.subject_set[0],
                "object": self.subject_set[1],
                "relation": self.subject_set_relation,
            }
        else:
            body["subject_id"] = self.subject_id
        return body


def _parse_tuple_row(row: Any) -> RelationTuple | None:
    """Strict shape validation for one Keto relation-tuple row; malformed rows fail closed."""
    if not isinstance(row, dict):
        return None
    namespace = row.get("namespace")
    object_id = row.get("object")
    relation = row.get("relation")
    if (
        not isinstance(namespace, str)
        or not namespace
        or not isinstance(object_id, str)
        or not object_id
        or not isinstance(relation, str)
        or not relation
    ):
        return None
    subject_set = row.get("subject_set")
    subject_id = row.get("subject_id")
    if subject_set is not None and subject_id is not None:
        return None
    if subject_set is not None:
        if (
            not isinstance(subject_set, dict)
            or not isinstance(subject_set.get("namespace"), str)
            or not subject_set["namespace"]
            or not isinstance(subject_set.get("object"), str)
            or not subject_set["object"]
        ):
            return None
        sub_rel = subject_set.get("relation")
        if sub_rel is None:
            sub_rel_str = ""
        elif isinstance(sub_rel, str):
            sub_rel_str = sub_rel
        else:
            return None
        return RelationTuple(
            namespace=namespace,
            object=object_id,
            relation=relation,
            subject_set=(subject_set["namespace"], subject_set["object"]),
            subject_set_relation=sub_rel_str,
        )
    if not isinstance(subject_id, str) or not subject_id:
        return None
    return RelationTuple(
        namespace=namespace,
        object=object_id,
        relation=relation,
        subject_id=subject_id,
    )


def _batch_check_item(item: Any) -> CheckResult:
    if not isinstance(item, dict):
        return check_unavailable("malformed-item")
    error = item.get("error")
    if error not in (None, ""):
        return check_unavailable("batch-item-error")
    permitted = item.get("allowed")
    if type(permitted) is not bool:
        return check_unavailable("malformed-item")
    return allowed() if permitted else check_denied()


@dataclass(frozen=True)
class KetoClient:
    """Keep listener failures and malformed answers unavailable so an exception cannot
    accidentally confer access.
    """

    session: aiohttp.ClientSession
    read_url: str
    write_url: str
    timeout_seconds: float = 5.0
    api_key: str | None = None
    max_batch_size: int = DEFAULT_MAX_BATCH_CHECK_SIZE

    def __post_init__(self) -> None:
        if self.max_batch_size < 1:
            raise ValueError("max_batch_size must be at least 1")

    async def batch_check(self, tuples: Sequence[RelationTuple]) -> tuple[CheckResult, ...]:
        """`POST /relation-tuples/batch/check` — chunked to `max_batch_size`, preserving order.
        Transport, HTTP, length, body or per-item errors yield `unavailable`, never deny/allow."""
        if not tuples:
            return ()
        out: list[CheckResult] = []
        for start in range(0, len(tuples), self.max_batch_size):
            chunk = tuples[start : start + self.max_batch_size]
            result = await request(
                self.session,
                "POST",
                f"{self.read_url}/relation-tuples/batch/check",
                json_body={"tuples": [row.write_body() for row in chunk]},
                api_key=self.api_key,
                timeout_seconds=self.timeout_seconds,
                expected={200: HttpStatus.OK},
            )
            if result.status is not HttpStatus.OK:
                out.extend(check_unavailable(result.detail) for _ in chunk)
                continue
            if not isinstance(result.body, dict):
                out.extend(check_unavailable("malformed-body") for _ in chunk)
                continue
            items = result.body.get("results")
            if not isinstance(items, list):
                out.extend(check_unavailable("malformed-body") for _ in chunk)
                continue
            if len(items) != len(chunk):
                out.extend(check_unavailable("batch-length-mismatch") for _ in chunk)
                continue
            out.extend(_batch_check_item(item) for item in items)
        return tuple(out)

    async def patch_tuples(
        self,
        *,
        inserts: Sequence[RelationTuple] = (),
        deletes: Sequence[RelationTuple] = (),
    ) -> Outcome:
        """`PATCH /admin/relation-tuples` — applies deletes and inserts in one transaction."""
        if not inserts and not deletes:
            return complete()
        deltas = [
            *({"action": "delete", "relation_tuple": row.write_body()} for row in deletes),
            *({"action": "insert", "relation_tuple": row.write_body()} for row in inserts),
        ]
        result = await request(
            self.session,
            "PATCH",
            f"{self.write_url}/admin/relation-tuples",
            json_body=deltas,
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={204: HttpStatus.OK},
        )
        if result.status is HttpStatus.OK:
            if result.body is not None:
                return unavailable("status-body-disagree")
            return complete()
        return unavailable(result.detail)

    async def all_tuples(self, **match: str) -> CheckResult | frozenset[RelationTuple]:
        """Read every tuple across all namespaces, or those matching Keto's list filters such as
        `namespace`, `object` and `relation`, following all pages fail-closed."""
        out: set[RelationTuple] = set()
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(_ALL_TUPLES_MAX_PAGES):
            params: dict[str, str] = {"page_size": _ALL_TUPLES_PAGE_SIZE, **match}
            if page_token:
                params["page_token"] = page_token
            result = await request(
                self.session,
                "GET",
                f"{self.read_url}/relation-tuples",
                params=params,
                api_key=self.api_key,
                timeout_seconds=self.timeout_seconds,
                expected={200: HttpStatus.OK},
            )
            if result.status is not HttpStatus.OK:
                return check_unavailable(result.detail)
            body = result.body if isinstance(result.body, dict) else {}
            rows = body.get("relation_tuples")
            if not isinstance(rows, list):
                return check_unavailable("malformed-body")
            for row in rows:
                parsed = _parse_tuple_row(row)
                if parsed is None:
                    return check_unavailable("malformed-row")
                out.add(parsed)
            next_token = body.get("next_page_token")
            if next_token in (None, ""):
                return frozenset(out)
            if not isinstance(next_token, str):
                return check_unavailable("malformed-body")
            if next_token in seen_tokens:
                return check_unavailable("pagination-loop")
            seen_tokens.add(next_token)
            page_token = next_token
        return check_unavailable("pagination-exceeded")
