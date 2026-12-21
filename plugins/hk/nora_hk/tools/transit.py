"""`transit_read`: live arrivals on a Hong Kong bus or feeder route."""

from __future__ import annotations

import logging

from nora.agent.egress import scan_outside
from nora.agent.security import scan_identifiers
from nora.location.app.circles import record_result as _record

log = logging.getLogger("nora.tools")


def _make_transit_read(deps, sources):
    content_checks = deps.content_checks
    metrics = deps.metrics
    transit_source = sources.transit

    async def transit_read(route: str, near: str = "") -> dict:
        """When the next buses leave on a Hong Kong bus or feeder route. Call
        this for ANY question about a bus by number.

        It is live only: it answers about right now, never about a bus later
        today. Never state a bus time that did not come from here.

        Returns `status`: ok, nothing_found or unavailable (plus `near.status`
        when you passed `near`), with a `note` on how to report it.

        Args:
            route: The route number exactly as it was said.
            near: The stop or place name exactly as the person said it, for times
                at that stop. Leave it out unless they named one.
        """
        if kind := (scan_outside(route, content_checks=content_checks)
                    or scan_outside(near, content_checks=content_checks)):
            _record(metrics, "transit_read", "unavailable", reason=kind)
            return {"status": "unavailable", "note": "Give a public bus route and stop name."}
        if transit_source is None:
            _record(metrics, "transit_read", "unavailable")
            return {
                "status": "unavailable",
                "note": "Transit isn't set up here. Say you couldn't check, "
                "and don't guess a time.",
            }
        try:
            out = await transit_source.arrivals(route, near=near)
        except Exception:
            # Preserve unavailable even if the transit client raises instead of reporting failure.
            log.exception("transit_read failed")
            out = {
                "status": "unavailable",
                "note": "I could not check the buses just now. Say so, and do "
                "not say there are no buses or guess a time.",
            }
        # Screen echoed model input even though route numbers are constrained before URL
        # construction.
        if scan_identifiers(str(out.get("route", "")), content_checks=content_checks) is not None:
            out.pop("route", None)
        # Echo near.asked to distinguish calls in one turn. Screen free text here because infra
        # cannot reach the scanner.
        near_info = out.get("near")
        if isinstance(near_info, dict):
            for key in ("asked", "stop"):
                if (
                    scan_identifiers(str(near_info.get(key, "")), content_checks=content_checks)
                    is not None
                ):
                    near_info.pop(key, None)
            if isinstance(near_info.get("could_be"), list):
                near_info["could_be"] = [
                    name
                    for name in near_info["could_be"]
                    if scan_identifiers(str(name), content_checks=content_checks) is None
                ]
        _record(
            metrics,
            "transit_read",
            out["status"],
            known_route=out.get("known_route"),
            directions=len(out.get("directions") or ()),
            **(
                {"near": near_info["status"]}
                if isinstance(near_info, dict) and "status" in near_info
                else {}
            ),
        )
        return out

    return transit_read
