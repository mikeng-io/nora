"""The first account's migration there and back, with what a used one leaves in the database."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config, run_migrations

_BEFORE = next(
    str(step.down_revision)
    for step in ScriptDirectory.from_config(alembic_config("postgresql://")).walk_revisions()
    if step.revision.endswith("_first_account"))
_CODE = sa.text(
    "INSERT INTO otp_challenge (challenge_id, person_id, purpose, platform, code_hash, issued_at, "
    "expires_at) VALUES (gen_random_uuid(), 'a-chat', :purpose, :platform, repeat('0', 64), now(), "
    "now() + interval '5 minutes')")


def test_it_goes_back_over_a_used_code_and_forward_again(before_the_drop_url: str) -> None:
    engine = create_sync_engine(before_the_drop_url)
    platforms = sa.text("SELECT platform FROM otp_challenge ORDER BY 1")
    door = sa.text("SELECT to_regclass('first_account_door') IS NOT NULL")
    with engine.begin() as conn:
        for platform in ("signal", "telegram"):
            conn.execute(_CODE, {"purpose": "adopt", "platform": platform})
    with pytest.raises(IntegrityError), engine.begin() as conn:  # sign-in codes stay where they are
        conn.execute(_CODE, {"purpose": "sign_in", "platform": "telegram"})

    command.downgrade(alembic_config(before_the_drop_url), _BEFORE)
    with engine.connect() as conn:
        assert (conn.scalars(platforms).all(), conn.scalar(door)) == (["signal"], False)
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(_CODE, {"purpose": "adopt", "platform": "telegram"})

    run_migrations(before_the_drop_url)
    with engine.connect() as conn:
        assert (conn.scalars(platforms).all(), conn.scalar(door)) == (["signal"], True)
    engine.dispose()
