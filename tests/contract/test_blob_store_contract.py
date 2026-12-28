"""One suite, three `BlobStore`s (DEC-43, DEC-136): `put`, `get` and `delete`.

`FilesystemBlobStore` and `RustfsBlobStore` are both production, chosen by
`[media.rustfs].enabled`; `FakeBlobStore` is what the ingest tests run
against. Per CLAUDE.md a port gains no second implementation — including a
test fake — without a shared suite both pass, and the property that matters
most here is the one a lazy fake would break first: **the key is the hash of
the content.** Dedup, verifiability and the rendered `[image a3f2c1]` handle
all fall out of that single fact, and a fake handing out counters would make
all three untestable.

`RustfsBlobStore` runs against a REAL `rustfs/rustfs` container (the same
image `docker-compose.yml` deploys), not a mock or a MinIO stand-in — the
same "make the fake behave like the real server" posture `tests/conftest.py`
already takes for Postgres. `rustfs_client` (`tests/conftest.py`) starts that
container lazily, on the first test that asks for it, exactly like `pg_url`.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import pytest

from nora.app.file_store import files_client
from nora.config import RustfsBlobConfig, load
from nora.domain.blobs import HEAD_BYTES, PIECE_BYTES, BlobBrokenError, CheckedBlobs
from nora.domain.ports import BlobStore
from nora.infra.blobs import FilesystemBlobStore, RustfsBlobStore
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.blobs.rustfs import PART_BYTES
from nora.testing import FakeBlobStore
from tests.builders import copy_example_config, override_config
from tests.conftest import RUSTFS_TEST_PASSWORD, RUSTFS_TEST_USER
from tests.unit.bedrock_wire import made_up_sign_in

PAYLOAD = b"\x89PNG\r\n\x1a\n not really a png"


class Clock:
    """Real time plus an offset a test moves: what `delete` measures idle
    time against, in every store. A put is still stamped when it happens
    (a file's mtime, an object's server-side `LastModified`)."""

    def __init__(self) -> None:
        self.offset = 0.0

    def advance(self, seconds: float) -> None:
        self.offset += seconds

    def seconds(self) -> float:
        return time.time() + self.offset

    def now(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self.offset)


@pytest.fixture
def clock() -> Clock:
    return Clock()


#: A name with a dot is addressed in the path, which the server reads without a domain of its own.
_ROLE_BUCKET = "contract.by.role"


@pytest.fixture(scope="module")
def rustfs_by_role(rustfs_client: Any, tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The client `region` makes, its finished requests carried to the real server: AWS's address,
    the signature over it and the TLS form of the body are what that server is given."""
    tmp_path = tmp_path_factory.mktemp("by-role")
    cfg = override_config(load(copy_example_config(tmp_path), require_secrets=False), {
        "media.rustfs": RustfsBlobConfig(
            enabled=True, region="us-east-1", bucket=_ROLE_BUCKET)})
    with pytest.MonkeyPatch.context() as env:
        made_up_sign_in(env, tmp_path)
        env.setenv("AWS_ACCESS_KEY_ID", RUSTFS_TEST_USER)
        env.setenv("AWS_SECRET_ACCESS_KEY", RUSTFS_TEST_PASSWORD)
        client = files_client(cfg)

    def _carry(request: Any, **_: Any) -> None:
        address = urlsplit(request.url)
        assert (address.scheme, address.hostname) == ("https", "s3.us-east-1.amazonaws.com")
        request.headers["Host"] = address.netloc  # what the signature covers
        request.url = request.url.replace(
            f"https://{address.netloc}", rustfs_client.meta.endpoint_url, 1)

    client.meta.events.register("before-send.s3", _carry)
    yield client
    client.close()


def _rustfs(request: pytest.FixtureRequest, clock: Clock) -> RustfsBlobStore:
    """The real server, by the client `request.param` names; no other run starts a container."""
    by_role = request.param == "rustfs-by-role"
    store = RustfsBlobStore(
        s3_client=request.getfixturevalue("rustfs_by_role" if by_role else "rustfs_client"),
        bucket=_ROLE_BUCKET if by_role else "contract-test",
        cipher=BlobCipher(bytes(range(32))), clock=clock.now,
    )
    store.ensure_bucket()
    return store


