from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, Literal
from uuid import UUID

from nora.agent.toolkit.pages import _without_map_coordinates
from nora.agent.toolkit.results import _record
from nora.agent.toolkit.spec import _spec
from nora.documents.check import READ_CHARS, readable
from nora.domain.documents import is_handle as _is_document_handle
from nora.domain.identity import room_handle
from nora.memory import note_beside, note_sources
from nora.obs.logging import current_tag_id

log = logging.getLogger("nora.tools")


# Leave room for the component structure around a full-length text.
_EDIT_CHARS = 2 * READ_CHARS


def _content(spec, for_edit: bool = False) -> dict:
    text = readable(spec)
    if len(text) > READ_CHARS:
        return {"status": "unavailable", "note": (
            f"This document exceeds {READ_CHARS} readable characters. Shorten or split it."
        )}
    if for_edit:
        editable = _without_map_coordinates(spec)
        if len(json.dumps(editable, ensure_ascii=False)) > _EDIT_CHARS:
            return {"status": "unavailable", "note": (
                f"The edit JSON exceeds {_EDIT_CHARS} characters. Shorten or split the document."
            )}
        return {"spec": editable}
    return {"text": text}


async def _verify(service, out, platform, room, requester) -> dict:
    result = {"status": "ok", "saved": True, "verified": False,
              "document_id": str(out.document_id), "revision": out.revision}
    try:
        saved = await service.read(
            platform=platform, conversation_id=room, person_id=requester,
            document_id=out.document_id,
        )
        if (saved.status == "ok" and saved.document_id == out.document_id
                and saved.revision == out.revision and saved.spec is not None):
            content = _content(saved.spec)
            if "text" in content:
                return {**result, **content, "verified": True, "title": saved.title}
    except Exception:
        log.exception("Document verification failed")
    return result


def _make__document_findings(deps):
    def _document_findings(findings: Sequence[Any]) -> list[str]:
        """The checker's findings as plain sentences, each led by where it is."""
        return [f"{f.path}: {f.message}" if f.path else str(f.message) for f in findings]

    return _document_findings


def _make__document_id(deps):
    def _document_id(raw: str | None) -> UUID | None:
        try:
            return UUID(str(raw).strip())
        except (ValueError, TypeError, AttributeError):
            return None

    return _document_id


