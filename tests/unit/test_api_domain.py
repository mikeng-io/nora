"""Unit tests for Nora API domain vocabulary and operator credential checks."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from nora.domain.api import (
    CONTRACT_NAMES,
    READ_OUTCOMES,
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.people import OPERATOR_TOKEN_ENV, identify_operator, operator_token
from nora.secret import SecretError

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SCOPE = Scope(kind=ScopeKind.INSTALLATION)


def test_contract_and_outcome_vocabularies_match_design() -> None:
    assert set(CONTRACT_NAMES) == {
        "graph",
        "intake",
        "presence",
        "files",
        "management",
        "system",
        "platform",
        "sources",
        "voice",
        "music",
        "computer",
    }
    assert set(READ_OUTCOMES) == {"ok", "nothing_found", "unavailable"}
    assert [c.value for c in CallerKind] == ["operator", "person", "service", "mcp"]
    assert [s.value for s in ScopeKind] == ["installation", "self"]


def test_caller_carries_person_id_exact_to_person_kind() -> None:
    person = Caller(kind=CallerKind.PERSON, person_id="person_a", session_id="sess-1")
    assert person.person_id == "person_a"
    assert person.session_id == "sess-1"
    assert Caller(kind=CallerKind.PERSON, person_id="person_a").session_id is None
    assert Caller(kind=CallerKind.OPERATOR).person_id is None

    with pytest.raises(ValueError, match="person_id"):
        Caller(kind=CallerKind.PERSON)
    with pytest.raises(ValueError, match="person_id"):
        Caller(kind=CallerKind.PERSON, person_id="  ")
    with pytest.raises(ValueError, match="session_id"):
        Caller(kind=CallerKind.PERSON, person_id="person_a", session_id=" ")
    with pytest.raises(ValueError, match="person_id"):
        Caller(kind=CallerKind.OPERATOR, person_id="person_a")
    with pytest.raises(ValueError, match="session_id"):
        Caller(kind=CallerKind.OPERATOR, session_id="sess-1")


def test_an_mcp_caller_is_a_client_sign_in_that_names_its_kinds() -> None:
    whole = {"person_id": "person_a", "client_sign_in_id": "one", "kinds": frozenset[str]()}
    caller = Caller(CallerKind.MCP, **whole)  # type: ignore[arg-type]
    assert not caller.may_submit(ContractName.INTAKE, "message")
    assert caller.actor != Caller(CallerKind.PERSON, person_id="person_a").actor
    for change in ({"person_id": None}, {"client_sign_in_id": None, "kinds": None},
                   {"kinds": None}, {"session_id": "sess-1"}):
        with pytest.raises(ValueError):
            Caller(CallerKind.MCP, **{**whole, **change})  # type: ignore[arg-type]


def test_read_invariants_require_payload_iff_ok_and_failed_sources_for_unavailable() -> None:
    ok_read = Read(
        outcome=ReadOutcome.OK,
        payload={"id": "store"},
        observed_at=NOW,
        source="obs.health",
        scope=SCOPE,
    )
    assert ok_read.payload == {"id": "store"}

    nothing = Read(
        outcome=ReadOutcome.NOTHING_FOUND,
        payload=None,
        observed_at=NOW,
        source="obs.health",
        scope=SCOPE,
    )
    assert nothing.payload is None

    unavail = Read(
        outcome=ReadOutcome.UNAVAILABLE,
        payload=None,
        observed_at=NOW,
        source="obs.health",
        scope=SCOPE,
        failed_sources=("store",),
        complete=False,
    )
    assert unavail.failed_sources == ("store",)

    with pytest.raises(ValueError, match="payload"):
        Read(
            outcome=ReadOutcome.OK,
            payload=None,
            observed_at=NOW,
            source="obs.health",
            scope=SCOPE,
        )

    with pytest.raises(ValueError, match="payload"):
        Read(
            outcome=ReadOutcome.NOTHING_FOUND,
            payload={"id": "store"},
            observed_at=NOW,
            source="obs.health",
            scope=SCOPE,
        )

    with pytest.raises(ValueError, match="failed source"):
        Read(
            outcome=ReadOutcome.UNAVAILABLE,
            payload=None,
            observed_at=NOW,
            source="obs.health",
            scope=SCOPE,
            complete=False,
        )

    with pytest.raises(ValueError, match="timezone-aware"):
        Read(
            outcome=ReadOutcome.NOTHING_FOUND,
            payload=None,
            observed_at=datetime(2026, 12, 20, 12, 0),
            source="obs.health",
            scope=SCOPE,
        )


def test_read_request_requires_caller_and_page_requires_order() -> None:
    caller = Caller(kind=CallerKind.OPERATOR)
    req = ReadRequest(caller=caller, item_id="store")
    assert req.caller is caller
    assert req.item_id == "store"

    bad_caller: Any = None
    with pytest.raises(TypeError, match="Caller"):
        ReadRequest(caller=bad_caller)

    with pytest.raises(ValueError, match="order"):
        Page(items=(), order="  ")


def test_operator_credential_rejects_unset_wrong_and_bridge_token() -> None:
    secret = "operator-secret-val"  # noqa: S105
    assert identify_operator("Bearer ", token="") is None
    for wrong in (None, "", "Bearer bridge-secret-val", "Bearer wrong", "operator-secret-val"):
        assert identify_operator(wrong, token=secret) is None
    assert identify_operator(f"Bearer {secret}", token=secret) == Caller(
        kind=CallerKind.OPERATOR)


def test_operator_token_reads_its_own_name_and_raises_on_an_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(OPERATOR_TOKEN_ENV, raising=False)
    secrets = tmp_path / "secret.toml"
    secrets.write_text('[credentials]\nNORA_BRIDGE_TOKEN = "bridge"\n', encoding="utf-8")
    assert operator_token(secrets) == ""
    secrets.write_text(f'[credentials]\n{OPERATOR_TOKEN_ENV} = "operator"\n', encoding="utf-8")
    assert operator_token(secrets) == "operator"
    secrets.write_text("not valid toml = [", encoding="utf-8")
    with pytest.raises(SecretError):
        operator_token(secrets)


def test_operator_token_redacted_and_migrated(example_config_path: Path, tmp_path: Path) -> None:
    from nora.config import load
    from scripts.secret_delivery import NATIVE_CREDENTIALS

    assert OPERATOR_TOKEN_ENV in NATIVE_CREDENTIALS
    cfg = load(example_config_path, require_secrets=False)
    cfg._credentials = {OPERATOR_TOKEN_ENV: "synthetic-operator-token-xyz"}
    assert "synthetic-operator-token-xyz" in cfg.redaction_values()
    assert ContractName.SYSTEM.value == "system"
