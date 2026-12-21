"""Mount portal routes on Nora's existing health application to avoid opening another port."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from aiohttp import web

from nora.agent.egress import scan_reply
from nora.agent.whereis import Circle, PresenceReader
from nora.doctrine.loader import DoctrineStore
from nora.domain.computer_exports import ComputerExportStore
from nora.domain.documents import DOCUMENT_QUERY_MAX, DocumentStore, RoomKey, is_handle
from nora.domain.ports import BlobStore, RecordStore
from nora.domain.rollup import NoRollupBuildError
from nora.infra.sql.mobility import SqlMobilityStore
from nora.memory import RetrievalUnavailableError
from nora.persons import Persons
from nora.web.artifacts import register_artifact_routes
from nora.web.data_context import data_context as _ctx
from nora.web.doctrine import build_doctrine_payload
from nora.web.document_history import register_document_history_routes
from nora.web.documents import (
    build_document_media,
    build_document_payload,
    build_document_payload_by_handle,
    build_documents_payload,
    change_document_state,
)
from nora.web.memory import SubjectClaims, build_memory_payload
from nora.web.persons import build_person_profile_payload, build_persons_roster_payload
from nora.web.presence import (
    build_presence_history_payload,
    build_presence_payload,
    build_presence_places_payload,
)
from nora.web.skills import build_skills_payload
from nora.web.status import build_status_payload
from nora.web.tools import build_tools_payload

log = logging.getLogger("nora.web.api")

_DEFAULT_PAGE = 1
_DEFAULT_PAGE_SIZE = 20
_DEFAULT_HISTORY_HOURS = 24
_DEFAULT_ANALYTICS_DAYS = 30
_MAX_ANALYTICS_DAYS = 90
_DAY_MS = 24 * 60 * 60 * 1000


def _needs_a_build(
    handler: Callable[[web.Request], Awaitable[web.Response]],
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Return 503 without a current Rollup build because empty success implies no activity."""

    async def wrapped(request: web.Request) -> web.Response:
        try:
            return await handler(request)
        except NoRollupBuildError:
            return web.json_response(
                {"error": "unavailable", "reason": "no Rollup build yet"}, status=503,
            )

    return wrapped


class _BadQueryError(Exception):
    """An int-typed query param didn't parse — the route turns this into a
    400, matching the existing `hours` param's own handling below."""


def _int_query(request: web.Request, name: str, default: int) -> int:
    raw = request.query.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise _BadQueryError(name) from None


def _analytics_subject_ids(circles: tuple[Circle, ...]) -> list[str]:
    """Return known circle subjects once, preserving roster order."""
    seen: set[str] = set()
    subject_ids: list[str] = []
    for circle in circles:
        for ref in circle.people:
            if ref.person_id not in seen:
                seen.add(ref.person_id)
                subject_ids.append(ref.person_id)
    return subject_ids


def _viewer_circles(request: web.Request) -> tuple[Circle, ...] | None:
    """Limit visibility to shared circles. None marks an absent or unknown viewer."""
    person_id = request.query.get("personId")
    if not person_id or _ctx(request)["web_persons"].by_person.get(person_id) is None:
        return None
    return tuple(
        c for c in _ctx(request)["web_presence_circles"] if person_id in c.person_ids
    )


_VIEWER_REQUIRED = {"status": "refused", "note": "a valid personId is required"}


async def _presence_places(request: web.Request) -> web.Response:
    circles = _viewer_circles(request)
    if circles is None:
        return web.json_response(_VIEWER_REQUIRED, status=400)
    context = _ctx(request)
    scopes = context["web_profile_scopes_of"]
    units = tuple(unit for unit, _ in scopes(request.query["personId"])) if scopes else ()
    body = await build_presence_places_payload(
        presence=context["web_presence"], circles=circles, units=units,
    )
    return web.json_response(body)


def _place_payload(place: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": place["kind"],
        "label": place["label"],
        "saved": place["saved"],
        "lat": place["lat"],
        "lng": place["lng"],
        "radiusM": place["radius_m"],
        "confidence": place["confidence"],
        "firstSeenTs": place["first_seen_ts"],
        "lastSeenTs": place["last_seen_ts"],
        "stayCount": place["stay_count"],
        "totalDwellMs": place["total_dwell_ms"],
    }


