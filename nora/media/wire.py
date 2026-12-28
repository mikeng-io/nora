import functools
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nora.agent.egress import scan_identifiers
from nora.agent.video_desk import VideoDesk
from nora.app.composition_readers import fetch_provider, search_provider
from nora.domain.media_join import MediaJoin
from nora.domain.video import VIDEO_KIND
from nora.infra.sql.media_descriptions import SqlMediaDescriptionStore
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.owed_readings import SqlOwedReadings
from nora.infra.vision import MediaComprehender, VisionClient
from nora.ingest.comprehension import MediaComprehension
from nora.ingest.stickers import StickerReader
from nora.media.adapters.clean_copy import clean_copy
from nora.media.adapters.file_uploads import SqlFileUploads, take_files
from nora.media.adapters.tools import build as _build
from nora.media.app.file_uploads import FileUploads, LapsedFiles, hold_sent

"""Compose this area's tool adapters from shared dependencies."""


def tool_specs(deps):
    return _build(deps)


def media_delivery_impl(deps):
    from nora.media.adapters.tools.search import _make_send_media

    return _make_send_media(deps)


def media_fetch_impl(deps):
    from nora.media.adapters.tools.fetch import _make_media_fetch

    return _make_media_fetch(deps)


log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class StoresWiring:
    media_objects: Any


def stores(engine, metrics) -> StoresWiring:
    # Build the shared index before context assembly. Ingest records custody and comprehension
    # writes the reading.
    media_objects = SqlMediaObjectStore(engine, metrics=metrics)
    return StoresWiring(media_objects=media_objects)


@dataclass(frozen=True)
class JoinWiring:
    media_join: Any


def join(cfg, media_objects, metrics, *, names=None) -> JoinWiring:
    # Share one join across transcript builders so none shows bare handles where another shows
    # comprehension.
    content_checks = cfg.content_checks.enabled
    media_join = MediaJoin(
        store=media_objects,
        screen=functools.partial(scan_identifiers, content_checks=content_checks),
        metrics=metrics,
        render_chars=cfg.media.comprehension_render_chars,
        # Bound every query, including callers without wait_for. Keep this timeout shorter than the
        # standing store timeout.
        timeout_seconds=cfg.media.join_timeout_seconds,
        names=names,
    )
    return JoinWiring(media_join=media_join)


@dataclass(frozen=True)
class SourcesWiring:
    blobs: Any
    media_sources: Any


async def sources(cfg) -> SourcesWiring:
    # What reads or makes media brings the platforms' and models' clients with it, so it is loaded
    # where it is used: the public door takes files in through this module and needs none of it.
    from nora.app.composition_media import _build_media_custody

    media_sources, blobs = await _build_media_custody(cfg)
    return SourcesWiring(blobs=blobs, media_sources=media_sources)


@dataclass(frozen=True)
class DescribersWiring:
    comprehension: Any
    media_descriptions: Any
    sticker_reader: Any
    transcriber: Any
    vision_client: Any


