"""What an eval run takes from the deployment beside it: the source clone it reads, the
`latest-source-db` pointer each refresh writes, and the embedder URL the host reaches. The
refresh script calls `python -m evals.source set-pointer NAME` and
`python -m evals.source exclusive NAME -- COMMAND...`."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

#: The pre-versioning clone's name, used until a refresh writes the pointer.
EVAL_CLONE = "nora_eval"
#: The loopback publish the deploy host's compose file gives the database container.
_DEPLOY_DB_HOST = "127.0.0.1"
_DEPLOY_DB_PORT = 5435
STATE_DIR_ENV = "NORA_EVAL_STATE_DIR"
POINTER = "latest-source-db"
#: Short enough that `<clone>_blank_run_<run id>` stays inside Postgres's 63-byte names.
_CLONE_NAME = re.compile(r"[a-z0-9_]{1,27}_eval")
#: `os.EX_TEMPFAIL`: the database is in use, try again later.
_IN_USE = 75


def state_dir() -> Path:
    """`NORA_EVAL_STATE_DIR`, else the eval state directory beside run evidence."""
    stated = os.environ.get(STATE_DIR_ENV)
    if stated:
        return Path(stated).expanduser()
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return state / "nora" / "evals"


def _clone_name(name: str) -> str:
    if not _CLONE_NAME.fullmatch(name):
        raise ValueError(
            f"{name!r} is not an eval clone's name (at most 32 lowercase letters, digits and "
            "underscores, ending in `_eval`)")
    return name


def latest_source_db() -> str:
    """The pointer's clone, or `nora_eval` before any versioned refresh. A malformed pointer
    refuses rather than falling back, so a broken refresh never selects an old source."""
    try:
        text = (state_dir() / POINTER).read_text(encoding="utf-8")
    except FileNotFoundError:
        return EVAL_CLONE
    return _clone_name(text.strip())


def write_pointer(name: str) -> Path:
    """Point `latest-source-db` at `name` in one atomic rename, owner-only."""
    validated = _clone_name(name)
    directory = state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, staged = tempfile.mkstemp(prefix=f".{POINTER}-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(validated + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(staged, directory / POINTER)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise
    return directory / POINTER


def deploy_url(database: str, password: str = "") -> str:
    """The deploy host's URL for `database`, as every eval run on that host names it."""
    from sqlalchemy.engine import URL

    return URL.create(
        "postgresql+asyncpg", username="nora", password=password or None,
        host=_DEPLOY_DB_HOST, port=_DEPLOY_DB_PORT, database=database,
    ).render_as_string(hide_password=False)


def source_url_for(stated: str, deployment_dir: Path) -> str:
    """A stated URL, else the pointer's clone with the deployment's credentials (environment >
    `.env` > `secret.toml`; present-empty refuses). Either way the database must be a `*_eval`
    clone, so production's `nora` is never one flag away."""
    from sqlalchemy.engine import make_url

    if not stated:
        from scripts.secret_delivery import source

        try:
            password = source(deployment_dir).get("POSTGRES_PASSWORD", "")
        except (OSError, ValueError) as exc:
            raise ValueError(
                "--source-url not given and the deployment's credentials "
                f"under {deployment_dir} are unreadable ({exc}); the default "
                "source is the deploy host's clone, derived from its "
                "secret.toml/.env"
            ) from exc
        if not password:
            raise ValueError(
                "--source-url not given and the deployment's credentials "
                f"under {deployment_dir} state no POSTGRES_PASSWORD"
            )
        stated = deploy_url(latest_source_db(), password)
    name = make_url(stated).database or ""
    if not name.endswith("_eval"):
        raise ValueError(
            f"--source-url names database {name!r}, which is not a clone "
            f"(`*_eval`). The source is read to seed sandboxes and every "
            "case composes against a sandbox cloned BESIDE it; naming the "
            "deployment's own database here would put 150 cases' seeds on "
            "the same server as production with one rename between them. "
            "Make a clone: scripts/refresh_eval_clone.sh."
        )
    return stated


def resolve_embedder_url(stated: str | None, deployment_dir: Path) -> str | None:
    """The embedder URL the eval host uses: `--embedder-url`, else `NORA_EVAL_EMBEDDER_URL`
    from the environment, else from the deployment's `.env`. `None` keeps the config's own.
    Only that one key is read from `.env`; a malformed URL refuses."""
    from nora.subject.embedder_dependency import EVAL_EMBEDDER_URL_ENV, plain_upstream
    from scripts.secret_delivery import dotenv

    url = (stated or os.environ.get(EVAL_EMBEDDER_URL_ENV)
           or dotenv(deployment_dir / ".env").get(EVAL_EMBEDDER_URL_ENV))
    return plain_upstream(url) if url else None


def main(argv: list[str] | None = None) -> int:
    from nora.subject.sandbox_lock import EvalLockHeldError, source_db_lock

    parser = argparse.ArgumentParser(prog="python -m evals.source")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("set-pointer", help="point latest-source-db at a clone").add_argument("name")
    exclusive = actions.add_parser(
        "exclusive", help="run COMMAND holding the clone's source lock alone, or exit 75")
    exclusive.add_argument("name")
    exclusive.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.action == "set-pointer":
            print(write_pointer(args.name))
            return 0
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("exclusive needs a COMMAND after --")
        with source_db_lock(deploy_url(_clone_name(args.name)), exclusive=True):
            return subprocess.run(command, check=False).returncode  # noqa: S603 -- operator's
    except EvalLockHeldError as exc:
        print(f"in use: {exc}", file=sys.stderr)
        return _IN_USE
    except (OSError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