def _make_document_publish(deps):
    async def document_publish(
        spec: dict[str, Any] | str | None = None,
        document_id: str | None = None,
        base_revision: int | None = None,
    ) -> dict:
        """Publish a document to the web app, a plan, report or itinerary people
        open later. Call this when somebody asks for one. Returns where to open it.

        MUST: send the document as a JSON object in `spec`, never HTML, markup
        or a file on your computer. Call once with no `spec` to read the
        component catalog first.

        MUST: to change a document, pass its `document_id` and the `revision`
        `document_read` gave you as `base_revision`.

        Keep the rendered text within 40,000 characters. Shorten longer work
        or split it into linked documents. People open links while signed in.

        `saved` means the write succeeded. `verified` means the same document
        and revision were read back and the result includes their text.
        If saved but unverified, report that without a link. Never repeat the write.

        `status` is one of:
        - `ok`: saved. Only a verified revision can carry a link.
        - `bad_arguments`: nothing stored; the findings say what to fix, or the
          revision is stale.
        - `not_found`: no such document in this room.
        - `unavailable`: not stored.
        Every result carries a `note` saying how to report it.

        Args:
            spec: The document, one JSON object. Leave out to read the catalog.
            document_id: The document to change. Leave out for a new one.
            base_revision: The revision you read, required with `document_id`.
        """
        c = SimpleNamespace(
            spec=spec,
            document_id=document_id,
            base_revision=base_revision,
            documents=deps.documents,
            metrics=deps.metrics,
            room=deps.room,
            subagent_job=deps.subagent_job,
            _disclosed_live_addresses=deps._disclosed_live_addresses,
            _document_findings=_make__document_findings(deps),
            _document_id=_make__document_id(deps),
            _route_person_names=deps._route_person_names,
            bound_conversation_id=deps.bound_conversation_id,
            document_actor=deps.document_actor,
            document_asked=deps.document_asked,
            link_carry=deps.link_carry,
        )
        k_, _, v_ = await _document_publish__validate(c)
        if k_:
            return v_
        k_, _, v_ = await _document_publish__record(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return document_publish


def _make_document_read(deps):
    documents = deps.documents
    metrics = deps.metrics
    room = deps.room
    _document_id = _make__document_id(deps)
    bound_conversation_id = deps.bound_conversation_id
    link_carry = deps.link_carry

    async def document_read(document_id: str, for_edit: bool = False) -> dict:
        """Read a room document as text with its revision. Call this before editing
        or when you need its contents.

        Set for_edit=true for the JSON spec instead when preparing an edit.

        Args:
            document_id: The `document_id` a publish gave you, or the 12-hex code
                at the end of its link.
            for_edit: Return editable JSON instead of text.
        """
        tool = "document_read"
        note_beside()  # A document that is opened says its own.
        if documents is None:
            _record(metrics, tool, "unavailable", reason="not_wired")
            return {
                "status": "unavailable",
                "note": "I can't read documents right now. Say you could not check.",
            }
        tagger = getattr(room, "tagger", None)
        requester = getattr(room, "document_grant", None) or getattr(tagger, "person_id", None)
        if not requester:
            _record(metrics, tool, "unavailable", reason="no_requester")
            return {
                "status": "unavailable",
                "note": "Without a requester I cannot check whether this document exists.",
            }
        target = _document_id(document_id)
        handle = str(document_id or "").strip().lower()
        if target is None and not _is_document_handle(handle):
            _record(metrics, tool, "not_found", reason="bad_id")
            return {
                "status": "not_found",
                "note": "That is not a document id, so nothing was read.",
            }
        try:
            out = await documents.read(
                platform=room.platform if room is not None else "",
                conversation_id=bound_conversation_id,
                document_id=target,
                handle="" if target is not None else handle,
                person_id=requester,
            )
        except Exception:
            log.exception("document_read failed")
            _record(metrics, tool, "unavailable", reason="raised")
            return {
                "status": "unavailable",
                "note": "I could not read it. Say you could not check.",
            }
        if out.status == "refused":
            _record(metrics, tool, "not_found")
            return {
                "status": "not_found",
                "note": "There is no document with that id in this room.",
            }
        if out.status != "ok" or out.spec is None:
            _record(metrics, tool, "unavailable", reason=out.status)
            return {
                "status": "unavailable",
                "note": "I could not read it. Say you could not check.",
            }
        content = _content(out.spec, for_edit)
        if "status" in content:
            _record(metrics, tool, "unavailable", reason="size")
            return content
        _record(metrics, tool, "ok", revision=out.revision)
        result: dict[str, Any] = {
            "status": "ok",
            "document_id": str(out.document_id),
            "revision": out.revision,
            "title": out.title,
        }
        if out.url:  # no public origin configured = no link, and none is invented
            link_carry.mint_document(out.url, published=False)
            result["url"] = out.url
            result["link_note"] = (
                "You may repeat this `url` exactly as given; a document link "
                "you did not get from a tool this turn is removed."
            )
        if getattr(out, "state", "active") != "active":
            result["state"] = out.state
        return {
            **result, **content,
            "note": ("Apply the change and publish with base_revision set to revision."
                     if for_edit else "This is the saved revision."),
        }

    return document_read


def _make_document_set_status(deps):
    documents = deps.documents
    metrics = deps.metrics
    room = deps.room
    _document_id = _make__document_id(deps)
    bound_conversation_id = deps.bound_conversation_id
    document_actor = deps.document_actor
    link_carry = deps.link_carry

    async def document_set_status(
        document_id: str,
        state: Literal["archived", "deleted", "active"],
    ) -> dict:
        """Archive, delete or restore a whole document made in this room. Call this
        when somebody asks to archive, delete or bring back a document.

        `archived` takes it off the documents list; its link still opens it, and
        it cannot be changed until restored. `deleted` takes it off every list
        and its link stops opening; nothing is erased. `active` restores either
        one. Your documents view lists put-away documents with their ids.

        Returns `status`: ok, not_found or unavailable, with a `note`.

        Args:
            document_id: The document's id from your documents view, or the
                12-hex code at the end of its link.
            state: The state to put it in.
        """
        tool = "document_set_status"
        if documents is None:
            _record(metrics, tool, "unavailable", reason="not_wired")
            return {
                "status": "unavailable",
                "note": "I can't change documents right now. Say so; nothing changed.",
            }
        tagger = getattr(room, "tagger", None) if room is not None else None
        if document_actor != "tag" or tagger is None:
            _record(metrics, tool, "unavailable", reason="no_requester")
            return {
                "status": "unavailable",
                "note": "A document's state is changed for the person who asked, "
                "and nobody asked here, so nothing changed.",
            }
        target = _document_id(document_id)
        handle = str(document_id or "").strip().lower()
        if target is None and not _is_document_handle(handle):
            _record(metrics, tool, "not_found", reason="bad_id")
            return {"status": "not_found", "note": "That is not a document id, so nothing changed."}
        try:
            out = await documents.set_state(
                platform=room.platform,
                conversation_id=bound_conversation_id,
                person_id=tagger.person_id,
                document_id=target,
                state=state,
                handle="" if target is not None else handle,
            )
        except Exception:
            log.exception("document_set_status failed")
            _record(metrics, tool, "unavailable", reason="raised")
            return {
                "status": "unavailable",
                "note": "It could not be changed, so nothing changed. Say you could not.",
            }
        rules = [f.rule for f in out.findings]
        if out.status == "refused" and "no_such_document" in rules:
            _record(metrics, tool, "not_found")
            return {
                "status": "not_found",
                "note": "There is no document with that id in this room. Nothing changed.",
            }
        if out.status != "ok":
            _record(metrics, tool, "unavailable", reason=rules[0] if rules else out.status)
            return {
                "status": "unavailable",
                "note": "It could not be changed, so nothing changed. Say you could not.",
            }
        _record(metrics, tool, "ok", state=out.state)
        notes = {
            "archived": "Archived. It is off the documents list; its link still "
            "opens it. Setting it active brings it back.",
            "deleted": "Deleted. It is off every list and its link no longer opens. "
            "Nothing was erased: setting it active brings it back.",
            "active": "Active again: listed, and it can be changed.",
        }
        result: dict[str, Any] = {
            "status": "ok",
            "document_id": str(out.document_id),
            "title": out.title,
            "state": out.state,
            "previous": out.previous,
            "note": notes.get(out.state, "Done.")
            if out.changed
            else f"It was already {out.state}; nothing changed.",
        }
        if out.url and out.changed and out.state == "active":
            link_carry.mint_document(out.url, published=False)
            result["url"] = out.url
        elif out.changed and out.document_id is not None:
            link_carry.withdraw_document(out.document_id)
        return result

    return document_set_status


async def _document_publish__validate(c):
    c.tool = "document_publish"
    if c.documents is None:
        _record(c.metrics, c.tool, "unavailable", reason="not_wired")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I can't publish documents right "
                    "now. Say so; do not invent a link and do not say one was made."
                ),
            },
        )
    c.link_carry.document_called()
    if c.spec is None or (isinstance(c.spec, str) and (not c.spec.strip())):
        _record(c.metrics, c.tool, "bad_arguments", reason="no_spec")
        return (
            True,
            None,
            {
                "status": "bad_arguments",
                "note": (
                    "No spec was sent, so nothing was "
                    "stored. The catalog is here: write the document against it and call again."
                ),
                "catalog": c.documents.catalog(),
            },
        )
    c.link_carry.document_tried()
    c.tagger = getattr(c.room, "tagger", None) if c.room is not None else None
    if c.document_actor not in c.document_asked or c.tagger is None:
        _record(c.metrics, c.tool, "unavailable", reason="no_requester")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "A document is published for the "
                    "person who asked, and nobody asked here, so nothing was stored."
                ),
            },
        )
    c.target: UUID | None = None
    if c.document_id is not None:
        c.target = c._document_id(c.document_id)
        if c.target is None:
            _record(c.metrics, c.tool, "bad_arguments", reason="bad_id")
            return (
                True,
                None,
                {
                    "status": "bad_arguments",
                    "note": (
                        "That is not a document id. "
                        "Use the `document_id` a publish or a read gave you."
                    ),
                },
            )
    return await _document_publish__publish(c)


