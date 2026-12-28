"""Make the first agent and the shared servers ready for others, once and only forward. Its
processes are PostgreSQL's superuser and the object store's root and could read any other agent.

Nothing is noted. Each step looks at what is there and what runs, does what is missing, and may be
stopped anywhere: the old logins stay, so the first agent runs on either, and the same command goes
on. `missing` is the only word on whether it is done, for this command and for `add`."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from . import files, model, neighbours
from .docker import StepError, docker, inspect, labelled, named, of_service, server
from .objects import Objects
from .postgres import PER_AGENT, PROCESSES, Postgres, checked_with, new_password
from .queue import SWITCH, Queue
from .record import Installation, RefusedError, write_private
from .release import Release, clear_unstarted, delivery, migrate, nora_at_database

OWNER = "nora_owner"
_BEGIN = "# --- made by `nora instance`: the first agent's own logins ---"
_END = "# --- end ---"
#: What logs in at PostgreSQL. The computer and the operator's tools have addresses of their own.
_PROCESSES = {"nora": "MAIN", "public-door": "DOOR", "presence": "PRESENCE",
              "analytics": "ANALYTICS", "signal-bridge": "SIGNAL_BRIDGE",
              "discord-bridge": "DISCORD_BRIDGE", "whatsapp-bridge": "WHATSAPP_BRIDGE",
              "instagram-bridge": "INSTAGRAM_BRIDGE", "telegram-bridge": "TELEGRAM_BRIDGE"}
_ADDRESSES = {process: f"NORA_{process.upper()}_DATABASE_URL" for process in PROCESSES}
#: The servers themselves. Nothing else that runs may hold a server's own password.
_SERVERS = ("db", "rustfs")
_READY_SECONDS = 300
#: Everything in `public` that has an owner of its own and belongs to no extension.
_OWNED = """
SELECT format('ALTER %s %s OWNER TO nora_owner', kind, name) FROM (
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
WHERE owner <> to_regrole('nora_owner') AND NOT EXISTS (
    SELECT 1 FROM pg_depend d
     WHERE d.classid = made.class AND d.objid = made.oid AND d.deptype = 'e')
\\gexec
"""



def begun(home: Installation) -> bool:
    """Whether the new lines are in place. Before that nothing of the first agent has changed."""
    return _BEGIN in _env(home)


def missing(home: Installation, *, more: int = 1) -> list[str]:
    """What still stands between this installation and `more` agents, by what is there."""
    postgres, left = Postgres(home), []
    owner = postgres.run("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = "
                         "'public'", database="nora").strip()
    if owner != OWNER or "NORA_OWNER_DATABASE_URL" not in _known(home):
        left.append("her tables have no owner of their own")
    if behind := _behind(home):
        left.append(f"{', '.join(behind)} has not started on a login of its own")
    if ill := sorted({*_not_well(home)} - {*behind}):
        left.append(f"{', '.join(ill)} is not well, or still starting")
    if postgres.room() < more * PER_AGENT:
        left.append("PostgreSQL allows too few connections")
    if not server(home.project, "redis") or not Queue(home).shared():
        left.append("Redis takes no other agent's users")
    if home.manifest and not neighbours.read_by_the_first(home):
        left.append("her public door cannot read who else is here")
    return left


def plan(home: Installation) -> str:
    """What it changes for the one that runs, in words to say yes to."""
    last = ("Then deploy the release once, which starts every process of hers anew."
            if home.manifest else "Then every process of the first agent starts anew.")
    return f"""\
This makes the first agent and its servers ready for others. It is done once:

  it changes   the first agent's processes get logins of their own at PostgreSQL and the object
               store, for with today's they could read any other agent. Her tables get an owner of
               their own, and from now on a release migrates as a step of its own. The lines are
               added to {home.root / '.env'}.
  it stops     PostgreSQL and Redis start anew, for some seconds each. {last}
  if stopped   she runs on the old logins or the new ones. Run the same command again.
"""


def refuse(home: Installation, release: Release) -> None:
    """Say whatever would stop it later, before anything is changed."""
    services = release.model["services"]
    if "NORA_FILES_USER" not in json.dumps(services) or SWITCH not in json.dumps(services["redis"]):
        raise RefusedError("this release cannot make room for another agent: bring the "
                           "installation to a newer one first")
    redis = inspect("container", Queue(home).container)[0]["Config"]
    if redis["Image"] != services["redis"]["image"]:
        raise RefusedError("Redis here is not the one of this release: bring it up to date first")
    _refuse_old_messages(home)
    if not server(home.project, "nora"):
        raise RefusedError("the first agent does not run; start it first")
    if ill := _not_well(home):
        raise RefusedError(f"{', '.join(ill)} of the first agent is not well: mend that first")
    _refuse_lasting_passwords(home)


def _refuse_old_messages(home: Installation) -> None:
    """Made anew, a Redis that could not load its file brings back what earlier starts left out."""
    if any("'user default off'" in " ".join(row["Config"]["Entrypoint"] or ())
           for row in inspect("container", *_containers(home, "redis"))):
        raise RefusedError("Redis here has no rights to load its own file: do the steps of "
                           "docs/operations/bridge-operations.md for it first")


def start_servers(home: Installation) -> None:
    """A restart that was cut short leaves a server stopped."""
    if server(home.project, "db") is None:
        for one in _containers(home, "db"):
            docker("start", one, step="start PostgreSQL again")
    _answers(Postgres(home))


def prepare(home: Installation, release: Release) -> bool:
    """Do what is missing, and answer whether all is done. On a release host the deployment
    replaces her processes, so there it is run once before and once after."""
    postgres, objects = Postgres(home), Objects(home)
    lines = {**_logins(home, release, postgres), **_files_user(home, objects)}
    neighbours.tell_all(home)
    _write_lines(home, {**lines, SWITCH: "1"})
    _make_room(postgres)
    _open_redis(home)
    if not home.manifest and _behind(home):
        bring_up_first(home, release)
    elif not _behind(home):
        _wait_until_well(home)
    return not missing(home)


def _logins(home: Installation, release: Release, postgres: Postgres) -> dict[str, str]:
    """The owner's address and each process's. One that works is kept: something may run on it."""
    known, lines = _known(home), {}
    work = {process for process, line in _ADDRESSES.items()
            if _works(postgres, f"nora_{process}", known.get(line))}
    used = {name for name, process in _PROCESSES.items() if _works(
        postgres, f"nora_{process.lower()}", _given(home, name).get("DATABASE_URL"))}
    if len(work) < len(PROCESSES) and work | used:
        lost = ", ".join(line for process, line in _ADDRESSES.items() if process not in work)
        raise RefusedError(
            f"some of the first agent's logins work, and {lost} is not one that does. New ones "
            "would shut out what runs: make all of them anew with `nora auth database-logins "
            "--renew`, put every line it prints where your credentials are, and start her on them")
    postgres.run(f"SELECT 'CREATE ROLE {OWNER}' WHERE to_regrole('{OWNER}') IS NULL \\gexec",
                 step="make the owner of the tables")
    if not _works(postgres, OWNER, known.get("NORA_OWNER_DATABASE_URL")):
        password = new_password()
        postgres.run(f"ALTER ROLE {OWNER} PASSWORD '{checked_with(password)}'",
                     step="give the owner a password")
        lines["NORA_OWNER_DATABASE_URL"] = f"postgresql+asyncpg://{OWNER}:{password}@db:5432/nora"
    postgres.run(f"""
        ALTER ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEDB CREATEROLE NOREPLICATION NOBYPASSRLS;
        GRANT CONNECT, CREATE ON DATABASE nora TO {OWNER};
        GRANT SET ON PARAMETER deadlock_timeout TO {OWNER};
    """, step="let the owner migrate")
    _give_schema(postgres)
    if not work:
        lines |= process_logins(home, release.image, postgres.address("nora"),
                                network=f"{home.project}_nora", config=home.root / "config.toml")
    # What a later migration makes is theirs to use too, whoever owned the tables before.
    postgres.run(f"""
        ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER} IN SCHEMA public
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nora_process;
        ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER} IN SCHEMA public
            GRANT USAGE, SELECT ON SEQUENCES TO nora_process;
    """, database="nora", step="let the logins use what comes later")
    postgres.close_all()
    if shut := [name for name, address in lines.items()
                if not _works(postgres, login_of(address)[0], address)]:
        raise StepError(f"{', '.join(shut)} does not open the database it was made for")
    return lines


def _works(postgres: Postgres, login: str, address: str | None) -> bool:
    """Whether an address is this login's and lets it in, password and all."""
    named, password = login_of(address or "")
    return named == login and postgres.takes(login, password, "nora")


