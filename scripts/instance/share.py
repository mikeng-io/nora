"""Open the shared servers to a second agent, once, and close the first one's own door behind it.

An installation with one agent never gets here. Before, its processes log in as PostgreSQL's
superuser and the object store's root, which could read any other agent. After, each has a login of
its own, and its schema an owner who is no superuser and whom no process uses. `undo` puts all of
it back."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from . import files, model, queue
from .docker import StepError, docker, inspect, named, server
from .objects import Objects
from .postgres import PER_AGENT, PROCESSES, Postgres, checked_with, new_password, quoted
from .record import FOLDER, Installation, RefusedError, write_private
from .release import delivery, nora_at_database

OWNER = "nora_owner"
_BEGIN = "# --- made by `nora instance`: the first agent's own logins ---"
_END = "# --- end ---"
#: Room for the first agent and two more, so that the next one interrupts nobody.
CONNECTIONS = 3 * PER_AGENT
#: What logs in at PostgreSQL. The computer and the operator's tools have addresses of their own.
_PROCESSES = {"nora": "MAIN", "public-door": "DOOR", "presence": "PRESENCE",
              "analytics": "ANALYTICS", "signal-bridge": "SIGNAL_BRIDGE",
              "discord-bridge": "DISCORD_BRIDGE", "whatsapp-bridge": "WHATSAPP_BRIDGE",
              "instagram-bridge": "INSTAGRAM_BRIDGE"}
#: Everything in `public` that has an owner of its own and belongs to no extension.
_OWNED = """
SELECT format('ALTER %s %s OWNER TO {to}', kind, name) FROM (
    SELECT CASE relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
                        WHEN 'm' THEN 'MATERIALIZED VIEW' ELSE 'TABLE' END AS kind,
           oid::regclass::text AS name, 'pg_class'::regclass AS class, oid, relowner AS owner
      FROM pg_class c
     WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p','S','v','m')
       -- One made for a column goes with its table.
       AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a','i')
                          AND d.classid = 'pg_class'::regclass AND c.relkind = 'S')
    UNION ALL
    SELECT CASE prokind WHEN 'p' THEN 'PROCEDURE' WHEN 'a' THEN 'AGGREGATE' ELSE 'FUNCTION' END,
           oid::regprocedure::text, 'pg_proc'::regclass, oid, proowner
      FROM pg_proc WHERE pronamespace = 'public'::regnamespace
    UNION ALL
    SELECT 'TYPE', oid::regtype::text, 'pg_type'::regclass, oid, typowner
      FROM pg_type t WHERE typnamespace = 'public'::regnamespace AND typtype IN ('e','d')
) made
WHERE owner <> to_regrole('{to}') AND NOT EXISTS (
    SELECT 1 FROM pg_depend d
     WHERE d.classid = made.class AND d.objid = made.oid AND d.deptype = 'e')
\\gexec
"""


def note(home: Installation) -> Path:
    return home.root / FOLDER / ".shared.json"


def shared(home: Installation) -> bool:
    """Whether the first agent has been closed and the servers opened, wholly."""
    return note(home).exists() and json.loads(note(home).read_text()).get("done") is True


def plan(home: Installation) -> str:
    """What the first added agent changes for the one that runs, in words to say yes to."""
    where = "deploys the release anew" if home.manifest else "starts its processes anew"
    return f"""\
This is the first agent added here, so the one that runs is changed once:

  it stops     PostgreSQL and Redis start anew, and then every process of the first agent.
               Nobody is answered for about two minutes; what is written meanwhile waits.
  it changes   PostgreSQL allows {CONNECTIONS} connections. The first agent's processes get logins
               of their own at PostgreSQL and the object store, for with today's they could
               read the new agent. Its schema gets an owner of its own, and from now on a release
               migrates as a step of its own. The lines are added to {home.root / '.env'}.
  how          it tries the new logins and starts first, stops only then, and {where}.
               If the first agent does not come back well, all of it is put back.
  back again   `nora instance alone`, once no added agent is left.