async def _document_publish__publish(c):
    try:
        c.out = await c.documents.publish(
            platform=c.room.platform,
            conversation_id=c.bound_conversation_id,
            person_id=c.tagger.person_id,
            raw=c.spec,
            person_names=c._route_person_names,
            live_addresses=frozenset(c._disclosed_live_addresses),
            written_by=(f"{c.document_actor}:{current_tag_id() or ''}"),
            document_id=c.target,
            base_revision=c.base_revision,
        )
    except Exception:
        log.exception("document_publish failed")
        _record(c.metrics, c.tool, "unavailable", reason="raised")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "The document could not be saved, so nothing was stored. Say you could not."
                ),
            },
        )
    c.rules = [f.rule for f in c.out.findings]
    if c.out.status == "ok":
        _record(c.metrics, c.tool, "ok", revision=c.out.revision)
        c.link_carry.document_saved()
        result = await _verify(
            c.documents, c.out, c.room.platform, c.bound_conversation_id, c.tagger.person_id,
        )
        if not result["verified"]:
            return True, None, {**result, "status": "ok", "note": (
                "Saved, not verified. Do not retry the write or give a link."
            )}
        if c.out.url:
            c.link_carry.mint_document(c.out.url, published=True)
            result["url"] = c.out.url
        if c.subagent_job:
            delivery = (
                "Name it in your report by its title and this "
                "`document_id`: delivery reads it back. Do not write a link yourself."
            )
        elif c.out.url:
            delivery = (
                "The link to it is added to your reply for you: "
                "say it is saved and by what title, and for people signed in to the web app. "
                "Never write a link or the `document_id` yourself."
            )
        else:
            delivery = (
                "You have no link to give yet. Find it under Documents in the web app "
                "by title. Never write a path, a host or the `document_id` in a reply."
            )
        return True, None, {**result, "status": "ok", "note": "Saved and read back. " + delivery}
    return (False, None, None)