@pytest.fixture(params=["filesystem", "fake", "rustfs", "rustfs-by-role"])
def store(request, tmp_path, clock) -> BlobStore:
    if request.param == "filesystem":
        # The production store encrypts at rest (DEC-47), so the contract fixture
        # gives it a key. Every port behaviour below — put returns the PLAINTEXT
        # hash, get round-trips, dedup, empty-vs-absent — must hold THROUGH the
        # encryption, which is exactly why these run against the encrypting store
        # and not a plaintext variant. The at-rest-ciphertext property itself is
        # FilesystemBlobStore-specific and lives in tests/unit/test_media_encryption.py,
        # the same split test_media_source_contract.py draws for its Signal-only wire shapes.
        return FilesystemBlobStore(
            tmp_path / "media", cipher=BlobCipher(bytes(range(32))), clock=clock.seconds,
        )
    if request.param != "fake":
        return _rustfs(request, clock)
    return FakeBlobStore(clock=clock.seconds)


async def test_put_returns_the_sha256_of_the_content(store):
    """Not "a key" — THE hash. A retrieval can verify a blob against the row
    that names it only because this is true of both implementations."""
    assert await store.put(data=PAYLOAD) == hashlib.sha256(PAYLOAD).hexdigest()


async def test_get_returns_exactly_what_was_put(store):
    key = await store.put(data=PAYLOAD)
    assert await store.get(key=key) == PAYLOAD


async def test_the_same_bytes_store_once(store):
    """The meme forwarded five times. Same key, and the second put must not
    corrupt or duplicate the first."""
    first = await store.put(data=PAYLOAD)
    second = await store.put(data=PAYLOAD)
    assert first == second
    assert await store.get(key=first) == PAYLOAD


async def test_different_bytes_get_different_keys(store):
    assert await store.put(data=b"a") != await store.put(data=b"b")


async def test_get_of_an_unheld_key_is_none_not_an_error(store):
    """None means ABSENT — the honest answer for a blob the operator's
    retention has already swept. It is a `bytes | None`, not a raise, because
    absence is the expected steady state once retention exists."""
    absent = hashlib.sha256(b"never stored").hexdigest()
    assert await store.get(key=absent) is None


@pytest.mark.parametrize("store", ["filesystem", "rustfs"], indirect=True)
async def test_a_store_says_whether_it_has_a_file(store):
    assert not await store.has(key=hashlib.sha256(b"never stored").hexdigest())
    assert await store.has(key=await store.put(data=b"has it"))


async def test_asking_a_folder_whether_it_has_a_file_recovers_nothing(tmp_path):
    aside = tmp_path / "ab" / f".{'c' * 62}.1.deleting"
    aside.parent.mkdir()
    aside.write_bytes(b"x")
    store = FilesystemBlobStore(tmp_path, cipher=BlobCipher(bytes(range(32))))
    assert not await store.has(key="ab" + "c" * 62)
    assert aside.exists()


async def test_empty_bytes_are_storable_and_are_not_absence(store):
    """A zero-byte attachment is a real thing that arrives. `get` returning
    `b""` must stay distinguishable from `get` returning None, or the store
    reproduces the `peer_card` ambiguity in a new place."""
    key = await store.put(data=b"")
    got = await store.get(key=key)
    assert got == b""
    assert got is not None


async def test_a_key_that_is_not_a_sha256_is_refused_not_resolved(store):
    """`get` is the half a retrieval tool would expose to a MODEL-supplied
    argument, and a key is a path segment. Both implementations refuse rather
    than filter, so traversal is structurally impossible."""
    for bad in ("../../etc/passwd", "", "ZZ" * 32, "abc"):
        with pytest.raises(ValueError):
            await store.get(key=bad)


async def test_delete_drops_idle_bytes_and_says_what_it_did(store, clock):
    """A story frame's bytes go at their bound (cognition-loop/observation.md §5). After
    `deleted`, `get` is None; a second `delete` answers `absent`, so a
    deletion retried after a restart is safe and says the bytes are gone."""
    key = await store.put(data=PAYLOAD)
    other = await store.put(data=b"kept")
    clock.advance(_GAP)   # idle: past any store's stamp resolution
    assert await store.delete(key=key, idle_seconds=0) == "deleted"
    assert await store.get(key=key) is None
    assert await store.delete(key=key, idle_seconds=0) == "absent"
    assert await store.get(key=other) == b"kept"


async def test_bytes_put_within_the_idle_window_are_kept(store):
    key = await store.put(data=PAYLOAD)
    assert await store.delete(key=key, idle_seconds=3600) == "kept"
    assert await store.get(key=key) == PAYLOAD


#: The idle window the re-put test uses, and the real gap between its two
#: puts: both well above an object's `LastModified` resolution (whole
#: seconds), and the gap past the window plus that resolution, so the first
#: put's stamp alone is out of the window whichever second it fell in.
_WINDOW = 2.0
_GAP = 3.5


