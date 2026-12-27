"""What keeps an outside credential sealed: it opens in its own place with its own master key and
nowhere else, the public half opens nothing, and a value never shows itself."""

from __future__ import annotations

import copy
import json
import os
import pickle
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from nora.domain.credentials import (
    CredentialPlace,
    LockedKey,
    MasterKeyError,
    SealBrokenError,
    SealedCredential,
    SecretValue,
)
from nora.infra.credentials import (
    FileLockingKey,
    FileMasterKey,
    make_master_key,
    open_sealed,
    relock,
    seal,
)

VALUE = "planted-token-7f3a91"
PLACE = CredentialPlace("nora", "telegram", "bot-token", "operation-1")


def _keys(directory: Path, name: str = "master") -> tuple[Path, Path]:
    paths = directory / f"{name}.pem", directory / f"{name}.pub.pem"
    make_master_key(*paths)
    return paths


@pytest.fixture
def master(tmp_path: Path) -> FileMasterKey:
    return FileMasterKey.read(_keys(tmp_path)[0])


async def test_what_the_public_half_sealed_opens_with_the_master_key(tmp_path: Path) -> None:
    private, public = _keys(tmp_path)
    sealed = seal(SecretValue(VALUE), PLACE, FileLockingKey.read(public))
    assert VALUE.encode() not in sealed.sealed_value + sealed.key.sealed_data_key
    assert (await open_sealed(sealed, PLACE, FileMasterKey.read(private))).reveal() == VALUE


@pytest.mark.parametrize("moved", [
    {"instance": "mira"}, {"service": "discord"}, {"name": "app-key"},
    {"version": "operation-2"}, {"service": "telegram\",\"bot-token", "name": "x"},
])
async def test_it_opens_in_no_other_place(master: FileMasterKey, moved: dict[str, str]) -> None:
    sealed = seal(SecretValue(VALUE), PLACE, master.public_half)
    elsewhere = replace(PLACE, **moved)
    with pytest.raises(SealBrokenError):
        await open_sealed(sealed, elsewhere, master)
    # The value alone is bound too, so a key service that binds nothing still holds it in place.
    data_key = await master.unlock_data_key(sealed.key.sealed_data_key, PLACE.bound())
    rebound = LockedKey("x", master.public_half.lock_data_key(data_key, elsewhere.bound()))
    with pytest.raises(SealBrokenError):
        await open_sealed(SealedCredential(sealed.sealed_value, rebound), elsewhere, master)


@pytest.mark.parametrize("at", [0, 12, -1])
@pytest.mark.parametrize("part", ["value", "key"])
async def test_a_changed_byte_does_not_open(master: FileMasterKey, part: str, at: int) -> None:
    sealed = seal(SecretValue(VALUE), PLACE, master.public_half)
    raw = bytearray(sealed.sealed_value if part == "value" else sealed.key.sealed_data_key)
    raw[at] ^= 1
    changed = (replace(sealed, sealed_value=bytes(raw)) if part == "value"
               else replace(sealed, key=LockedKey(sealed.key.master_key_id, bytes(raw))))
    with pytest.raises(SealBrokenError):
        await open_sealed(changed, PLACE, master)


async def test_a_wrong_master_key_opens_nothing(master: FileMasterKey, tmp_path: Path) -> None:
    other = FileMasterKey.read(_keys(tmp_path, "other")[0])
    assert other.public_half.id != master.public_half.id
    with pytest.raises(SealBrokenError):
        await open_sealed(seal(SecretValue(VALUE), PLACE, master.public_half), PLACE, other)


@pytest.mark.parametrize("data_key", [b"short", b"\0" * 32])
async def test_a_hostile_sealer_gets_the_same_refusal(
    master: FileMasterKey, data_key: bytes,
) -> None:
    public = master.public_half
    locked = LockedKey(public.id, public.lock_data_key(data_key, PLACE.bound()))
    with pytest.raises(SealBrokenError):
        await open_sealed(SealedCredential(b"", locked), PLACE, master)


async def test_a_value_under_a_shorter_key_than_ours_does_not_open(master: FileMasterKey) -> None:
    public, short, nonce = master.public_half, b"k" * 16, b"n" * 12
    sealed = SealedCredential(
        nonce + AESGCM(short).encrypt(nonce, VALUE.encode(), PLACE.bound()),
        LockedKey(public.id, public.lock_data_key(short, PLACE.bound())))
    with pytest.raises(SealBrokenError):
        await open_sealed(sealed, PLACE, master)


async def test_locking_anew_leaves_the_value_as_it_was_and_ends_the_old_key(
    master: FileMasterKey, tmp_path: Path,
) -> None:
    new = FileMasterKey.read(_keys(tmp_path, "new")[0])
    sealed = seal(SecretValue(VALUE), PLACE, master.public_half)
    again = replace(sealed, key=await relock(sealed.key, PLACE, old=master, new=new.public_half))
    assert (await open_sealed(again, PLACE, new)).reveal() == VALUE
    with pytest.raises(SealBrokenError):
        await open_sealed(again, PLACE, master)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o644])
def test_a_master_key_that_others_may_touch_is_refused(tmp_path: Path, mode: int) -> None:
    private, _ = _keys(tmp_path)
    FileMasterKey.read(private)
    private.chmod(mode)
    with pytest.raises(MasterKeyError, match="0600"):
        FileMasterKey.read(private)


def test_a_missing_or_unfit_key_file_is_refused_without_its_content(tmp_path: Path) -> None:
    private, public = _keys(tmp_path)
    other_kind = tmp_path / "p256.pem"
    other_kind.touch(0o600)
    other_kind.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    unreadable = tmp_path / "text.pem"
    unreadable.touch(0o600)
    unreadable.write_text(VALUE)
    for path in (tmp_path / "none", other_kind, unreadable, public):
        if path == public:
            path.chmod(0o600)
        with pytest.raises(MasterKeyError) as refused:
            FileMasterKey.read(path)
        assert VALUE not in str(refused.value)
    # The door cannot be handed the master key by mistake: it takes a public half only.
    with pytest.raises(MasterKeyError):
        FileLockingKey.read(private)


def test_making_a_key_never_replaces_one(tmp_path: Path) -> None:
    private, public = _keys(tmp_path)
    before = private.read_bytes()
    assert private.stat().st_mode & 0o777 == 0o600
    for paths in ((private, tmp_path / "new.pub"), (tmp_path / "new", public)):
        with pytest.raises(FileExistsError):
            make_master_key(*paths)
    assert private.read_bytes() == before and not (tmp_path / "new").exists()


def test_the_public_half_is_readable_whatever_the_umask(tmp_path: Path) -> None:
    before = os.umask(0o077)
    try:
        private, public = _keys(tmp_path)
    finally:
        os.umask(before)
    assert (private.stat().st_mode & 0o777, public.stat().st_mode & 0o777) == (0o600, 0o644)


def test_a_value_never_shows_itself() -> None:
    value = SecretValue(VALUE)
    assert value.reveal() == VALUE
    for shown in (repr(value), str(value), f"{value}", f"{value!r:>40}", repr({"token": value})):
        assert VALUE not in shown
    for leave in (pickle.dumps, copy.copy, copy.deepcopy, json.dumps):
        with pytest.raises(TypeError) as refused:
            leave(value)
        assert VALUE not in str(refused.value)


def test_a_value_that_is_no_text_is_refused_without_being_quoted() -> None:
    for unfit in ("", VALUE + "\ud800"):
        with pytest.raises(ValueError, match="empty or is not text") as refused:
            SecretValue(unfit)
        assert VALUE not in repr(refused.value)
        assert refused.value.__context__ is None