async def _document_publish__record(c):
    if c.out.status == "conflict":
        _record(c.metrics, c.tool, "bad_arguments", reason="conflict")
        return (
            True,
            None,
            {
                "status": "bad_arguments",
                "document_id": str(c.out.document_id),
                ("current_revision"): c.out.revision,
                "note": "The document changed since you read it, "
                "so nothing was stored. Read it again, apply your change to that, and publish "
                "again with its revision.",
            },
        )
    if c.out.status == "refused" and "document_not_active" in c.rules:
        _record(c.metrics, c.tool, "bad_arguments", reason="not_active")
        return (
            True,
            None,
            {
                "status": "bad_arguments",
                "note": (
                    "That document is archived or "
                    "deleted, so nothing was stored. Restore it with document_set_status (state "
                    "active) "
                    "first if the room wants it changed."
                ),
            },
        )
    if c.out.status == "refused" and "no_such_document" in c.rules:
        _record(c.metrics, c.tool, "not_found")
        return (
            True,
            None,
            {
                "status": "not_found",
                "note": (
                    "There is no document with that id in "
                    "this room. Nothing was stored. Publish without a `document_id` for a new one."
                ),
            },
        )
    if c.out.status == "refused" and "json" in c.rules:
        _record(c.metrics, c.tool, "bad_arguments", reason="not_json")
        return (
            True,
            None,
            {
                "status": "bad_arguments",
                "note": (
                    "Nothing was stored. The spec was "
                    "not valid JSON. Send `spec` as an object, not as text, fix the marked place, "
                    "and "
                    "call again. This call saved nothing, so do not tell anybody it was made."
                ),
                "findings": c._document_findings(c.out.findings),
            },
        )
    if c.out.status == "refused" and "closed_to_a_reader" in c.rules:
        _record(c.metrics, c.tool, "bad_arguments", reason="closed_to_a_reader")
        return (
            True,
            None,
            {
                "status": "bad_arguments",
                "note": (
                    "Nothing was stored: somebody who may read this document may not know all that "
                    "you looked at in this turn. Do not call again now. Say it could not be saved "
                    "here, and offer to make it from this room alone when somebody asks anew."
                ),
            },
        )
    if c.out.status == "refused":
        _record(c.metrics, c.tool, "bad_arguments", reason="findings")
        return (
            True,
            None,
            {
                "status": "bad_arguments",
                "note": "Nothing was stored. Fix each finding in the spec. " + next(
                    (f.message for f in c.out.findings if f.rule == "text"), ""
                ),
                "findings": c._document_findings(c.out.findings),
            },
        )
    _record(c.metrics, c.tool, "unavailable", reason=c.out.status)
    return (
        True,
        None,
        {
            "status": "unavailable",
            "note": (
                "The document could not be checked or "
                "saved, so nothing was stored. If it holds a Map, publish again with each place "
                "named in "
                "Markdown text instead; otherwise say it was not made."
            ),
        },
    )