"""


def share(home: Installation, release: Any, restart: Callable[[], None]) -> None:
    """Do it, or put all of it back. `restart` replaces the first agent's processes."""
    server_, objects = Postgres(home), Objects(home)
    if "NORA_FILES_USER" not in json.dumps(release.model):
        raise RefusedError("this release cannot give the first agent a login of its own at the "
                           "object store: bring the installation to a newer one first")
    if note(home).exists():  # stopped half way: what was before is in the note
        before = json.loads(note(home).read_text())
    else:
        before = {"logins": _made_by_hand(home, server_), "done": False, "connections": server_.run(
            "SELECT setting FROM pg_settings WHERE name = 'max_connections' AND "
            "source = 'configuration file' AND sourcefile LIKE '%auto.conf'").strip()}
    write_private(note(home), json.dumps(before))
    try:
        lines = _prepare(home, release, server_, objects, before)
        _try_settings(home, server_, lines)
        start = _try_redis(home, release)
    except BaseException as exc:
        try:
            _put_back(home, server_, objects, before)
            note(home).unlink()
        except Exception as second:  # noqa: BLE001 -- the first fault is what has to be told
            raise StepError(f"{exc}. What was prepared could not be taken away ({second}): `nora "
                            "instance alone` does it") from exc
        raise
    try:
        _restart_servers(home, server_, start)
        _write_lines(home, lines)
        restart()
        well(home)
        _closed(home)
    except BaseException as exc:
        try:
            undo(home, release, restart)
        except Exception as second:  # noqa: BLE001 -- both are told
            raise StepError(f"{exc}. PUTTING IT BACK FAILED TOO ({second}): run `nora instance "
                            "alone` again") from exc
        raise StepError(f"{exc}. The first agent is as it was before") from exc
    write_private(note(home), json.dumps({**before, "done": True}))


def _made_by_hand(home: Installation, postgres: Postgres) -> bool:
    """Whether the operator made the first agent's logins already. Those stay."""
    if postgres.run("SELECT count(*) FROM pg_roles WHERE rolname = 'nora_main'").strip() == "0":
        return False
    kept = {**first_environment(home), **delivery.dotenv(home.root / ".env")}
    for process in _PROCESSES.values():
        login, password = login_of(kept.get(f"NORA_{process}_DATABASE_URL", ""))
        if login != f"nora_{process.lower()}" or not postgres.opens(login, password, "nora"):
            raise RefusedError(
                f"PostgreSQL has logins for the first agent's processes, and NORA_{process}"
                "_DATABASE_URL is not one that opens. Make them anew with `nora auth "
                "database-logins --renew` and put every line it prints where your credentials are")
    return True


def login_of(address: str) -> tuple[str, str]:
    """The login and the password in a database's address."""
    parsed = urlsplit(address)
    return unquote(parsed.username or ""), unquote(parsed.password or "")


def _give_schema(postgres: Postgres, owner: str, schema_owner: str) -> None:
    """Every table is locked for a moment, so a long read of a running process is waited for."""
    for left in range(5, -1, -1):
        try:
            postgres.run(f"SET lock_timeout = '5s'; BEGIN; {_OWNED.format(to=owner)} "
                         f"ALTER SCHEMA public OWNER TO {schema_owner}; COMMIT;", database="nora",
                         step="give the schema its owner")
        except StepError:
            if not left:
                raise
            time.sleep(2)
        else:
            return