def _files_user(home: Installation, objects: Objects) -> dict[str, str]:
    """Also where she keeps no files there: her processes hold the store's root password anyway."""
    known, media = _known(home), files.toml(home.root / "config.toml").get("media", {})
    bucket = str(media.get("rustfs", {}).get("bucket", "nora-media"))
    user, password = known.get("NORA_FILES_USER"), known.get("NORA_FILES_PASSWORD", "")
    if user and objects.there(bucket) and objects.opens(user, password, bucket):
        return {}
    password = new_password()
    objects.make(bucket, bucket, password)
    if not objects.opens(bucket, password, bucket):
        raise StepError("the first agent's new user of the object store cannot open its bucket")
    return {"NORA_FILES_USER": bucket, "NORA_FILES_PASSWORD": password}


def _make_room(postgres: Postgres) -> None:
    """Connections for two agents more than are here, so that adding one interrupts nobody."""
    if postgres.room() >= PER_AGENT:
        return
    wanted = (len(postgres.home.agents()) + 3) * PER_AGENT
    postgres.run(f"ALTER SYSTEM SET max_connections = {wanted}")
    docker("restart", "-t", "60", postgres.container, step="restart PostgreSQL")
    _answers(postgres)
    if postgres.room() < PER_AGENT:
        raise StepError("PostgreSQL is started with a max_connections of its own; take it out")