def describers(
    _spawn,
    blobs,
    cfg,
    content_checks,
    engine,
    extra_model_clients,
    media_objects,
    metrics,
    model_client_for,
    route_model,
    tier,
) -> DescribersWiring:
    from nora.agent.telemetry import RawSpanRecorder
    from nora.app.composition_media import (
        _describe_max_bytes,
        _describe_models,
        _describe_providers,
        _direct_describer_clients,
    )

    # Pair the blob store with vision on the configured route. A disabled or unkeyed store is None.
    media_descriptions = SqlMediaDescriptionStore(engine, metrics=metrics)
    # Any modality naming a separate provider in `[providers]` gets its own pooled client.
    direct_clients = _direct_describer_clients(cfg)
    if extra_model_clients is not None:
        # Describer lanes create AsyncOpenAI clients outside the model lane;
        # folded into its list they close with it — otherwise nothing ever did.
        extra_model_clients.extend(direct_clients.values())
    vision_client = VisionClient(
        client=model_client_for("vision"),
        direct_clients=direct_clients,
        model=route_model("vision", cfg.media.vision_model),
        max_tokens=cfg.media.vision_max_tokens,
        reasoning_effort=cfg.media.vision_reasoning_effort,
        max_bytes=cfg.media.vision_max_bytes,
        # Pass inputs because the number of serial 90-second windows is known only when cut_video
        # runs per request.
        timeout_seconds=cfg.media.vision_timeout_seconds,
        loop_timeout_seconds=tier.timeout_seconds,
        # Inject per-call usage, model and provider tracing because infra cannot import agent.
        span_recorder=RawSpanRecorder(),
    )
    # Resolve sticker identity at parse time to avoid repeat platform calls. The comprehension job
    # supplies the model step without a second client.
    sticker_reader = None
    if blobs is not None:
        sticker_reader = StickerReader(
            blobs=blobs,
            descriptions=media_descriptions,
            metrics=metrics,
        )
    # Spawn one pass per medium only with custody and comprehension enabled. Otherwise attachments
    # retain bare handles.
    comprehension: MediaComprehension | None = None
    if cfg.media.comprehension and blobs is not None:
        comprehension = MediaComprehension(
            blobs=blobs,
            store=media_objects,
            interpreter=MediaComprehender(
                client=vision_client,
                describe_models=_describe_models(cfg),
                describe_providers=_describe_providers(cfg),
                describe_max_bytes=_describe_max_bytes(cfg),
                text_model=(
                    cfg.endpoint("vision", cfg.media.comprehension_text_model)[2]
                    if cfg.media.comprehension_text_model
                    else ""
                ),
                chunk_seconds=cfg.media.describe.video.chunk_seconds,
                max_chunks=cfg.media.describe.video.chunk_max,
            ),
            metrics=metrics,
            spawn=_spawn,
            stickers_enabled=cfg.media.sticker_descriptions,
            max_concurrent=cfg.media.comprehension_max_concurrent,
            owed=SqlOwedReadings(engine),
        )
    # Disabled transcription records bare handles. Enabled voice notes use local STT.
    transcriber = None
    if cfg.speech.stt.enabled:
        from nora.infra.speech import SenseVoiceTranscriber

        transcriber = SenseVoiceTranscriber(
            endpoint=cfg.speech.stt.endpoint,
            language=cfg.speech.stt.language,
            timeout_seconds=cfg.speech.stt.timeout_seconds,
            model=cfg.speech.stt.model,
        )
    return DescribersWiring(
        comprehension=comprehension,
        media_descriptions=media_descriptions,
        sticker_reader=sticker_reader,
        transcriber=transcriber,
        vision_client=vision_client,
    )


@dataclass(frozen=True)
class SearchWiring:
    fetch_client: Any
    search_client: Any
    watch_client: Any


def search(cfg) -> SearchWiring:
    # Require search enablement and the selected backend's key. Otherwise both tools report
    # unavailable.
    search_client = search_provider(cfg)
    # `web_fetch`'s ordered backends (`[search] fetch_provider`): None means none could be
    # built, and the search client serves both verbs.
    fetch_client = fetch_provider(cfg)
    # A watched page is compared read to read, so it is read by one backend only.
    watch_client = fetch_client.first() if fetch_client else search_client
    return SearchWiring(
        fetch_client=fetch_client, search_client=search_client, watch_client=watch_client
    )


@dataclass(frozen=True)
class ImagesWiring:
    image_generator: Any
    image_refs_allowed: Any
    oauth_keepalive: Any
    preview_source: Any


def images(cfg, metrics, *, cloud_credentials: Any = None) -> ImagesWiring:
    from nora.app.composition_media import _image_gen_wiring

    # Require enablement and a refresh token. Missing either makes image creation unavailable.
    image_refs_allowed = cfg.image_gen.enabled and cfg.image_gen.allow_reference_images
    # Image custody: generated images are stored in Nora's
    # OWN blob_store (rustfs) and sent as platform attachments.
    image_generator, oauth_keepalive = _image_gen_wiring(
        cfg,
        metrics,
        cfg.credentials,
        state_dir=Path(cfg.image_gen.state_dir),
        cloud_credentials=cloud_credentials,
    )
    # Keyless previews need only enablement. Share one stateless instance and send plain links when
    # disabled.
    preview_source = None
    if cfg.preview.enabled:
        from nora.infra.preview import OpenGraphPreviewSource

        preview_source = OpenGraphPreviewSource(
            timeout_seconds=cfg.preview.timeout_seconds,
            max_bytes=cfg.preview.max_bytes,
            fetch_image=cfg.preview.image,
            image_max_bytes=cfg.preview.image_max_bytes,
        )
    return ImagesWiring(
        image_generator=image_generator,
        image_refs_allowed=image_refs_allowed,
        oauth_keepalive=oauth_keepalive,
        preview_source=preview_source,
    )


