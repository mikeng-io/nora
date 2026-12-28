"""An eval sandbox embeds its media items by bytes read from a read-only custody.

Only `get_object` reaches custody; a revoked sha256 is never read; a missing object is
input unreachable and undecodable bytes input unusable; any other custody failure refuses
the draw; a reuse reads nothing.
Real databases, a fake llama-server and a stub S3 client; every row is synthetic.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import sqlalchemy as sa
from botocore.exceptions import ClientError
from sqlalchemy.engine import make_url

from nora.domain.media import MediaBlob
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.embedder import fingerprint
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, MEDIA_ITEM
from nora.infra.sql.embed_schedule import EMBED_MAX_ATTEMPTS
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.subject.decoder_admission import PinnedDecoders
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.environment import IsolatedServices
from nora.subject.media_custody import SandboxMediaCustody
from nora.subject.obtain import _with
from nora.subject.sandbox_index import (
    Coverage,
    GraphIndexRefusedError,
    IndexCache,
    index_sandbox,
    refuse_low_coverage,
)
from tests.infra.test_graph_search import MODEL, MODEL_ID
from tests.infra.test_graph_search import llama as graph_llama
from tests.infra.test_item_registration import _PERSON, _UNIT, _registration, _Writer
from tests.infra.test_media_item_search import _append_visual
from tests.integration.subject.test_embedder_boundary import _model_apps
from tests.integration.test_eval_sandbox_embeds import _draw, _moment, _seeded
from tests.unit.test_embedder import png_bytes

llama = graph_llama

_BUCKET = "generated-media"
_CIPHER = BlobCipher(bytes(range(32)))


class _NoSuchKey(ClientError):
    pass


class _S3:
    """`get_object` over sealed objects; any other call is recorded and refused."""

    class exceptions:  # noqa: N801 — boto3's attribute name
        NoSuchKey = _NoSuchKey

    def __init__(self, objects: dict[str, bytes], *, denied: frozenset[str] = frozenset()):
        self.sealed = {key: _CIPHER.seal(data) for key, data in objects.items()}
        self.denied = denied
        self.calls: list[tuple[str, str, str]] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append(("get_object", Bucket, Key))
        if Key in self.denied:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        if Key not in self.sealed:
            raise _NoSuchKey({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.sealed[Key])}

    def close(self) -> None:
        pass

    def __getattr__(self, name: str) -> Any:
        def refused(**kwargs: Any) -> Any:
            self.calls.append((name, str(kwargs.get("Bucket")), str(kwargs.get("Key"))))
            raise AssertionError(f"custody received {name}")

        return refused


def _custody(s3: _S3) -> SandboxMediaCustody:
    return SandboxMediaCustody(s3_client=s3, bucket=_BUCKET, cipher=_CIPHER,  # type: ignore[arg-type]
                               url="http://127.0.0.1:1")


def _images(n: int) -> dict[str, bytes]:
    data = [png_bytes((10 * i, 30, 30)) for i in range(n)]
    return {hashlib.sha256(d).hexdigest(): d for d in data}


async def _media_rows(engine: Any) -> list[tuple[Any, ...]]:
    row = GRAPH_SEARCH.c
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(
            row.embedding_model, row.embed_error, row.embed_input,
        ).where(row.table_name == "media_item")))


async def _index(url: str, source: str, embedder: str, custody: SandboxMediaCustody, **kw: Any):
    return await index_sandbox(
        url, source_url=source, revocation_authority_url=source, model_id=MODEL_ID,
        embedder_url=embedder, media_custody=custody, **kw,
    )


async def test_media_items_embed_from_custody_reading_only_their_objects(
    clean_pg_url, pg_template, llama,
):
    fake, embedder = llama
    images = _images(3)
    s3 = _S3(images)
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        for sha in images:
            await _append_visual(engine, _registration(), sha256=sha)
        built = await _index(url, clean_pg_url, embedder, _custody(s3))
        rows = await _media_rows(engine)

    assert dict(built.kinds)["media_item"] == Coverage(embedded=3, owed=0, given_up=0)
    assert rows == [(MODEL, None, "bytes")] * 3
    assert sorted(s3.calls) == sorted(("get_object", _BUCKET, sha) for sha in images)
    assert sum("multimodal_data" in item for item in fake.accepted) == 3


async def test_a_revoked_media_sha256_is_never_read_and_its_row_stays_out(
    clean_pg_url, pg_template, llama,
):
    _, embedder = llama
    images = _images(2)
    revoked, kept = images
    s3 = _S3(images)
    source = create_sql_engine(clean_pg_url)
    try:
        async with source.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
                "VALUES (:unit, :sha256, 'messages', 'generated')"
            ), {"unit": _UNIT, "sha256": revoked})
    finally:
        await source.dispose()
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        for sha in images:
            await _append_visual(engine, _registration(), sha256=sha)
        built = await _index(url, clean_pg_url, embedder, _custody(s3))

    assert s3.calls == [("get_object", _BUCKET, kept)]  # positive control: custody was read
    assert dict(built.kinds)["media_item"] == Coverage(embedded=1, owed=0, given_up=0)


async def test_a_missing_object_is_input_unreachable_not_covered_and_not_owed(
    clean_pg_url, pg_template, llama,
):
    _, embedder = llama
    images = _images(2)
    held, missing = images
    s3 = _S3({held: images[held]})
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        for sha in images:
            await _append_visual(engine, _registration(), sha256=sha)
        built = await _index(url, clean_pg_url, embedder, _custody(s3))

    assert {call[2] for call in s3.calls} == {held, missing}
    assert dict(built.kinds)["media_item"] == Coverage(
        embedded=1, owed=0, given_up=0, unreachable=1)
    assert "short of input: media_item" in built.line()


async def test_a_custody_failure_other_than_a_missing_object_refuses_the_draw(
    clean_pg_url, pg_template, llama,
):
    _, embedder = llama
    images = _images(1)
    s3 = _S3(images, denied=frozenset(images))
    cache = IndexCache()
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        await _append_visual(engine, _registration(), sha256=next(iter(images)))
        with pytest.raises(GraphIndexRefusedError, match=r"media custody at .* failed"):
            await _index(url, clean_pg_url, embedder, _custody(s3), cache=cache)
        rows = await _media_rows(engine)

    assert s3.calls == [("get_object", _BUCKET, next(iter(images)))]
    assert rows == [(None, "unavailable:media custody outage: ClientError", "bytes")]
    assert not cache._entries


async def test_a_second_draw_reuses_the_image_with_no_custody_read_or_embedder_call(
    clean_pg_url, pg_template, llama,
):
    fake, embedder = llama
    images = _images(2)
    s3 = _S3(images)
    cache = IndexCache()
    async with AsyncExitStack() as stack:
        moment = await _moment(stack, clean_pg_url, pg_template)
        engine = create_sql_engine(
            make_url(clean_pg_url).set(database=moment).render_as_string(hide_password=False))
        try:
            for sha in images:
                await _append_visual(engine, _registration(), sha256=sha)
        finally:
            await engine.dispose()
        first = await _draw(stack, clean_pg_url, moment)
        second = await _draw(stack, clean_pg_url, moment)
        a = await _index(first[0], clean_pg_url, embedder, _custody(s3), cache=cache)
        seen = (len(s3.calls), fake.calls, fake.props_calls)
        b = await _index(second[0], clean_pg_url, embedder, _custody(s3), cache=cache)
        rows = await _media_rows(second[1])

    assert dict(a.kinds)["media_item"].embedded == 2 and seen[0] == 2  # positive control
    assert b.reused and b.embedded_here == 0
    assert (len(s3.calls), fake.calls, fake.props_calls) == seen
    assert rows == [(MODEL, None, "bytes")] * 2


async def test_a_source_custody_miss_is_not_adopted_when_the_sandbox_holds_custody(
    clean_pg_url, pg_template, llama,
):
    _, embedder = llama
    images = _images(1)
    sha = next(iter(images))
    source = create_sql_engine(clean_pg_url)
    try:
        await _append_visual(source, _registration(), sha256=sha)
        async with source.begin() as conn:
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.table_name == "media_item",
            ).values(embedded_at=sa.func.cast(9_000_000_000_000, sa.BigInteger),
                     embed_attempts=2, embed_input="bytes",
                     embed_error="unavailable:media custody unavailable"))
    finally:
        await source.dispose()
    s3 = _S3(images)
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        await _append_visual(engine, _registration(), sha256=sha)
        built = await _index(url, clean_pg_url, embedder, _custody(s3))

    assert s3.calls == [("get_object", _BUCKET, sha)]
    assert dict(built.kinds)["media_item"] == Coverage(embedded=1, owed=0, given_up=0)


async def test_a_truncated_image_is_input_unusable_not_owed_or_covered(
    clean_pg_url, pg_template, llama,
):
    fake, embedder = llama
    good = _images(1)
    truncated = png_bytes((1, 2, 3), (64, 64))[:92]
    held = good | {hashlib.sha256(truncated).hexdigest(): truncated}
    s3 = _S3(held)
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        for sha in held:
            await _append_visual(engine, _registration(), sha256=sha)
        built = await _index(url, clean_pg_url, embedder, _custody(s3))
        errors = {error for _, error, _ in await _media_rows(engine)}

    assert {call[2] for call in s3.calls} == set(held)  # both were read
    assert dict(built.kinds)["media_item"] == Coverage(
        embedded=1, owed=0, given_up=0, unusable=1)
    assert None in errors and len(errors) == 2
    assert "unusable:undecodable image (OSError)" in errors
    assert "1 input unusable" in built.line()
    assert sum("multimodal_data" in item for item in fake.accepted) == 1


async def test_a_row_given_up_on_still_counts_against_coverage_beside_an_unusable_one(
    clean_pg_url, pg_template,
):
    images = _images(2)
    given_up, unusable = images
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        for sha in images:
            await _append_visual(engine, _registration(), sha256=sha)
        row = GRAPH_SEARCH.c
        async with engine.begin() as conn:
            for sha, error in ((given_up, "rejected:HTTP 400"), (unusable, "unusable:generated")):
                ids = sa.select(MEDIA_ITEM.c.graph_id).where(MEDIA_ITEM.c.sha256 == sha)
                await conn.execute(sa.update(GRAPH_SEARCH).where(row.graph_id.in_(ids)).values(
                    embed_attempts=EMBED_MAX_ATTEMPTS, embed_input="bytes", embed_error=error,
                    embedded_at=1))
        built = await index_sandbox(
            url, source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
            model_id=MODEL_ID, projection="inherit", require_vectors=False,
        )

    media = dict(built.kinds)["media_item"]
    assert media == Coverage(embedded=0, owed=0, given_up=1, unusable=1)
    with pytest.raises(GraphIndexRefusedError, match="media_item"):
        refuse_low_coverage({"media_item": media})
    refuse_low_coverage({"media_item": Coverage(embedded=1, owed=0, given_up=0, unusable=5)})


_HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _clip() -> bytes:
    """A one-second generated clip, made by real ffmpeg before any guard is open."""
    with TemporaryDirectory() as directory:
        out = Path(directory) / "clip.mp4"
        subprocess.run(  # noqa: S603 — fixed generator arguments
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
             "testsrc=size=64x64:rate=4", "-t", "1", "-pix_fmt", "yuv420p", str(out)],
            check=True)
        return out.read_bytes()


async def _append_clip(engine: Any, sha256: str) -> None:
    writer = _Writer(engine, _registration())
    message = replace(writer._message(),
                      media_blobs=(MediaBlob(sha256, "video/mp4", 8, "generated.mp4"),))
    await SqlRecordStore(engine, registration=_registration()).append(
        message=message, person_id=_PERSON)


@pytest.mark.skipif(not _HAS_FFMPEG, reason="real ffmpeg not installed here")
async def test_a_video_embeds_inside_a_guarded_draw(
    clean_pg_url, pg_template, llama, example_config,
):
    fake, embedder = llama
    clip = _clip()
    sha = hashlib.sha256(clip).hexdigest()
    s3 = _S3({sha: clip})
    cfg = example_config
    for path, value in (("memory.index.embed", True), ("memory.index.embedder_model", MODEL_ID),
                        ("memory.index.embedder_url", embedder)):
        cfg = _with(cfg, path, value)
    async with AsyncExitStack() as stack:
        url, engine = await _seeded(stack, clean_pg_url, pg_template)
        await _append_clip(engine, sha)
        env = IsolatedServices(
            database_url=url, applications=_model_apps(cfg), revocation_authority_url=clean_pg_url,
            embedder=EmbedderDependency(fingerprint(MODEL_ID), embedder))
        async with env:
            env.bind_config(cfg)
            built = await _index(url, clean_pg_url, embedder, _custody(s3),
                                 decoders=PinnedDecoders.resolve())
            denied = list(env.denied)
        rows = await _media_rows(engine)

    assert denied == []
    assert dict(built.kinds)["media_item"] == Coverage(embedded=1, owed=0, given_up=0)
    assert rows == [(MODEL, None, "bytes")]
    assert sum("multimodal_data" in item for item in fake.accepted) >= 1