def _answers(postgres: Postgres) -> None:
    for _ in range(60):
        try:
            postgres.run("SELECT 1", database="nora")
        except StepError:
            time.sleep(1)
        else:
            return
    raise StepError("PostgreSQL does not come back")


def _open_redis(home: Installation) -> None:
    """Start Redis with the part of its start that reads the others' users (docker-compose.yml)."""
    clear_unstarted(home.project, ["redis"])
    if (runs := server(home.project, "redis")) and _opened(home, 1):
        return
    _refuse_old_messages(home)
    if runs:
        Queue(home).make_keeper()
    whole = _resolved(home)
    alone: dict[str, Any] = {
        part: whole[part] for part in ("name", "networks", "volumes") if part in whole}
    alone["services"] = {"redis": whole["services"]["redis"]}
    docker("compose", "-p", home.project, "--project-directory", str(home.root), "-f", "-",
           "up", "-d", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", "redis",
           step="start Redis anew", log=home.control / "failed", given=json.dumps(alone),
           env=_environment(home))
    if not _opened(home, 60):
        raise StepError("Redis does not come back")


def _opened(home: Installation, tries: int) -> bool:
    for _ in range(tries):
        try:
            if Queue(home).shared():
                return True
        except (StepError, RefusedError):
            pass  # it is not up yet
        time.sleep(1)
    return False


def bring_up_first(home: Installation, release: Release) -> None:
    """The first agent on a host without releases: a migration of its own where its schema has an
    owner of its own, then every process of it that runs or had begun to."""
    if address := _known(home).get("NORA_OWNER_DATABASE_URL"):
        migrate(release.image, address, network=f"{home.project}_nora",
                config=home.root / "config.toml", log=home.control / "failed")
    prefix = first_compose(home)
    described = set(docker(*prefix, "config", "--services", step="read the first agent's services",
                           env=_environment(home)).split())
    described -= {part for part, _ in model.SHARED.values()}
    made = _take_their_places(home, described)
    if names := sorted(name for name in described if name in made or server(home.project, name)):
        docker(*prefix, "up", "-d", "--no-deps", "--no-build", "--pull", "never", *names,
               step="start the first agent anew", log=home.control / "failed", within=600,
               env=_environment(home))
    _wait_until_well(home)


