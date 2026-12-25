"""`nora passkeys` for an AWS stack, run on the operator's machine: what it refuses before it
calls anything, and that it says why."""

from __future__ import annotations

from pathlib import Path

import pytest

from nora.__main__ import build_parser
from nora.app import cli
from tests.unit.s3_wire import REGION, made_up_role

GATEWAY = f"https://a1b2c3.execute-api.{REGION}.amazonaws.com"
FLAGS = {"--region": REGION, "--kratos-admin-url": f"{GATEWAY}/kratos-admin",
         "--kratos-public-url": f"{GATEWAY}/kratos-public"}
#: Nothing listens there: a command that reaches for it has got too far.
NOWHERE = "postgresql+asyncpg://nora:made-up-word@127.0.0.1:9/nora"


@pytest.fixture
def config(example_config_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (example_config_path.parent / "policy.toml").write_text(
        (Path(__file__).parents[2] / "policy.example.toml").read_text(), encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", NOWHERE)
    return example_config_path


async def _refused(config: Path, flags: dict[str, str]) -> str:
    args = build_parser().parse_args([
        "--config", str(config), "passkeys", "code", "ada", "--by", "ada",
        *(word for flag in flags.items() for word in flag)])
    with pytest.raises(cli.CliError) as refused:
        await args.func(args)
    return str(refused.value)


@pytest.mark.parametrize("left_out", sorted(FLAGS))
async def test_a_stacks_flags_are_asked_for_together(config: Path, left_out: str) -> None:
    given = {name: value for name, value in FLAGS.items() if name != left_out}
    said = await _refused(config, given)
    assert said == f"for an AWS stack, give {left_out} too"


async def test_flags_given_empty_still_mean_a_stack(config: Path) -> None:
    """As from shell variables that nobody set: the installation at home is not meant instead."""
    said = await _refused(config, dict.fromkeys(FLAGS, ""))
    assert said == f"for an AWS stack, give {' and '.join(FLAGS)} too"


async def test_the_stacks_database_is_never_taken_from_secret_toml(
    config: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL")
    (config.parent / "secret.toml").write_text(f'[credentials]\nDATABASE_URL = "{NOWHERE}"\n')
    said = await _refused(config, FLAGS)
    assert said == "set DATABASE_URL to the stack's database, as for the handover"


async def test_an_address_that_is_not_the_regions_gateway_gets_no_signed_call(
    config: Path,
) -> None:
    said = await _refused(
        config, {**FLAGS, "--kratos-admin-url": "https://elsewhere.example/kratos-admin"})
    assert "kratos_admin_url must be an API Gateway of region" in said
    assert "elsewhere.example" not in said


async def test_without_an_aws_role_it_says_that_and_nothing_about_a_part_done(
    config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    made_up_role(monkeypatch, tmp_path)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    assert await _refused(config, FLAGS) == (
        f'[identity.managed] region "{REGION}" cannot be used: '
        "AWS has no sign-in for this process: give it a role")