def _session_target(authority):
    def target(agenda_room: str):
        grant = authority()
        if grant is not None:
            pairs = [room for room in grant.rooms if room_handle(":".join(room)) == agenda_room]
            if len(pairs) == 1:
                return grant, *pairs[0]
        return None, "", ""

    return target


def _make_session_document_list(reader, target, render):
    async def document_list(agenda_room: str = "") -> dict:
        """List shared document revisions. Call this when checking documentation.

        Returns status ok with the accessible index, nothing_found if empty, or
        unavailable when authority or the shared source cannot be checked.
        """
        note_beside()  # What is listed says its own.
        grant, p, cid = target(agenda_room)
        if grant is None or reader is None:
            return {
                "status": "unavailable",
                "note": "The shared document index could not be checked.",
            }
        view = await reader.read(platform=p, conversation_id=cid, person_id=grant)
        if view is None or view.unavailable:
            return {
                "status": "unavailable",
                "note": "The shared document index could not be checked.",
            }
        note_sources(*view.sources)
        return {
            "status": "ok" if view.lines else "nothing_found",
            "index": (block.render() if (block := render(view)) is not None else ""),
            "note": "Only shared active documents in this agenda room are listed.",
        }

    return document_list


def _make_session_document_read(service, target, read_revisions, document_id_of):
    async def document_read(document_id: str, agenda_room: str, for_edit: bool = False) -> dict:
        """Read a shared document revision. Call this before revising documentation.

        Use for_edit=true for the JSON spec instead of readable text. Returns ok, nothing_found
        without private metadata when absent, or unavailable when the source or
        authority cannot be checked.
        """
        note_beside()  # A document that is opened says its own.
        grant, p, cid = target(agenda_room)
        if grant is None or service is None:
            return {"status": "unavailable", "note": "The shared document could not be checked."}
        doc = document_id_of(document_id)
        handle = document_id if doc is None and _is_document_handle(document_id) else ""
        out = await service.read(
            platform=p, conversation_id=cid, person_id=grant, document_id=doc, handle=handle
        )
        if out.status != "ok" or out.state != "active":
            return {
                "status": "unavailable" if out.status == "unavailable" else "nothing_found",
                "note": "No readable active shared document was returned.",
            }
        content = _content(out.spec, for_edit)
        if "status" in content:
            return content
        read_revisions[(agenda_room, str(out.document_id))] = out.revision
        return {
            "status": "ok",
            "document_id": str(out.document_id),
            "revision": out.revision,
            **content,
            "note": "Revise only information superseded by cited agenda evidence.",
        }

    return document_read


