"""Keto v26.2.0 mirrors allowed in HTTP status. Require agreement between status and body
because disagreement cannot establish authority. Empty relations deny access while topology
validation determines whether the scope exists.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import aiohttp

from nora.domain.managed import (
    CheckResult,
    Outcome,
    Verdict,
    allowed,
    check_denied,
    check_unavailable,
    complete,
    denied,
    keto_namespace,
    unavailable,
)
from nora.domain.management import Scope
from nora.infra.ory.http import HttpResult, HttpStatus, request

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

    def query_params(self) -> dict[str, str]:
        params = {
            "namespace": self.namespace,
            "object": self.object,
            "relation": self.relation,
        }
        if self.subject_set is not None:
            params["subject_set.namespace"] = self.subject_set[0]
            params["subject_set.object"] = self.subject_set[1]
            if self.subject_set_relation:
                params["subject_set.relation"] = self.subject_set_relation
        else:
            params["subject_id"] = self.subject_id or ""
        return params


def _parse_tuple_row(row: Any, *, allow_userset: bool) -> RelationTuple | None:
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
        if not allow_userset:
            if sub_rel not in (None, ""):
                # A userset `subject_set` is a shape `AuthorityBackend` cannot
                # represent — dropping it reads foreign authority as own.
                return None
            sub_rel_str = ""
        elif sub_rel is None:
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

    async def check(
        self, *, scope: Scope, relation: str, person_id: str
    ) -> CheckResult:
        """`GET /relation-tuples/check` — the mirror, not `/check/openapi`
        (which answers 200 either way and cannot be trusted for a verdict)."""
        result = await request(
            self.session,
            "GET",
            f"{self.read_url}/relation-tuples/check",
            params={
                "namespace": keto_namespace(scope.kind),
                "object": scope.id,
                "relation": relation,
                "subject_id": person_id,
            },
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 403: HttpStatus.DENIED},
        )
        if result.status is HttpStatus.OK:
            if (
                isinstance(result.body, dict)
                and result.body.get("allowed") is True
            ):
                return CheckResult(Verdict.ALLOWED)
            # status/body disagreement: a 200 that does not affirm allow is
            # not a denial — the answer is untrustworthy.
            return check_unavailable("status-body-disagree")
        if result.status is HttpStatus.DENIED:
            if (
                isinstance(result.body, dict)
                and result.body.get("allowed") is False
            ):
                return check_denied()
            return check_unavailable("status-body-disagree")
        return check_unavailable(result.detail)

    async def put_tuple(self, tuple_: RelationTuple) -> Outcome:
        """`PUT /admin/relation-tuples` — 201 on create. Keto accepts the
        same tuple twice and stores both, so idempotence is the service's
        job: verify with `tuples_on` before/after, don't replay blindly."""
        result = await request(
            self.session,
            "PUT",
            f"{self.write_url}/admin/relation-tuples",
            json_body=tuple_.write_body(),
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={201: HttpStatus.OK},
        )
        if result.status is HttpStatus.OK:
            return complete()
        if result.detail == "status:400":
            # Keto answered the request was malformed — an authoritative
            # refusal of THIS write, not a service failure.
            return denied("malformed-tuple")
        return unavailable(result.detail)

    async def drop_tuple(self, tuple_: RelationTuple) -> Outcome:
        """`DELETE /admin/relation-tuples` — 204 whether the tuple existed
        or not (absent is indistinguishable from deleted at this endpoint;
        `tuples_on` is the read-back that proves absence)."""
        result = await request(
            self.session,
            "DELETE",
            f"{self.write_url}/admin/relation-tuples",
            params=tuple_.query_params(),
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={204: HttpStatus.OK},
        )
        if result.status is HttpStatus.OK:
            return complete()
        return unavailable(result.detail)

    def _tuple_row(
        self, row: Any, *, namespace: str, object_id: str
    ) -> RelationTuple | None:
        """Strict shape+identity validation — an unplaceable row fails closed."""
        parsed = _parse_tuple_row(row, allow_userset=False)
        if parsed is None or parsed.namespace != namespace or parsed.object != object_id:
            return None
        return parsed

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

    async def all_tuples(self) -> CheckResult | frozenset[RelationTuple]:
        """Read every tuple across all namespaces, following all pages fail-closed."""
        out: set[RelationTuple] = set()
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(_ALL_TUPLES_MAX_PAGES):
            params: dict[str, str] = {"page_size": _ALL_TUPLES_PAGE_SIZE}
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
                parsed = _parse_tuple_row(row, allow_userset=True)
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

    async def tuples_on(
        self, *, namespace: str, object_id: str
    ) -> CheckResult | frozenset[RelationTuple]:
        """Follow all pages before verifying a mutation because the first page can omit
        conflicting tuples.
        """
        out: set[RelationTuple] = set()
        page_token: str | None = None
        for _ in range(64):  # a page cap that bounds a looping server
            params: dict[str, Any] = {"namespace": namespace, "object": object_id}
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
                parsed = self._tuple_row(row, namespace=namespace, object_id=object_id)
                if parsed is None:
                    return check_unavailable("malformed-row")
                out.add(parsed)
            next_token = body.get("next_page_token")
            if next_token in (None, ""):
                return frozenset(out)
            if not isinstance(next_token, str):
                return check_unavailable("malformed-body")
            page_token = next_token
        return check_unavailable("pagination-exceeded")

    async def namespaces(self) -> HttpResult:
        """`GET /namespaces` — what the service actually loaded."""
        return await request(
            self.session,
            "GET",
            f"{self.read_url}/namespaces",
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK},
        )