def _prepare(home: Installation, release: Any, postgres: Postgres, objects: Objects,
             before: dict[str, Any]) -> dict[str, str]:
    """Make and try all the first agent is given. What runs notices nothing of it."""
    config = home.root / "config.toml"
    bucket = files.toml(config).get("media", {}).get("rustfs", {}).get("bucket", "nora-media")
    owner, asked_with = new_password(), new_password()
    postgres.close_all()
    postgres.run(f"""
        SELECT 'CREATE ROLE {OWNER}' WHERE to_regrole('{OWNER}') IS NULL \\gexec
        ALTER ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEDB CREATEROLE NOREPLICATION NOBYPASSRLS
            PASSWORD '{checked_with(owner)}';
        GRANT CONNECT, CREATE ON DATABASE nora TO {OWNER};
    """, database="nora", step="make the schema's owner")
    _give_schema(postgres, OWNER, OWNER)
    lines: dict[str, str] = {}
    if before["logins"]:  # what later migrations make is theirs to use too, under the new owner
        postgres.run(f"""
            ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER} IN SCHEMA public
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nora_process;
            ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER} IN SCHEMA public
                GRANT USAGE, SELECT ON SEQUENCES TO nora_process;
        """, database="nora", step="keep the logins that are there")
    else:
        lines = process_logins(
            home, release.image, postgres.address("nora"), network=f"{home.project}_nora",
            config=config)
    lines["NORA_OWNER_DATABASE_URL"] = (
        f"postgresql+asyncpg://{OWNER}:{owner}@db:5432/nora")
    if files.toml(config).get("media", {}).get("rustfs", {}).get("enabled"):
        objects.make(bucket, bucket, asked_with)
        lines |= {"NORA_FILES_USER": bucket, "NORA_FILES_PASSWORD": asked_with}
        if not objects.opens(bucket, asked_with, bucket):
            raise StepError("the first agent's new user of the object store cannot open its bucket")
    for name, address in lines.items():
        if name.endswith("_DATABASE_URL"):
            login, password = login_of(address)
            if not postgres.opens(login, password, "nora"):
                raise StepError(f"the new login {login} does not open its own database")
    return lines


def _try_settings(home: Installation, postgres: Postgres, lines: dict[str, str]) -> None:
    """See in the resolved model that no process would still be PostgreSQL's superuser."""
    resolved = json.loads(docker(
        *first_compose(home), "config", "--format", "json", step="read the first agent's settings",
        log=home.control / "failed", env={**first_environment(home), **lines}))
    superuser = postgres.superuser
    for name in set(_PROCESSES) & set(resolved["services"]):
        address = (resolved["services"][name].get("environment") or {}).get("DATABASE_URL")
        if address and login_of(address)[0] == superuser:
            raise RefusedError(f"{name} of the first agent would still be PostgreSQL's superuser: "
                               "its address comes from a file of yours. Take DATABASE_URL out")


def process_logins(
    home: Installation, image: str, address: str, *, network: str, config: Path,
) -> dict[str, str]:
    """A login for each process, made by the release's own command, and the address of each."""
    said = nora_at_database(image, address, "auth", "database-logins", "--renew", network=network,
                            config=config, step="make the logins", log=home.control / "failed")
    return {name: value.strip('"') for name, value in (
        line.split(" = ", 1) for line in said.splitlines() if " = " in line)}


def _try_redis(home: Installation, release: Any) -> dict[str, Any]:
    """Start Redis as it would be started, beside the one that runs and with nothing in it."""
    queue.write_gather(home)
    redis = release.model["services"]["redis"]
    [runs] = inspect("container", queue.Queue(home).container)
    if runs["Config"]["Image"] != redis["image"]:
        raise RefusedError("Redis here is not the one of this release: bring it up to date first")
    part = queue.shared_part(home, redis)
    start = part["services"]["redis"]["entrypoint"]
    passwords = {f"NORA_REDIS_{role.upper()}_PASSWORD": new_password() for role in queue.ROLES}
    name = f"{home.project}-redis-tried"
    if name in named("container"):  # left by a run that was killed
        docker("rm", "-fv", name, step="end the tried Redis")
    tried = docker(
        "run", "-d", "--rm", "--name", name, "--network", "none", "--tmpfs", "/run/acl", "-v",
        f"{queue.users_folder(home)}:/agents:ro",
        *(word for name in passwords for word in ("-e", name)), "--entrypoint", start[0],
        redis["image"], start[1], start[2].replace("$$", "$"), env=passwords,
        step="try the new start of Redis").strip()
    try:
        for _ in range(20):
            time.sleep(0.5)
            said = docker("exec", tried, "sh", "-c", "sh /agents/gather again 2>&1 || true",
                          step="ask the tried Redis").strip()
            if said == "OK":
                return part
        raise StepError("Redis does not start in the new way")
    finally:
        docker("rm", "-fv", tried, step="end the tried Redis")