def _make_session_document_revise(service, target, read_revisions, document_id_of):
    async def document_revise(
        document_id: str,
        base_revision: int,
        changes: list[dict],
        agenda_room: str,
    ) -> dict:
        """Revise shared documentation. Call this when evidence supersedes its revision.

        Each change has path (JSON pointer), old, new and sources (shown message ids).
        MUST preserve unrelated content and uncertainty; new text quotes cited evidence.
        A conflict needs a fresh read and decision, never an automatic overwrite.
        Returns status ok with saved revision, refused when evidence or the base
        revision fails validation, or unavailable without authority. Check verified.
        """
        grant, p, cid = target(agenda_room)
        doc = document_id_of(document_id)
        if grant is None or service is None or doc is None:
            return {
                "status": "unavailable",
                "note": "The revision authority could not be established.",
            }
        if read_revisions.get((agenda_room, str(doc))) != base_revision:
            return {"status": "refused", "note": "Read the current revision before changing it."}
        out = await service.publish(
            platform=p,
            conversation_id=cid,
            person_id=grant,
            document_id=doc,
            base_revision=base_revision,
            raw={"changes": changes},
            written_by="",
        )
        read_revisions.pop((agenda_room, str(doc)), None)
        if out.status != "ok":
            return {
                "status": out.status,
                "note": out.note or next((f.message for f in out.findings),
                                         "The revision was refused; nothing changed."),
            }
        result = await _verify(service, out, p, cid, grant)
        return {**result, "note": ("Saved and read back." if result["verified"] else
                                   "Saved, not verified. Do not retry the write or give a link.")}

    return document_revise


def room_document_read(service, authority, platform, conversation_id) -> Any:
    """A background pass's read of one room's shared documents, under its own authority."""
    read = _make_session_document_read(
        service, _session_target(lambda: authority), {}, _make__document_id(None),
    )

    async def document_read(document_id: str) -> dict:
        """Read a shared document in full. Call this when the documents list names one
        whose contents bear on what you are judging.

        Returns `status`: ok with document_id, revision and text, nothing_found or unavailable.

        Args:
            document_id: The document's ID from the documents list.
        """
        out = await read(document_id, room_handle(f"{platform}:{conversation_id}"))
        return {**out, "note": "This is the saved revision."} if out["status"] == "ok" else out

    return _spec("document_read", document_read)


def session_tool_specs(service, reader, authority, *, destination=None) -> list[Any]:
    """Bind the shared document service to a session capability, never a human identity."""
    from nora.language.documents_render import render_documents

    target = destination or _session_target(authority)
    document_id_of = _make__document_id(None)
    read_revisions: dict[tuple[str, str], int] = {}
    return [
        _spec("document_list", _make_session_document_list(reader, target, render_documents)),
        _spec(
            "document_read",
            _make_session_document_read(service, target, read_revisions, document_id_of),
        ),
        _spec(
            "document_revise",
            _make_session_document_revise(service, target, read_revisions, document_id_of),
        ),
    ]


def build(deps):
    document_publish = _make_document_publish(deps)
    document_read = _make_document_read(deps)
    document_set_status = _make_document_set_status(deps)
    room = deps.room
    grant = getattr(room, "document_grant", None)
    reader = getattr(room, "document_index", None)

    def destination(agenda_room: str):
        if grant is not None:
            key = (room.platform, deps.bound_conversation_id)
            if key in grant.rooms and agenda_room in ("", room_handle(":".join(key))):
                return grant, *key
        return None, "", ""

    session = session_tool_specs(deps.documents, reader, lambda: None, destination=destination)
    return (
        _spec("document_publish", document_publish),
        _spec("document_read", document_read),
        *(s for s in session if s.name != "document_read"),
        _spec("document_set_status", document_set_status),
    )