def _trip_payload(trip: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": trip["id"],
        "startedTs": trip["started_ts"],
        "endedTs": trip["ended_ts"],
        "distanceM": trip["distance_m"],
        "avgSpeedKmh": trip["avg_speed_kmh"],
        "fixCount": trip["fix_count"],
        "corridorId": trip["corridor_id"],
        "corridorSampleCount": trip["corridor_sample_count"],
    }


def _corridor_payload(corridor: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": corridor["id"],
        "sampleCount": corridor["sample_count"],
        "firstSeenTs": corridor["first_seen_ts"],
        "lastSeenTs": corridor["last_seen_ts"],
        # Use address endpoints as provisional names because reverse sequences form distinct
        # corridors.
        "sequence": corridor["sequence"],
    }


async def _memory_response(payload: Awaitable[list[dict[str, Any]]]) -> web.Response:
    try:
        return web.json_response(await payload)
    except RetrievalUnavailableError as exc:
        log.warning("memory page unavailable: %s", exc)
        return web.json_response(
            {"status": "unavailable", "note": "memory is not available"}, status=503,
        )


def register_web_routes(
    app: web.Application, *, store: RecordStore,
    persons: Persons, started_at: float,
    presence: PresenceReader | None, presence_circles: tuple[Circle, ...],
    skills_dir: Path | Sequence[Path], doctrine_store: DoctrineStore,
    mobility: SqlMobilityStore | None = None,
    workspaces_of: Callable[[str], tuple[str, ...]] | None = None,
    documents: DocumentStore | None = None,
    rooms_of: Callable[[str], frozenset[RoomKey]] | None = None,
    blobs: BlobStore | None = None,
    room_label: Callable[[str, str], str] | None = None,
    artifacts: ComputerExportStore | None = None,
    profile: SubjectClaims | None = None,
    profile_screen: Callable[[str], str | None] = scan_reply,
    profile_scopes_of: Callable[[str], tuple[tuple[str, str], ...]] | None = None,
    skill_variants: Mapping[str, str] | None = None,
) -> None:
    app["web_store"], app["web_artifacts"] = store, artifacts
    app["web_workspaces_of"] = workspaces_of
    app["web_profile"] = profile
    app["web_profile_screen"] = profile_screen
    app["web_profile_scopes_of"] = profile_scopes_of
    app["web_documents"] = documents
    app["web_rooms_of"] = rooms_of
    app["web_room_label"] = room_label
    app["web_blobs"] = blobs
    app["web_persons"] = persons
    app["web_started_at"] = started_at
    app["web_presence"] = presence
    app["web_presence_circles"] = presence_circles
    app["web_mobility"] = mobility
    app["web_skills_dir"], app["web_skill_variants"] = skills_dir, skill_variants
    app["web_doctrine_store"] = doctrine_store

    async def status(request: web.Request) -> web.Response:
        a = _ctx(request)
        body = await build_status_payload(
            store=a["web_store"],
            started_at=a["web_started_at"],
        )
        return web.json_response(body)

    async def memory(request: web.Request) -> web.Response:
        a = _ctx(request)
        return await _memory_response(build_memory_payload(
            persons=a["web_persons"], person_id=request.query.get("personId"),
            workspaces_of=a["web_workspaces_of"],
            profile=a["web_profile"], profile_scopes_of=a["web_profile_scopes_of"],
            rooms_of=a["web_rooms_of"], screen=a["web_profile_screen"],
        ))

    async def persons_roster(request: web.Request) -> web.Response:
        body = build_persons_roster_payload(persons=_ctx(request)["web_persons"])
        return web.json_response(body)

    async def tools(request: web.Request) -> web.Response:
        # Read registry metadata without invoking tools. A malformed entry must not take down the
        # catalogue.
        return web.json_response(build_tools_payload())

    async def person_profile(request: web.Request) -> web.Response:
        a = _ctx(request)
        body = await build_person_profile_payload(
            persons=a["web_persons"],
            person_id=request.match_info["personId"],
        )
        if body is None:
            return web.json_response({"error": "not_found"}, status=404)
        return web.json_response(body)

    async def presence_positions(request: web.Request) -> web.Response:
        circles = _viewer_circles(request)
        if circles is None:
            return web.json_response(_VIEWER_REQUIRED, status=400)
        body = await build_presence_payload(
            presence=_ctx(request)["web_presence"], circles=circles,
        )
        return web.json_response(body)

    async def presence_analytics_places(request: web.Request) -> web.Response:
        circles = _viewer_circles(request)
        if circles is None:
            return web.json_response(_VIEWER_REQUIRED, status=400)
        a = _ctx(request)
        # Use a local name because the architecture check cannot identify callers through subscript
        # receivers.
        mobility = a["web_mobility"]
        if a["web_presence"] is None or mobility is None:
            return web.json_response({"subjects": []})
        subjects = []
        for subject_id in _analytics_subject_ids(circles):
            places = await mobility.places_with_aggregates(
                subject_id=subject_id,
            )
            subjects.append(
                {
                    "subjectId": subject_id,
                    "places": [_place_payload(place) for place in places],
                }
            )
        return web.json_response({"subjects": subjects})

    async def presence_analytics_rhythm(request: web.Request) -> web.Response:
        subject_id = request.query.get("subjectId")
        circles = _viewer_circles(request)
        if circles is None:
            return web.json_response(_VIEWER_REQUIRED, status=400)
        try:
            days = _int_query(request, "days", _DEFAULT_ANALYTICS_DAYS)
        except _BadQueryError:
            return web.json_response({"error": "invalid days"}, status=400)
        if days <= 0:
            return web.json_response({"error": "invalid days"}, status=400)
        days = min(days, _MAX_ANALYTICS_DAYS)
        empty: dict[str, object] = {
            "subjectId": subject_id, "bins": [], "windowDays": days,
        }
        a = _ctx(request)
        mobility = a["web_mobility"]  # local NAME — see presence_analytics_places
        if (
            a["web_presence"] is None
            or mobility is None
            or subject_id is None
            or subject_id not in _analytics_subject_ids(circles)
        ):
            return web.json_response(empty)
        bins = await mobility.rhythm_bins(
            subject_id=subject_id, window_ms=days * _DAY_MS,
        )
        return web.json_response(
            {
                "subjectId": subject_id,
                "bins": [
                    {
                        "hourOfWeek": bucket["hour_of_week"],
                        "stayCount": bucket["stay_count"],
                        "totalDwellMs": bucket["total_dwell_ms"],
                    }
                    for bucket in bins
                ],
                "windowDays": days,
            }
        )

    async def presence_analytics_routes(request: web.Request) -> web.Response:
        subject_id = request.query.get("subjectId")
        circles = _viewer_circles(request)
        if circles is None:
            return web.json_response(_VIEWER_REQUIRED, status=400)
        try:
            days = _int_query(request, "days", _DEFAULT_ANALYTICS_DAYS)
        except _BadQueryError:
            return web.json_response({"error": "invalid days"}, status=400)
        if days <= 0:
            return web.json_response({"error": "invalid days"}, status=400)
        days = min(days, _MAX_ANALYTICS_DAYS)
        empty: dict[str, object] = {
            "subjectId": subject_id, "trips": [], "corridors": [],
        }
        a = _ctx(request)
        mobility = a["web_mobility"]  # local NAME — see presence_analytics_places
        if (
            a["web_presence"] is None
            or mobility is None
            or subject_id is None
            or subject_id not in _analytics_subject_ids(circles)
        ):
            return web.json_response(empty)
        result = await mobility.trips_with_corridors(
            subject_id=subject_id, window_ms=days * _DAY_MS,
        )
        return web.json_response(
            {
                "subjectId": subject_id,
                "trips": [_trip_payload(trip) for trip in result["trips"]],
                "corridors": [
                    _corridor_payload(corridor) for corridor in result["corridors"]
                ],
            }
        )

    async def presence_history(request: web.Request) -> web.Response:
        raw_hours = request.query.get("hours")
        try:
            hours = int(raw_hours) if raw_hours is not None else _DEFAULT_HISTORY_HOURS
        except ValueError:
            return web.json_response({"error": "invalid hours"}, status=400)
        if hours <= 0:
            return web.json_response({"error": "invalid hours"}, status=400)
        circles = _viewer_circles(request)
        if circles is None:
            return web.json_response(_VIEWER_REQUIRED, status=400)
        body = await build_presence_history_payload(
            presence=_ctx(request)["web_presence"], circles=circles,
            person_id=request.match_info["person_id"], hours=hours,
        )
        if body is None:
            return web.json_response({"error": "no such circle member"}, status=404)
        return web.json_response(body)

    async def skills(request: web.Request) -> web.Response:
        a = _ctx(request)
        body = await build_skills_payload(
            skills_dir=a["web_skills_dir"], variants=a.get("web_skill_variants"))
        return web.json_response(body)

    async def doctrine(request: web.Request) -> web.Response:
        body = build_doctrine_payload(doctrine_store=_ctx(request)["web_doctrine_store"])
        return web.json_response(body)

    def _documents_unavailable() -> web.Response:
        return web.json_response(
            {"status": "unavailable", "note": "documents are not available"}, status=503,
        )

    async def documents_list(request: web.Request) -> web.Response:
        # Viewer-scoped like `events_list`: `personId` comes from the session through the
        # portal's proxy (a browser-supplied one is dropped there) and must be a person
        # this deployment knows.
        a = _ctx(request)
        if a["web_documents"] is None or a["web_rooms_of"] is None:
            return _documents_unavailable()
        person_id = request.query.get("personId")
        if not person_id or a["web_persons"].by_person.get(person_id) is None:
            return web.json_response(
                {"status": "refused", "note": "a valid personId is required"}, status=400,
            )
        try:
            page = _int_query(request, "page", _DEFAULT_PAGE)
            page_size = _int_query(request, "pageSize", _DEFAULT_PAGE_SIZE)
        except _BadQueryError as exc:
            return web.json_response({"error": f"invalid {exc}"}, status=400)
        # The default list is the active documents; `state=archived` is the Archived
        # filter. A deleted document is never listed, so `deleted` is a bad query.
        listed = request.query.get("state", "active")
        if listed not in ("active", "archived"):
            return web.json_response({"error": "invalid state"}, status=400)
        # `q` narrows the same list: the current revision's title or text, ignoring case.
        # A longer one is refused, never cut, so a query never silently means something else.
        query = request.query.get("q", "")
        # A control character (NUL above all: Postgres refuses it in text) is as invalid as
        # an over-long one, so it is a 400 here and never a 500 from the store.
        if len(query) > DOCUMENT_QUERY_MAX or any(
            ord(ch) < 32 or ord(ch) == 127 for ch in query
        ):
            return web.json_response({"error": "invalid q"}, status=400)
        body = await build_documents_payload(
            store=a["web_documents"], rooms_of=a["web_rooms_of"], persons=a["web_persons"],
            person_id=person_id, page=page, page_size=page_size,
            state="archived" if listed == "archived" else "active", query=query,
            room_label=a["web_room_label"],
        )
        return web.json_response(body)

    async def documents_detail(request: web.Request) -> web.Response:
        a = _ctx(request)
        if a["web_documents"] is None or a["web_rooms_of"] is None:
            return _documents_unavailable()
        person_id = request.query.get("personId")
        if not person_id or a["web_persons"].by_person.get(person_id) is None:
            return web.json_response(
                {"status": "refused", "note": "a valid personId is required"}, status=400,
            )
        ref = request.match_info["id"]
        if is_handle(ref):
            # A link's 12-hex handle, resolved among what this person may read.
            body = await build_document_payload_by_handle(
                room_label=a["web_room_label"],
                store=a["web_documents"], rooms_of=a["web_rooms_of"],
                persons=a["web_persons"], person_id=person_id, handle=ref,
            )
        else:
            try:
                document_id = UUID(ref)
            except ValueError:
                return web.json_response({"status": "refused", "note": "bad id"}, status=400)
            body = await build_document_payload(
                room_label=a["web_room_label"],
                store=a["web_documents"], rooms_of=a["web_rooms_of"],
                persons=a["web_persons"], person_id=person_id, document_id=document_id,
            )
        if body is None:
            # Never a distinct "forbidden": an id must not confirm a document exists.
            return web.json_response({"status": "not_found"}, status=404)
        return web.json_response(body)

    async def documents_media(request: web.Request) -> web.Response:
        # Require viewer access, a document reference and verified raster bytes. Return the same 404
        # for all refusals. Sandbox and nosniff prevent mislabeled content executing on this origin.
        a = _ctx(request)
        if a["web_documents"] is None or a["web_rooms_of"] is None:
            return _documents_unavailable()
        person_id = request.query.get("personId")
        if not person_id or a["web_persons"].by_person.get(person_id) is None:
            return web.json_response(
                {"status": "refused", "note": "a valid personId is required"}, status=400,
            )
        try:
            document_id = UUID(request.match_info["id"])
        except ValueError:
            return web.json_response({"status": "refused", "note": "bad id"}, status=400)
        found = await build_document_media(
            store=a["web_documents"], rooms_of=a["web_rooms_of"], blobs=a["web_blobs"],
            person_id=person_id, document_id=document_id, sha=request.match_info["sha"],
        )
        if found.status == "unavailable":
            return _documents_unavailable()
        if found.status == "not_found":
            return web.json_response({"status": "not_found"}, status=404)
        return web.Response(
            body=found.data,
            content_type=found.media_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
                "Cache-Control": "private, no-store",
                "Content-Disposition": "inline",
            },
        )

    async def documents_state(request: web.Request) -> web.Response:
        # Gate state changes like reads using the proxy session. Deleted, inaccessible and missing
        # documents share a 404.
        a = _ctx(request)
        if a["web_documents"] is None or a["web_rooms_of"] is None:
            return _documents_unavailable()
        person_id = request.query.get("personId")
        if not person_id or a["web_persons"].by_person.get(person_id) is None:
            return web.json_response(
                {"status": "refused", "note": "a valid personId is required"}, status=400,
            )
        try:
            document_id = UUID(request.match_info["id"])
        except ValueError:
            return web.json_response({"status": "refused", "note": "bad id"}, status=400)
        try:
            payload = await request.json()
        except ValueError:
            return web.json_response({"status": "refused", "note": "bad body"}, status=400)
        state = payload.get("state") if isinstance(payload, dict) else None
        try:
            change = await change_document_state(
                store=a["web_documents"], rooms_of=a["web_rooms_of"],
                persons=a["web_persons"], person_id=person_id,
                document_id=document_id, state=str(state),
                room_label=a["web_room_label"],
            )
        except Exception:  # a store that is down is "could not check", never "not found"
            log.exception("document state change failed")
            return _documents_unavailable()
        if change.status == "bad_state":
            return web.json_response({"status": "refused", "note": "bad state"}, status=400)
        if change.status == "not_found":
            return web.json_response({"status": "not_found"}, status=404)
        return web.json_response(change.body)

    app.router.add_get("/app/v1/status", status)
    app.router.add_get("/app/v1/skills", skills)
    app.router.add_get("/app/v1/tools", tools)
    app.router.add_get("/app/v1/doctrine", doctrine)
    app.router.add_get("/app/v1/memory", memory)
    app.router.add_get("/app/v1/persons", persons_roster)
    app.router.add_get("/app/v1/persons/{personId}", person_profile)
    app.router.add_get("/app/v1/presence", presence_positions)
    app.router.add_get("/app/v1/presence/places", _presence_places)
    app.router.add_get(
        "/app/v1/presence/analytics/places", _needs_a_build(presence_analytics_places),
    )
    app.router.add_get(
        "/app/v1/presence/analytics/rhythm", _needs_a_build(presence_analytics_rhythm),
    )
    app.router.add_get(
        "/app/v1/presence/analytics/routes", _needs_a_build(presence_analytics_routes),
    )
    app.router.add_get("/app/v1/presence/{person_id}/history", presence_history)
    app.router.add_get("/app/v1/documents", documents_list)
    app.router.add_get("/app/v1/documents/{id}", documents_detail)
    app.router.add_get("/app/v1/documents/{id}/media/{sha}", documents_media)
    app.router.add_post("/app/v1/documents/{id}/state", documents_state)
    register_document_history_routes(app)
    register_artifact_routes(app)
