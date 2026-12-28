"""Open the shared servers to a second agent, once, and close the first one's own door behind it:
its processes were PostgreSQL's superuser and the object store's root. It can be stopped anywhere.
So `undo` is the one way back for every such place: it looks at what is there and what runs, never
at how far a run got, and takes nothing away that a process still uses."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from . import files, model, queue
from .docker import StepError, docker, inspect, labelled, named, server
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
              "instagram-bridge": "INSTAGRAM_BRIDGE", "telegram-bridge": "TELEGRAM_BRIDGE"}
#: The servers themselves. Nothing else that runs may hold a server's own password.
_SERVERS = ("db", "rustfs")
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


def unfinished(home: Installation) -> dict[str, Any]:
    """What was noted before a change that did not end, or runs now: how the first agent ran."""
    kept = json.loads(note(home).read_text()) if note(home).exists() else {}
    return {} if kept.get("done") else kept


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
    postgres, objects = Postgres(home), Objects(home)
    if "NORA_FILES_USER" not in json.dumps(release.model):
        raise RefusedError("this release cannot give the first agent a login of its own at the "
                           "object store: bring the installation to a newer one first")
    before = {"done": False, "logins": _made_by_hand(home, postgres), **_as_it_runs(home),
              "open": postgres.open_to_everybody(),
              "bucket": objects.there(_bucket(home)), "connections": postgres.run(
                  "SELECT setting FROM pg_settings WHERE name = 'max_connections' AND "
                  "source = 'configuration file' AND sourcefile LIKE '%auto.conf'").strip()}
    write_private(note(home), json.dumps(before))
    try:
        lines = _prepare(home, release, postgres, objects, before)
        _try_settings(home, postgres, lines)
        start = _try_redis(home, release)
        _restart_servers(home, postgres, start)
        _write_lines(home, lines)
        _restarted(home, restart)
        well(home)
        _closed(home)
        write_private(note(home), json.dumps({**before, "done": True}))
    except BaseException as exc:
        try:
            undo(home, restart)
        except Exception as second:  # noqa: BLE001 -- both are told
            raise StepError(f"{exc}. PUTTING IT BACK FAILED TOO ({second}): `nora instance alone` "
                            "goes on with it") from exc
        raise StepError(f"{exc}. The first agent is as it was before") from exc


def settle(home: Installation, restart: Callable[[], None]) -> None:
    """Before anything is asked of the first agent, which may be down where a run was cut short."""
    if unfinished(home):
        print("An earlier try did not finish: putting the first agent back first.", flush=True)
        undo(home, restart)


def undo(home: Installation, restart: Callable[[], None]) -> None:
    """The one way back, from wherever a run stopped, this one too. The note goes last."""
    if not note(home).exists():
        raise RefusedError("the first agent is as it always was")
    before = json.loads(note(home).read_text())
    if before.get("done"):  # the way back is a change of its own, and may be stopped as well
        before |= {"done": False, **_as_it_runs(home)}
        write_private(note(home), json.dumps(before))
    postgres, objects = Postgres(home), Objects(home)
    _take_lines_out(home)
    # Where a replacement was cut short nothing may run at all, and only another one starts it.
    if before.get("restarting") or _on_new_logins(home, before):
        _restarted(home, restart)
        if left := _on_new_logins(home, before):
            raise StepError(f"{', '.join(left)} still uses a login that was made for it")
    _give_schema(postgres, postgres.superuser, "pg_database_owner")
    for login in _made_logins(before):
        postgres.run(f"SELECT s FROM unnest(ARRAY['DROP OWNED BY {quoted(login)}', "
                     f"'DROP ROLE {quoted(login)}']) s WHERE to_regrole('{login}') IS NOT NULL "
                     "\\gexec", database="nora", step="remove a login")
    postgres.open_again(before.get("open", []))
    objects.remove_user(_bucket(home))
    if not before.get("bucket", True):
        objects.remove_if_empty(_bucket(home))
    now = postgres.run("SELECT current_setting('max_connections')").strip()
    postgres.run("ALTER SYSTEM RESET max_connections" if not before["connections"] else
                 f"ALTER SYSTEM SET max_connections = {int(before['connections'])}")
    if now != (before["connections"] or postgres.run(
            "SELECT boot_val FROM pg_settings WHERE name = 'max_connections'").strip()):
        _restart_postgres(postgres)
    if queue.Queue(home).shared():
        _recreate_redis(home, None)
    well(home)
    note(home).unlink()


def _as_it_runs(home: Installation) -> dict[str, Any]:
    """What has to run again after a change, and the files it was started from."""
    return {"ran": sorted(_running(home)), "files": _files(home)}


def _restarted(home: Installation, restart: Callable[[], None]) -> None:
    """Replace the processes, and note meanwhile that a deployment that stops here is this one."""
    kept = {name: value for name, value in json.loads(note(home).read_text()).items()
            if name != "restarting"}
    write_private(note(home), json.dumps({**kept, "restarting": True}))
    restart()
    write_private(note(home), json.dumps(kept))


def restarting(home: Installation) -> bool:
    return note(home).exists() and bool(json.loads(note(home).read_text()).get("restarting"))


def _bucket(home: Installation) -> str:
    """Also where it keeps no files there: its processes hold the store's root password anyway."""
    media = files.toml(home.root / "config.toml").get("media", {})
    return str(media.get("rustfs", {}).get("bucket", "nora-media"))


