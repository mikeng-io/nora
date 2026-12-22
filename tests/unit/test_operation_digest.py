"""The shared operation digest keeps every document operation's digest as it was."""

from uuid import UUID

from nora.documents.app.operations import operation_digest

SUBJECT = UUID("00000000-0000-4000-8000-000000000001")


def test_document_digests_are_unchanged_by_the_shared_digest() -> None:
    # Values taken on master before the digest moved to `nora.domain.api`.
    assert operation_digest(kind="archive", subject=SUBJECT, observed_revision=3) == (
        "a681a541d1db74b6080a37b0779700c1626e755cc238a78934bd79c4bf028330"
    )
    assert operation_digest(
        kind="restore", subject=SUBJECT, observed_revision=3, revision=1,
    ) == "ff06ab845f45b5d6e53e1c523edadefe53db8403cf8a58fb2fe309b9db319891"