def _restart_servers(home: Installation, postgres: Postgres, part: dict[str, Any]) -> None:
    allowed = int(postgres.run("SELECT current_setting('max_connections')"))
    if allowed < CONNECTIONS:
        postgres.run(f"ALTER SYSTEM SET max_connections = {CONNECTIONS}")
        _restart_postgres(postgres)
    _recreate_redis(home, part)


def more_connections(home: Installation) -> None:
    """Room for one more agent, which restarts PostgreSQL for all."""
    postgres = Postgres(home)
    allowed = int(postgres.run("SELECT current_setting('max_connections')"))
    postgres.run(f"ALTER SYSTEM SET max_connections = {allowed + PER_AGENT}")
    _restart_postgres(postgres)


def _restart_postgres(postgres: Postgres) -> None:
    docker("restart", "-t", "60", postgres.container, step="restart PostgreSQL")
    for _ in range(60):
        try:
            postgres.run("SELECT 1")
        except StepError:
            time.sleep(1)
        else:
            return
    raise StepError("PostgreSQL does not come back")


def keep_open(home: Installation, release: Any) -> None:
    """Somebody who made Redis anew by hand made it as the release has it, without the others."""
    if not queue.Queue(home).shared():
        _recreate_redis(home, _try_redis(home, release))
        for agent in home.agents():
            if agent.wanted == "up" and agent.step == "up":
                model.make_networks(agent)


def _recreate_redis(home: Installation, part: dict[str, Any] | None) -> None:
    """Replace Redis; its data is in its volume, and a bridge keeps what it cannot hand over."""
    prefix = first_compose(home)
    if part is not None:
        path = home.root / FOLDER / ".redis" / "compose.json"
        write_private(path, json.dumps(part))
        prefix += ["-f", str(path)]
    kept = networks_of(home, "redis")
    docker(*prefix, "up", "-d", "--no-deps", "--no-build", "--pull", "never", "redis",
           step="start Redis anew", log=home.control / "failed", env=first_environment(home))
    for name in kept - networks_of(home, "redis"):
        docker("network", "connect", "--alias", "redis", name,
               server(home.project, "redis") or "redis", step="join redis")
    for _ in range(60):
        try:
            if part is None or queue.Queue(home).shared():
                return
        except (StepError, RefusedError):
            pass
        time.sleep(1)
    raise StepError("Redis does not come back")


def networks_of(home: Installation, service: str) -> set[str]:
    found = server(home.project, service)
    return set(inspect("container", found)[0]["NetworkSettings"]["Networks"]) if found else set()


def first_compose(home: Installation) -> list[str]:
    """The first agent's project as this host runs it, with the files its containers were made
    from where there is no release."""
    paths = [str(home.compose)]
    if not home.manifest and (main := server(home.project, "nora")):
        labels = inspect("container", main)[0]["Config"]["Labels"]
        kept = labels.get("com.docker.compose.project.config_files", "").split(",")
        paths = [one for one in kept if Path(one).is_file()] or paths
    env = home.root / ".env"
    return ["compose", "-p", home.project, "--project-directory", str(home.root),
            *(("--env-file", str(env)) if env.exists() else ()),
            *(word for one in paths for word in ("-f", one))]


def first_environment(home: Installation) -> dict[str, str]:
    """A release's own file names the folder it runs in; its credentials may be in either file."""
    found = {"NORA_RUNTIME_ROOT": str(home.root)}
    secret = home.root / "secret.toml"
    if home.manifest and secret.exists():
        found |= files.toml(secret).get("credentials", {})
        found |= delivery.dotenv(home.root / ".env")
    return found


def _write_lines(home: Installation, lines: dict[str, str]) -> None:
    """Add the first agent's new lines to `.env` in one marked block, and keep the file's mode."""
    path = home.root / ".env"
    whole = path.read_text() if path.exists() else ""
    text = _without_block(whole)
    # On a server restored from a backup the logins are there, and their lines are in the block.
    kept = whole.partition(_BEGIN)[2].partition(_END)[0].split()
    lines = {**dict(one.split("=", 1) for one in kept), **lines}
    block = "\n".join([_BEGIN, *(f"{name}={value}" for name, value in sorted(lines.items())), _END])
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    write_private(path, f"{text.rstrip()}\n\n{block}\n")
    path.chmod(mode)