async def test_putting_held_bytes_again_counts_as_a_put(store, clock):
    """The race a deletion must not win: a writer stores bytes the store
    already holds, and has not yet written the row naming them. Its `put`
    must make the bytes recent, or a deletion in that gap takes them.

    The gap between the puts is real time: a store stamps a put when it
    happens (rustfs on its own clock), so only a later put can show a later
    stamp. The control moves the clock instead of sleeping again."""
    key = await store.put(data=PAYLOAD)
    await asyncio.sleep(_GAP)
    assert await store.put(data=PAYLOAD) == key
    assert await store.delete(key=key, idle_seconds=_WINDOW) == "kept"
    clock.advance(_GAP)
    assert await store.delete(key=key, idle_seconds=_WINDOW) == "deleted", "the control"


async def test_delete_refuses_a_key_that_is_not_a_sha256(store):
    for bad in ("../../etc/passwd", "", "ZZ" * 32, "abc"):
        with pytest.raises(ValueError):
            await store.delete(key=bad, idle_seconds=0)


@pytest.fixture(params=["fake", "rustfs", "rustfs-by-role"])
def opening(request, clock) -> CheckedBlobs:
    """The two stores a file is opened from to be sent; a folder store is never one."""
    if request.param == "fake":
        return FakeBlobStore(clock=clock.seconds)
    return _rustfs(request, clock)


@pytest.mark.parametrize("size", [0, 5, PIECE_BYTES, PIECE_BYTES + 1, 2 * PIECE_BYTES + 9])
async def test_an_opened_file_gives_the_bytes_that_were_put(opening, size):
    data = hashlib.shake_256(b"file").digest(size)
    key = await opening.put(data=data)

    for _ in range(2):  # the second time it was checked before
        blob = await opening.open(key=key)
        assert (blob.sha256, blob.size, blob.head) == (key, size, data[:HEAD_BYTES])
        inside = (min(3, size), min(PIECE_BYTES + 1, size))
        for start, stop in ((0, size), (size // 2, size), inside):
            pieces = [piece async for piece in blob.pieces(start, stop)]
            assert b"".join(pieces) == data[start:stop]
            assert all(0 < len(piece) <= PIECE_BYTES for piece in pieces)


async def test_a_file_that_is_not_held_or_was_deleted_is_not_opened(opening, clock):
    assert await opening.open(key=hashlib.sha256(b"never stored").hexdigest()) is None
    with pytest.raises(ValueError):
        await opening.open(key="../../etc/passwd")
    key = await opening.put(data=bytes(PIECE_BYTES + 1))
    assert await opening.open(key=key) is not None
    clock.advance(_GAP)
    assert await opening.delete(key=key, idle_seconds=0) == "deleted"
    assert await opening.open(key=key) is None


async def _in_pieces(data: bytes, *, then: Exception | None = None) -> Any:
    for at in range(0, len(data), PIECE_BYTES):
        yield data[at:at + PIECE_BYTES]
    if then is not None:
        raise then


@pytest.mark.parametrize("size", [0, 5, PIECE_BYTES + 1, PART_BYTES - 28, 2 * PART_BYTES + 9])
async def test_a_file_that_comes_in_pieces_is_held_as_one_that_was_put(opening, size):
    data = hashlib.shake_256(b"coming").digest(size)
    key = hashlib.sha256(data).hexdigest()
    assert await opening.take(sha256=key, pieces=_in_pieces(data)) == size
    assert await opening.get(key=key) == data
    assert await opening.put(data=data) == key
    assert await opening.take(sha256=key, pieces=_in_pieces(data)) == size
    assert await opening.get(key=key) == data


@pytest.mark.parametrize("size", [5, PART_BYTES + PIECE_BYTES])
async def test_a_file_cut_short_or_other_than_promised_is_not_held(opening, size):
    data = hashlib.shake_256(b"cut").digest(size)
    key = hashlib.sha256(data).hexdigest()
    with pytest.raises(ConnectionResetError):
        await opening.take(sha256=key, pieces=_in_pieces(data, then=ConnectionResetError()))
    with pytest.raises(BlobBrokenError):
        await opening.take(sha256=key, pieces=_in_pieces(data[:-1]))
    assert await opening.get(key=key) is None
    if isinstance(opening, RustfsBlobStore):  # nor are its parts left behind
        assert await opening.drop_unfinished(-60) == 0


async def test_parts_a_stopped_process_left_are_dropped_once_they_are_old(rustfs_client, clock):
    store = RustfsBlobStore(s3_client=rustfs_client, bucket="contract-parts",
                            cipher=BlobCipher(bytes(range(32))), clock=clock.now)
    store.ensure_bucket()
    rustfs_client.create_multipart_upload(Bucket="contract-parts", Key="a" * 64)
    assert await store.drop_unfinished(3_600) == 0
    clock.advance(7_200)
    assert await store.drop_unfinished(3_600) == 1
    assert await store.drop_unfinished(3_600) == 0
