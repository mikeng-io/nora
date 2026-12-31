"""Which files' bytes the public door serves and takes in, gathered from their owners."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from nora.agent.own_pages import OwnClearances
from nora.computer import computer_exports_blob_route, is_export_blob_key
from nora.conversation import (
    CardPictureReads,
    LineFileReads,
    card_pictures_blob_route,
    is_card_key,
    is_line_file_key,
    line_files_blob_route,
)
from nora.documents import documents_blob_route
from nora.domain.api import Caller, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import CheckedBlobs
from nora.domain.computer_exports import ComputerExportStore
from nora.domain.documents import DocumentReaders, DocumentStore
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.values import now_utc
from nora.music import DoorMusic, music_blob_route
from nora.people import AuthorityService
from nora.web.v1 import BlobPayload, BlobRoute


def media_area() -> Any:
    """The media area, reached by name: its root imports what imports this module."""
    return importlib.import_module("nora.media")


def _files_blobs(
    documents: BlobRoute, *others: tuple[Callable[[str], bool], BlobRoute],
) -> BlobRoute:
    """One `files` blob route for its owners, chosen by key shape; each checks access."""

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        owner = next((route for is_its_key, route in others if is_its_key(key)), documents)
        if caller.kind not in owner.callers:  # The one path is open to more than each owner is.
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=now_utc(),
                        source=documents.stable_name, scope=Scope(kind=ScopeKind.SELF))
        return await owner.handler(caller, key)

    routes = (documents, *(route for _, route in others))
    return replace(
        documents,
        media_types=tuple(dict.fromkeys(kind for route in routes for kind in route.media_types)),
        handler=_get,
    )


def public_blobs(
    *,
    bindings: BindingStore,
    documents: DocumentStore | None = None, document_readers: DocumentReaders | None = None,
    topology: TopologySource | None = None,
    authority: AuthorityService | None = None,
    blobs: CheckedBlobs | None = None,
    exports: ComputerExportStore | None = None, own_clearances: OwnClearances | None = None,
    music: DoorMusic | None = None,
    line_files: LineFileReads | None = None,
    card_pictures: CardPictureReads | None = None,
    uploads: Any = None, gallery: Any = None, attachments: Any = None,
) -> tuple[BlobRoute, ...]:
    """Every blob route the public door serves, gathered from its owners, and what `files` takes
    in."""
    sounds = (music_blob_route(music.reads),) if music is not None else ()
    owners = (documents, topology, authority, blobs, exports, line_files, card_pictures, uploads,
              gallery, attachments)
    if not any(dep is not None for dep in owners):
        return sounds
    if documents is None or document_readers is None or topology is None or authority is None:
        raise ValueError(
            "documents, document_readers, topology and authority must be provided together")
    route = documents_blob_route(
        store=documents, bindings=bindings, readers=document_readers, blobs=blobs,
    )
    others: list[tuple[Callable[[str], bool], BlobRoute]] = []
    if exports is not None:
        if own_clearances is None:
            raise ValueError("exports and own_clearances must be provided together")
        others.append((is_export_blob_key, computer_exports_blob_route(
            store=exports, clearances=own_clearances, blobs=blobs)))
    if line_files is not None:
        others.append((is_line_file_key, line_files_blob_route(line_files)))
    if card_pictures is not None:
        others.append((is_card_key, card_pictures_blob_route(card_pictures)))
    if gallery is not None:
        media = media_area()
        others.append((media.is_media_blob_key, media.media_blob_route(gallery.reads)))
    if attachments is not None:
        media = media_area()
        others.append((media.is_attachment_blob_key, media.attachment_blob_route(attachments)))
    route = _files_blobs(route, *others) if others else route
    if uploads is not None:
        route = replace(route, upload=media_area().file_upload(
            uploads.files, max_bytes=uploads.max_bytes))
    return (route, *sounds)