def _made_logins(before: dict[str, Any]) -> list[str]:
    return [OWNER, *([] if before["logins"] else [f"nora_{process}" for process in PROCESSES])]


def _on_new_logins(home: Installation, before: dict[str, Any]) -> list[str]:
    """Which running services have a login that was made here, by their own environment."""
    marks = [*(f"//{login}:" for login in _made_logins(before)), f"_USER={_bucket(home)}\n"]
    return sorted(name for name, environment in _running(home).items()
                  if any(mark in environment for mark in marks))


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
    bucket = _bucket(home)
    owner, asked_with = new_password(), new_password()
    postgres.close_all()
    postgres.run(f"""
        SELECT 'CREATE ROLE {OWNER}' WHERE to_regrole('{OWNER}') IS NULL \\gexec
        ALTER ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEDB CREATEROLE NOREPLICATION NOBYPASSRLS
            PASSWORD '{checked_with(owner)}';
        GRANT CONNECT, CREATE ON DATABASE nora TO {OWNER};
        GRANT SET ON PARAMETER deadlock_timeout TO {OWNER};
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
    """See in the resolved model that nothing would still hold a server's own password."""
    resolved = json.loads(docker(
        *first_compose(home), "config", "--format", "json", step="read the first agent's settings",
        log=home.control / "failed", env={**first_environment(home), **lines}))
    # A part of the release may name a service again only to add to it, a network for one. And one
    # of them is no part but a plain yes: `x-nora-issuer-host`.
    parts = [resolved, *(more for part, more in resolved.items()
                         if part.startswith("x-nora-") and isinstance(more, dict))]
    passwords = _own_passwords(home)
    for name in _holders(home, passwords):
        given = [words for part in parts
                 if (words := _environment_of(part.get("services", {}).get(name)))]
        if not given or any(one in words for words in given for one in passwords):
            raise RefusedError(
                f"{name} holds a server's own password and would keep it, which opens every "
                "agent: its container or its address comes from a file of yours. Give it a login "
                "of its own there, or stop it")
    superuser = postgres.superuser
    for name in set(_PROCESSES) & set(resolved["services"]):
        address = (resolved["services"][name].get("environment") or {}).get("DATABASE_URL")
        if address and login_of(address)[0] == superuser:
            raise RefusedError(f"{name} of the first agent would still be PostgreSQL's superuser: "
                               "its address comes from a file of yours. Take DATABASE_URL out")


def _environment_of(service: dict[str, Any] | None) -> str:
    """All that a definition gives its process, which Compose writes as a list or as a mapping."""
    given = (service or {}).get("environment") or []
    return "\n".join(map(str, given.values() if isinstance(given, dict) else given))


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
        if int(postgres.run("SELECT current_setting('max_connections')")) < CONNECTIONS:
            raise StepError("PostgreSQL is started with a max_connections of its own; take it out")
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
    if not shared(home):
        raise RefusedError("the first agent is not closed off from the others: `nora instance add` "
                           "of one of them does it")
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


def _files(home: Installation) -> list[str]:
    """What its containers were made from where there is no release."""
    if home.manifest:
        return []
    if main := server(home.project, "nora"):
        labels = inspect("container", main)[0]["Config"]["Labels"]
        kept = labels.get("com.docker.compose.project.config_files", "").split(",")
        return [one for one in kept if Path(one).is_file()]
    return list(unfinished(home).get("files", []))


def first_compose(home: Installation) -> list[str]:
    """The first agent's project as this host runs it."""
    paths = _files(home) or [str(home.compose)]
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
    was = delivery.dotenv(path)
    tried = path.with_name(".env.tried")
    write_private(tried, f"{text.rstrip()}\n\n{block}\n")
    try:
        if delivery.dotenv(tried) != {**was, **lines}:
            raise StepError(f"{path} would not say what it should; it stays as it is")
        tried.replace(path)
    finally:
        tried.unlink(missing_ok=True)
    path.chmod(mode)


def _take_lines_out(home: Installation) -> None:
    path = home.root / ".env"
    if not path.exists() or _BEGIN not in path.read_text():
        return
    mode, text = path.stat().st_mode & 0o777, _without_block(path.read_text())
    if not text.strip():
        path.unlink()
        return
    write_private(path, text)
    path.chmod(mode)


def _without_block(text: str) -> str:
    before, begun, rest = text.partition(_BEGIN)
    return before.rstrip() + "\n" + rest.partition(_END)[2].lstrip("\n") if begun else text


def well(home: Installation, within: float = 300) -> None:
    """Wait until every process of the first agent that runs is healthy again, and after a change
    each that ran before it."""
    until, ran = time.monotonic() + within, set(unfinished(home).get("ran", []))
    while True:
        found = {name: server(home.project, name) for name in _PROCESSES}
        rows = inspect("container", *filter(None, found.values()))
        bad = [name for name in sorted(ran) if name in found and not found[name]]
        bad += [one["Name"].lstrip("/") for one in rows
                if (one["State"].get("Health") or {"Status": "healthy"})["Status"] != "healthy"]
        if rows and not bad:
            return
        if time.monotonic() > until:
            raise StepError(f"the first agent is not well: {', '.join(bad) or 'nothing runs'}")
        time.sleep(3)


def _own_passwords(home: Installation) -> list[str]:
    """What the servers themselves were made with. Each opens every agent."""
    asked = {"db": "POSTGRES_PASSWORD", "rustfs": "RUSTFS_ROOT_PASSWORD"}
    return [docker("exec", found, "printenv", asked[service],
                   step=f"read {service}'s own password").rstrip("\n")
            for service in _SERVERS if (found := server(home.project, service))]


def _running(home: Installation) -> dict[str, str]:
    """The environment of every running service of the first agent's project but the servers."""
    found = labelled("container", f"com.docker.compose.project={home.project}")
    rows = [(row["Config"]["Labels"].get("com.docker.compose.service", row["Name"]), row)
            for row in inspect("container", *found) if row["State"]["Running"]]
    return {name: "\n".join([*(row["Config"]["Env"] or []), ""]) for name, row in rows
            if name not in _SERVERS}


def _holders(home: Installation, passwords: list[str]) -> list[str]:
    return sorted(name for name, environment in _running(home).items()
                  if any(one in environment for one in passwords))


def _closed(home: Installation) -> None:
    """Read back that nothing of the first agent holds a server's own password any more."""
    if left := _holders(home, _own_passwords(home)):
        raise StepError(f"{', '.join(left)} of the first agent still has a server's own password. "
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
