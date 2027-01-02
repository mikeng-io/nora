"""Nora's way to put a fixed choice to named people and wait for their picks."""

from __future__ import annotations

import logging
from datetime import timedelta
from uuid import uuid4

from nora.agent.toolkit.results import _record
from nora.domain.graph_registration import aggregate_graph_id
from nora.domain.observations import Observation, SourceScope
from nora.domain.offers import ANSWERED, INVITATION, OfferPayload, offer_problem
from nora.domain.time_text import read_time
from nora.memory.adapters.tools.intentions import _parse_commit, submit_operations
from nora.memory.app.act_scope import resolve_graph_handle
from nora.memory.domain.admission_ports import AdmissionUnavailableError

log = logging.getLogger("nora.tools")

#: Whose record an offer is, where a platform's own objects name the account they were read with.
OFFER_ACCOUNT = "nora"
OPEN_AT_MOST = timedelta(days=30)

_UNAVAILABLE = "No offer was made. Say you cannot put the choice to them right now."


def _refused(note: str) -> dict:
    return {"status": "refused", "note": f"{note} No offer was made."}


def _make_offer_create(deps):
    metrics, admission, observations = deps.metrics, deps.intention_admission, deps.observations

    async def offer_create(
        intention: str, question: str, people: list[str], options: list[str] | None = None,
        until: str | None = None, replaces: str | None = None,
    ) -> dict:
        """Put a fixed choice to named people, who each pick one option in the portal. Call this
        when somebody wants several people here to choose between options.

        It opens an intention under the one it is about, which ends by itself once
        everyone asked has picked. Nothing is posted: tell them here with
        message_send that the choice waits in the portal.

        Returns `status`: ok, refused or unavailable, with a `note`.

        Args:
            intention: The open intention this choice settles, by its shown handle.
            question: What they choose, as they will read it.
            people: Identity IDs from member_list, all members of this room.
            options: The options, each a few words. Leave out to ask who comes: going,
                maybe or no.
            until: When it closes, an ISO 8601 time with an offset.
            replaces: To change an offer, the intention it opened.
        """
        result = await _create(intention, question, options, people, until, replaces)
        _record(metrics, "offer_create", result["status"], options=len(options or ()))
        return result

    async def _asked(people: list[str]) -> tuple[str, ...] | dict:
        """The people by identity, or why one of them cannot be asked."""
        found = []
        for ref in people:
            person = await admission.rooms.identity(ref)
            if person is None or not await admission.rooms.may_speak(
                deps.room.platform, deps.conversation_id, person,
            ):
                return _refused(f"{ref} is not a member of this room. Use identity IDs from "
                                "member_list.")
            found.append(person)
        return tuple(dict.fromkeys(found))

    async def _create(
        intention: str, question: str, options: list[str] | None, people: list[str],
        until: str | None, replaces: str | None,
    ) -> dict:
        relay, unit = deps.relay, None
        if deps.unit_for is not None and deps.room is not None:
            unit = deps.unit_for(deps.room.platform, deps.conversation_id)
        if (relay is None or relay.drafts is None or admission is None or observations is None
                or unit is None):
            return {"status": "unavailable", "note": _UNAVAILABLE}
        if deps.conversation_type != "group":
            return _refused("Offers go to people in a group room. Ask here in words.")
        labels = (tuple((str(n), label.strip()) for n, label in enumerate(options, 1))
                  if options else INVITATION)
        if problem := offer_problem(question, [label for _, label in labels], people):
            return _refused(problem)
        if not relay.may_show(
            (question, *(label for _, label in labels)), platform=deps.room.platform,
            conversation_id=deps.conversation_id,
            asked=deps.message.body if deps.message is not None else "",
        ):
            return _refused("There is something in those words this room may not hear.")
        now, closes = deps.now_fn(), read_time(until, admission.zone, end_of_day=True)
        if until is not None and (closes is None or not now < closes <= now + OPEN_AT_MOST):
            return _refused("Give until as a time within the next 30 days.")
        try:
            if replaces and not await admission.waits_on_offer(
                unit, resolve_graph_handle(replaces),
            ):
                return _refused("replaces takes the intention an open offer opened.")
            asked = await _asked(people)
        except AdmissionUnavailableError:
            return {"status": "unavailable", "note": _UNAVAILABLE}
        if isinstance(asked, dict):
            return asked
        ref = uuid4().hex
        scope = SourceScope(deps.room.platform, OFFER_ACCOUNT, deps.conversation_id)
        offer = aggregate_graph_id(
            "platform_object_state", (*scope.key(), "offer", ref, unit), None)
        payload = OfferPayload(
            offer="choice" if options else "invitation", question=question.strip(),
            options=labels, asked=asked,
            close_ms=int(closes.timestamp() * 1000) if closes is not None else None)
        asker = deps.relay_requester
        opened = (await submit_operations([{
            **({"op": "revise", "base": replaces} if replaces else {"op": "open"}),
            "form": "achieve", "content": payload.question, "owner": "nora",
            "owed_to": asker.person_id if asker is not None else "nora", "serves": [intention],
            "condition": {"form": "predicate", "value": {
                "graph_id": offer, "path": list(ANSWERED), "equals": True}},
            "delivery": "when_it_comes_up",
            **({"deadline": closes.isoformat()} if closes is not None else {}),
        }], admission, metrics, "offer_create", _parse_commit))["operations"][0]
        if opened["status"] != "admitted":
            return {"status": "unavailable" if opened["status"] == "unavailable" else "refused",
                    "note": f"{opened['note']} No offer was made."}
        now_ms = int(now.timestamp() * 1000)
        try:
            await observations.append(
                observation=Observation(
                    object_kind="offer", scope=scope, object_ref=ref, operation="create",
                    payload=payload, actor_status="not_applicable", occurred_ms=now_ms,
                    received_ms=now_ms, time_quality="upstream"),
                event_id=f"offer:{ref}", source_digest=f"offer:{ref}")
        except Exception as exc:  # noqa: BLE001 — never claimed as made, and never logged
            log.error("offer_create failed: %s", type(exc).__name__)
            return {"status": "unavailable", "intention": opened["id"],
                    "note": f"{_UNAVAILABLE} Drop that intention with graph_commit."}
        return {
            "status": "ok", "intention": opened["id"], "people": list(asked),
            "note": "The choice waits in the portal until it closes. Tell them so here. Their "
                    "picks reach you as they are made.",
        }

    return offer_create