def _take_their_places(home: Installation, services: set[str]) -> set[str]:
    """Which of them a killed Compose had made anew and not started, each alone in its place."""
    # It stays, for it alone may tell that the service is meant to run. Beside the one it replaces,
    # the next `up` may start nothing (5.5.0, 5.8.1). By itself it is started, or made again.
    made = set()
    for service in sorted(services):
        ours = _containers(home, service)
        new = named("container", "status=created", *of_service(home.project, service))
        if not new:
            continue
        made.add(service)
        for old in [one for one in ours if one != new[0]]:
            docker("stop", old, step=f"stop the {service} that was being replaced")
            docker("rm", old, step=f"remove the {service} that was being replaced")
        if (own := re.sub("^[0-9a-f]{12}_", "", new[0])) != new[0]:
            docker("rename", new[0], own, step=f"give the new {service} its name")
    return made


def _wait_until_well(home: Installation) -> None:
    until = time.monotonic() + _READY_SECONDS
    while ill := _not_well(home):
        if time.monotonic() > until:
            raise StepError(f"{', '.join(ill)} of the first agent is not well")
        time.sleep(3)


def _containers(home: Installation, service: str) -> list[str]:
    return named("container", *of_service(home.project, service))


def _hers(home: Installation) -> dict[str, dict[str, Any]]:
    """Every container of hers that runs, and of her processes one that was made to."""
    rows = [row for row in inspect("container", *labelled(
        "container", f"com.docker.compose.project={home.project}"))
        if row["Config"]["Labels"].get("com.docker.compose.oneoff") != "True"]
    # One that was made and not started is to take the place of the one beside it. A job that runs
    # once is left like that on purpose.
    rows.sort(key=lambda row: row["State"]["Status"] == "created")
    return {row["Config"]["Labels"].get("com.docker.compose.service", row["Name"]): row
            for row in rows for name in [row["Config"]["Labels"].get("com.docker.compose.service")]
            if name not in _SERVERS and (row["State"]["Running"] or (
                name in _PROCESSES and row["State"]["Status"] == "created"))}


def _not_well(home: Installation) -> list[str]:
    return sorted(name for name, row in _hers(home).items() if name in _PROCESSES and (
        row["State"]["Status"] != "running"
        or (row["State"].get("Health") or {"Status": "healthy"})["Status"] != "healthy"))


def _given(home: Installation, name: str) -> dict[str, str]:
    row = _hers(home).get(name)
    return dict(one.split("=", 1) for one in row["Config"]["Env"] or []) if row else {}


def _own_passwords(home: Installation) -> list[str]:
    """What the servers themselves were made with. Each opens every agent."""
    asked = {"db": "POSTGRES_PASSWORD", "rustfs": "RUSTFS_ROOT_PASSWORD"}
    return [docker("exec", found, "printenv", asked[service],
                   step=f"read {service}'s own password").rstrip("\n")
            for service in _SERVERS if (found := server(home.project, service))]


def _holders(home: Installation) -> set[str]:
    passwords = _own_passwords(home)
    return {name for name, row in _hers(home).items()
            if any(one in words for words in row["Config"]["Env"] or [] for one in passwords)}


def _behind(home: Installation) -> list[str]:
    """What does not run, or runs on something else than the lines say."""
    known, found = _known(home), _holders(home)
    for name, process in _PROCESSES.items():
        address = _given(home, name).get("DATABASE_URL")
        if address and login_of(address) != login_of(known.get(f"NORA_{process}_DATABASE_URL", "")):
            found.add(name)
    lying = {name for name, row in _hers(home).items()
             if name in _PROCESSES and row["State"]["Status"] == "created"}
    return sorted(found | lying)


def login_of(address: str) -> tuple[str, str]:
    """The login and the password in a database's address."""
    parsed = urlsplit(address)
    return unquote(parsed.username or ""), unquote(parsed.password or "")


def _give_schema(postgres: Postgres) -> None:
    """Every table is locked for a moment, so a long read of a running process is waited for."""
    for left in range(5, -1, -1):
        try:
            postgres.run(f"SET lock_timeout = '5s'; BEGIN; {_OWNED} "
                         f"ALTER SCHEMA public OWNER TO {OWNER}; COMMIT;", database="nora",
                         step="give the schema its owner")
        except StepError:
            if not left:
                raise
            time.sleep(2)
        else:
            return