@dataclass(frozen=True)
class VideoWiring:
    video_desk: Any


def video(cfg, clock, compute_backends, compute_jobs, metrics) -> VideoWiring:
    # Require enablement and the configured MiniMax CN key. Register the backend for polling and the
    # video desk.
    video_desk: VideoDesk | None = None
    if cfg.video_gen.enabled:
        video_cfg = cfg.video_gen.minimax_cn
        video_key = cfg.credentials.get(video_cfg.api_key_env, "")
        if video_key:
            from nora.infra.video_gen import MiniMaxVideoBackend

            video_backend = MiniMaxVideoBackend(
                api_key=video_key,
                model=video_cfg.model,
                resolution=cfg.video_gen.resolution,
                duration_seconds=cfg.video_gen.duration_seconds,
                ratio=cfg.video_gen.ratio,
                metrics=metrics,
                host=video_cfg.host,
                timeout_seconds=video_cfg.timeout_seconds,
                reference_seconds=cfg.video_gen.reference_seconds,
            )
            compute_backends[VIDEO_KIND] = video_backend
            video_desk = VideoDesk(
                jobs=compute_jobs,
                backend=video_backend,
                clock=clock,
                tz=cfg.analytics.tz_name,
                max_per_room_per_day=cfg.video_gen.max_clips_per_room_per_day,
            )
        else:
            log.warning(
                "[video_gen] enabled but the variable its api_key_env names is unset; "
                "video_create is withheld",
            )
    return VideoWiring(video_desk=video_desk)


def face_finder(cfg):
    """The face recogniser service, as `[media.recognition]` names it."""
    from nora.media.adapters.face_finder import HttpFaceFinder

    return HttpFaceFinder(cfg.url, timeout_seconds=cfg.timeout_seconds)


def live_views(cfg, *, references, name_of, member_called):
    """What makes the view of one live call for its unit: `cfg` is `[media.recognition]`."""
    from nora.media.app.live_view import LiveView

    finder = face_finder(cfg)
    return lambda unit, caller: LiveView(
        unit=unit, caller=caller, finder=finder, references=references, name_of=name_of,
        member_called=member_called)


def recognition(
    cfg, engine, *, references, blobs, metrics, opted_out, sightings, rooms, social_off=None,
):
    """Naming beside social perception, and the loops that learn and that name in rooms: `cfg` is
    `[media.recognition]`."""
    from nora.media.adapters.held_items import SqlHeldItems
    from nora.media.adapters.learning_lock import LearningLock
    from nora.media.adapters.learning_process import LearnApart
    from nora.media.adapters.room_pictures import SqlRoomPictures
    from nora.media.adapters.video_frames import FfmpegFrames
    from nora.media.app.face_learning_run import LearningRun
    from nora.media.app.face_look import FaceLook
    from nora.media.app.face_naming import FaceNaming, Turns
    from nora.media.app.recognition_loop import RecognitionLoop
    from nora.media.app.room_naming import RoomNaming

    items, turns = SqlHeldItems(
        engine, opted_out=opted_out, social_off=social_off), Turns()
    look = FaceLook(
        finder=face_finder(cfg), blobs=blobs, frames=FfmpegFrames(),
    )
    naming = FaceNaming(
        look=look, items=items, references=references, sightings=sightings, metrics=metrics,
        turns=turns,
    )
    learning = LearningRun(
        look=look, items=items, references=references, sightings=sightings, naming=naming,
        learner=LearnApart(timeout_seconds=600), metrics=metrics, turns=turns,
    )
    in_rooms = RoomNaming(
        units=items.current_units, pictures=SqlRoomPictures(engine, rooms), naming=naming,
        turns=turns, metrics=metrics,
    ) if cfg.group_pictures else None
    return naming, RecognitionLoop(
        items=items, naming=naming, learning=learning, lock=LearningLock(engine),
        last_learned=references.last_learned, metrics=metrics, turns=turns, rooms=in_rooms,
    )