def _without_block(text: str) -> str:
    before, begun, rest = text.partition(_BEGIN)
    return before.rstrip() + "\n" + rest.partition(_END)[2].lstrip("\n") if begun else text


def well(home: Installation, within: float = 300) -> None:
    """Wait until every process of the first agent that runs is healthy again."""
    until = time.monotonic() + within
    while True:
        found = [one for name in _PROCESSES if (one := server(home.project, name))]
        rows = inspect("container", *found)
        bad = [one["Name"].lstrip("/") for one in rows
               if (one["State"].get("Health") or {"Status": "healthy"})["Status"] != "healthy"]
        if rows and not bad:
            return
        if time.monotonic() > until:
            raise StepError(f"the first agent is not well: {', '.join(bad) or 'nothing runs'}")
        time.sleep(3)


def _closed(home: Installation) -> None:
    """Read back that no process of the first agent holds a server's own password any more."""
    roots = {docker("exec", server(home.project, service) or service, "printenv", name,
                    step=f"read {service}'s own password").rstrip("\n")
             for service, name in (("db", "POSTGRES_PASSWORD"), ("rustfs", "RUSTFS_ROOT_PASSWORD"))}
    for name in _PROCESSES:
        for row in inspect("container", *filter(None, [server(home.project, name)])):
            if any(root in value for root in roots for value in row["Config"]["Env"]):
                raise StepError(f"{name} of the first agent still has a server's own password. "
                                "The release may be older than this program")


def others_as_superuser(home: Installation) -> list[str]:
    """What else is PostgreSQL's superuser now: a tool of the operator's, or a process started by
    hand. It can read every agent, and only whoever runs it can change that."""
    ours = {part["IPAddress"] for name in _PROCESSES
            for row in inspect("container", *filter(None, [server(home.project, name)]))
            for part in row["NetworkSettings"]["Networks"].values()}
    return [one for one in Postgres(home).run(
        "SELECT DISTINCT host(client_addr) FROM pg_stat_activity WHERE usename = current_user "
        "AND backend_type = 'client backend' AND client_addr IS NOT NULL").split()
        if one not in ours]


def undo(home: Installation, release: Any, restart: Callable[[], None]) -> None:
    """Put the first agent back as it was. No added agent may be left."""
    if home.agents():
        raise RefusedError("an added agent is still here: delete it first")
    if not note(home).exists():
        raise RefusedError("the first agent is as it always was")
    postgres, objects = Postgres(home), Objects(home)
    before = json.loads(note(home).read_text())
    path = home.root / ".env"
    if path.exists() and _BEGIN in path.read_text():
        mode, text = path.stat().st_mode & 0o777, _without_block(path.read_text())
        write_private(path, text)
        path.chmod(mode)
        if not text.strip():
            path.unlink()
    restart()  # as the superuser again, who may do all that the logins could
    _put_back(home, postgres, objects, before)
    now = postgres.run("SELECT current_setting('max_connections')").strip()
    postgres.run("ALTER SYSTEM RESET max_connections" if not before["connections"] else
                 f"ALTER SYSTEM SET max_connections = {int(before['connections'])}")
    if now != (before["connections"] or "100"):
        _restart_postgres(postgres)
    if queue.Queue(home).shared():
        _recreate_redis(home, None)
    well(home)
    note(home).unlink()


def _put_back(home: Installation, postgres: Postgres, objects: Objects,
              before: dict[str, Any]) -> None:
    """All but what each database lets in, which stays as narrow as it became."""
    _give_schema(postgres, postgres.superuser, "pg_database_owner")
    mine = [] if before["logins"] else [f"nora_{process}" for process in PROCESSES]
    for login in (OWNER, *mine):
        postgres.run(f"SELECT s FROM unnest(ARRAY['DROP OWNED BY {quoted(login)}', "
                     f"'DROP ROLE {quoted(login)}']) s WHERE to_regrole('{login}') IS NOT NULL "
                     "\\gexec", database="nora", step="remove a login")
    rustfs = files.toml(home.root / "config.toml").get("media", {}).get("rustfs", {})
    if rustfs.get("enabled"):
        objects.remove_user(rustfs.get("bucket", "nora-media"))