def _refuse_lasting_passwords(home: Installation) -> None:
    """See in the resolved model that nothing would still hold a server's own password."""
    lines = {line: f"postgresql+asyncpg://nora_{process}:new@db:5432/nora"
             for process, line in _ADDRESSES.items()}
    lines |= {"NORA_FILES_USER": "new", "NORA_FILES_PASSWORD": "new"}
    resolved = _resolved(home, lines)
    # A part of the release may name a service again only to add to it, a network for one. And one
    # of them is no part but a plain yes: `x-nora-issuer-host`.
    parts = [resolved, *(more for part, more in resolved.items()
                         if part.startswith("x-nora-") and isinstance(more, dict))]
    passwords = _own_passwords(home)
    for name in sorted(_holders(home)):
        given = [words for part in parts
                 if (words := _environment_of(part.get("services", {}).get(name)))]
        if not given or any(one in words for words in given for one in passwords):
            raise RefusedError(
                f"{name} holds a server's own password and would keep it, which opens every "
                "agent: its container or its address comes from a file of yours. Give it a login "
                "of its own there, or stop it")
    superuser = Postgres(home).superuser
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


def first_compose(home: Installation) -> list[str]:
    """The first agent's project as this host runs it: a release's with the operator's own files
    over it, as its wrapper does it, or the files that its container was made from."""
    env, paths = home.root / ".env", [str(home.compose)]
    if home.manifest:
        paths += sorted(str(one) for one in (home.root / "compose.d").glob("*.yaml"))
    elif rows := inspect("container", *_containers(home, "nora")[:1]):
        kept = rows[0]["Config"]["Labels"].get("com.docker.compose.project.config_files", "")
        paths = [one for one in kept.split(",") if Path(one).is_file()] or paths
    return ["compose", "-p", home.project, "--project-directory", str(home.root),
            *(("--env-file", str(env)) if env.exists() else ()),
            *(word for one in paths for word in ("-f", one))]


def _resolved(home: Installation, lines: dict[str, str] | None = None) -> dict[str, Any]:
    """Those files as one, with every value in its place."""
    # A release has her web app and Ory in parts of their own, `x-nora-…`. A file of the operator's
    # over one of them stands alone here, which Compose otherwise takes for a mistake.
    return json.loads(docker(
        *first_compose(home), "config", "--no-consistency", "--format", "json",
        step="read the first agent's settings", log=home.control / "failed",
        env={**_environment(home), **(lines or {})}))


def _environment(home: Installation) -> dict[str, str]:
    """A release's own file names the folder it runs in; its credentials may be in either file."""
    return {"NORA_RUNTIME_ROOT": str(home.root), **(_known(home) if home.manifest else {})}


def _known(home: Installation) -> dict[str, str]:
    """Her credentials: on a release host they may be in either file."""
    return dict(delivery.source(home.root, {}) if home.manifest
                else delivery.dotenv(home.root / ".env"))


def _env(home: Installation) -> str:
    path = home.root / ".env"
    return path.read_text() if path.exists() else ""


def _write_lines(home: Installation, lines: dict[str, str]) -> None:
    """Add the lines to `.env` in one marked block, and keep the file's mode."""
    path, whole = home.root / ".env", _env(home)
    before, _, rest = whole.partition(_BEGIN)
    inside, _, after = rest.partition(_END)
    told = {**dict(one.split("=", 1) for one in inside.split()), **lines}
    block = "\n".join([_BEGIN, *(f"{name}={value}" for name, value in sorted(told.items())), _END])
    text = "\n\n".join(one for one in (before.rstrip(), block, after.strip("\n")) if one) + "\n"
    if text == whole:
        return
    was = delivery.dotenv(path)

    def says_it(tried: Path) -> None:
        if delivery.dotenv(tried) != {**was, **told}:
            raise StepError(f"{path} would not say what it should; it stays as it is")

    write_private(path, text, mode=path.stat().st_mode & 0o777 if whole else 0o600, check=says_it)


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