@dataclass(frozen=True)
class DoorUploads:
    """What the public door takes files in by, up to `max_bytes` each, what a message finds its
    files in, and what takes them for a line in its transaction."""

    files: FileUploads
    max_bytes: int
    sent: SqlFileUploads
    take: Any


def uploads(engine, *, blobs, may_send, max_bytes) -> DoorUploads:
    """The files people send in, for the door over `engine`; without `blobs` none is taken."""
    record = SqlFileUploads(engine)
    return DoorUploads(
        files=FileUploads(record=record, blobs=blobs, may_send=may_send, clean_copy=clean_copy),
        max_bytes=max_bytes,
        sent=record, take=take_files)


def portal_custody(engine, *, blobs):
    """How a file she sends in the portal is kept, for its surface; None without a store."""
    if blobs is None:
        return None
    return functools.partial(hold_sent, SqlFileUploads(engine), blobs)


def lapsed_files(engine, *, blobs) -> LapsedFiles | None:
    """The cleaning of files no message took, for the app's prune loop; None without a store."""
    if blobs is None:
        return None
    return LapsedFiles(record=SqlFileUploads(engine), blobs=blobs,
                       drop_unfinished=getattr(blobs, "drop_unfinished", None))


def gallery(
    engine, *, posts, screen, blobs, social_off, names_person, references, finder,
    told, writes=None, rooms=None, faces=None,
) -> Any:
    """The public door's gallery. Memory gives `posts`, `names_person` and `told`. None says: with
    `references` recognition is off, with `rooms` nothing of rooms is shown, and with `faces`
    nobody is named there. A small `engine` needs `writes` beside it."""
    from nora.media.adapters.face_operations import SqlFaceOperations
    from nora.media.adapters.gallery_store import SqlGallery
    from nora.media.adapters.sent_media_store import SqlSentMedia
    from nora.media.app.gallery import GalleryReads
    from nora.media.app.marks import MarkReads
    from nora.media.app.one_look import OneLook
    from nora.media.app.own_face import Gallery, OwnFaces
    from nora.media.app.whole_gallery import WholeGallery

    store = SqlGallery(engine, social_off=social_off, names_person=names_person)
    look = None if references is None or blobs is None else OneLook(finder=finder, blobs=blobs)
    reads = GalleryReads(store=store, posts=posts, screen=screen, blobs=blobs)
    whole = None if rooms is None else WholeGallery(
        posts=reads, store=SqlSentMedia(engine), authority=rooms, screen=screen, blobs=blobs,
        faces=faces)
    return Gallery(
        whole or reads,
        MarkReads(store=store, posts=posts, look=look, references=references, rooms=whole),
        OwnFaces(store=store, posts=posts, look=look, references=references, told=told,
                 rooms=whole,
                 operations=None if references is None or told is None else SqlFaceOperations(
                     writes or engine, reads=engine, references=references, told=told,
                     identity_ids=references.identity_ids)))


def room_authority(*, rooms, ids, people, line_keys, closed, primary_room, room_label) -> Any:
    """Who may see what was sent in a room: `rooms` is one person's access and `ids` every id of
    theirs, `people` who may be named, `line_keys` what a person is shown of their own direct
    lines, `closed` the messages that are closed to them in some units."""
    from nora.media.app.room_access import Authority

    return Authority(rooms=rooms, ids=ids, people=people, line_keys=line_keys, closed=closed,
                     primary_room=primary_room, room_label=room_label)


def attachments(engine, *, screen, blobs, **rooms) -> Any:
    """The reads of the files people sent, for the public door; `rooms` as `room_authority` takes
    it."""
    from nora.media.adapters.attachment_store import SqlAttachments
    from nora.media.app.attachments import AttachmentReads

    return AttachmentReads(store=SqlAttachments(engine), screen=screen, blobs=blobs,
                           authority=room_authority(**rooms))


def small_copies(engine, *, blobs, social_off, metrics, making) -> Any:
    """The loop beside Nora that has small copies made (only while `making`) and deletes them;
    None without bytes."""
    from nora.media.adapters.small_copy_maker import SmallCopyProcess
    from nora.media.adapters.small_copy_store import SqlSmallCopies
    from nora.media.app.small_copies import SmallCopies

    if blobs is None:
        return None
    return SmallCopies(
        store=SqlSmallCopies(engine, social_off=social_off), maker=SmallCopyProcess(),
        blobs=blobs, metrics=metrics, making=making)
