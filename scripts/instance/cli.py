"""`nora instance`: add, list, bring up, stop and delete an agent beside the first; and any other
command of `nora`, run in the container of the agent it names. It needs Python and Docker, and does
nothing that whoever may use Docker here could not do by hand."""

from __future__ import annotations

import argparse
import fcntl
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import files, model, neighbours, share
from .docker import StepError, docker, inspect, named, server
from .objects import Objects
from .postgres import PER_AGENT, Postgres
from .queue import Queue
from .record import (
    FOLDER,
    LABEL,
    PLATFORMS,
    Agent,
    Installation,
    RefusedError,
    check_name,
    write_private,
)
from .release import Release, bring_up, delivery, failed_before, migrate, runs, state, stop

HERE = Path(__file__).resolve().parents[1]
#: What the release wrapper leaves beside itself: the folder, the project and the release it runs.
INSTALLED, INSTALLED_COMPOSE = "installed.json", "installed-compose.json"
_LOCKS = ("/run/nora-deploy.lock", "/tmp/nora-deploy.lock")  # noqa: S108 -- the deploys' own lock
#: What one more agent takes of the memory (docs/adr/0053…), and each bridge of a platform.
_AGENT_MB, _BRIDGE_MB, _DISK_MB = 1100, 400, 3000
_NORA = "/app/.venv/bin/nora"


def installation(root: Path | None, project: str | None, compose: Path | None) -> Installation:
    """The installation this program stands in: a release host's, else the checkout around it."""
    kept = HERE / INSTALLED
    if kept.exists():
        told = json.loads(kept.read_text())
        if (root and root.resolve() != Path(told["root"]).resolve()) or compose or (
                project not in (None, told["project"])):
            raise RefusedError(f"this program is of the installation in {told['root']}")
        return Installation(root=Path(told["root"]), project=told["project"],
                            compose=HERE / INSTALLED_COMPOSE, control=HERE,
                            manifest=json.loads((HERE / "release-deploy.json").read_text()))
    if (HERE / "release-deploy.json").exists():
        raise RefusedError("this host takes releases, and none was deployed since this program "
                           "was put here: deploy once, then it knows the installation")
    found = (root or HERE.parent).resolve()
    chosen = compose or found / "docker-compose.yml"
    if not chosen.exists():
        raise RefusedError(f"there is no {chosen}; name the installation's folder with --root")
    return Installation(root=found, project=project or "nora", compose=chosen.resolve(),
                        control=found / FOLDER / ".control")


@contextmanager
def held(home: Installation) -> Iterator[None]:
    """One change at a time, a release's among them."""
    needed = [home.root, *(one for one in (home.root / FOLDER, home.root / ".env", home.control)
                           if one.exists())]
    if closed := [str(one) for one in needed if not os.access(one, os.W_OK)]:
        raise RefusedError(f"you may not write {', '.join(closed)}: run it as who may, on a "
                           "release host with sudo")
    main = None if home.manifest else server(home.project, "nora")
    if main and "@sha256:" in inspect("container", main)[0]["Config"]["Image"]:
        raise RefusedError("the first agent here came with a release: use the program that stands "
                           "beside the release wrapper, with sudo")
    path = next((Path(one) for one in _LOCKS if home.manifest and Path(one).exists()),
                home.root / FOLDER / ".lock")
    if not path.exists():
        write_private(path, "")
    with path.open() as lock:  # to read: root may not open another's file in /tmp to make it
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RefusedError("a deployment or another `nora instance` runs; try again") from None
        yield


def first_restart(home: Installation, release: Release) -> Callable[[], None]:
    """How the first agent's processes are made anew here: by the release wrapper, or by Compose."""
    if home.manifest:
        attempt = home.control / "release-attempt.json"
        if attempt.exists() and not share.restarting(home):
            raise RefusedError(f"a deployment failed here and is not settled ({attempt}): bring "
                               "the first agent to a release first")

        def by_the_wrapper() -> None:
            kept = os.environ.get("NORA_RUNTIME_ROOT")
            os.environ["NORA_RUNTIME_ROOT"] = str(home.root)
            env = home.root / ".env"
            attempt.unlink(missing_ok=True)  # one left by this step, when it was killed
            try:
                importlib.import_module("komodo_deploy").apply_release(
                    ["docker", "compose", "-p", home.project, "-f", str(home.compose),
                     *(("--env-file", str(env)) if env.exists() else ())],
                    home.manifest, home.root, home.project)
            except BaseException:
                attempt.unlink(missing_ok=True)  # the way back is the same release once more
                raise
            finally:
                os.environ.pop("NORA_RUNTIME_ROOT")
                if kept is not None:
                    os.environ["NORA_RUNTIME_ROOT"] = kept
        return by_the_wrapper

    def by_compose() -> None:
        first_up(home, release)
    return by_compose


def first_up(home: Installation, release: Release) -> None:
    """The first agent on a host without releases: a migration of its own where its schema has an
    owner of its own, then every process of it that runs."""
    kept = delivery.dotenv(home.root / ".env")
    if address := kept.get("NORA_OWNER_DATABASE_URL"):
        migrate(release.image, address, network=f"{home.project}_nora",
                config=home.root / "config.toml", log=home.control / "failed")
    shared_parts = {part for part, _ in model.SHARED.values()}
    described = docker(*share.first_compose(home), "config", "--services",
                       step="read the first agent's services", env=share.first_environment(home))
    ran = share.unfinished(home).get("ran", [])
    names = [name for name in described.split() if name not in shared_parts and
             (name in ran or server(home.project, name))]
    if names:
        docker(*share.first_compose(home), "up", "-d", "--no-deps", "--no-build", "--pull", "never",
               *names, step="start the first agent anew", log=home.control / "failed", within=600,
               env=share.first_environment(home))


def add(home: Installation, args: argparse.Namespace) -> int:
    check_name(args.name)
    address = check_address(home, args.name, args.address)
    known = (home.folder(args.name) / "instance.json").exists()
    platforms = [one for one in (args.with_ or "").split(",") if one]
    called = files.check_called(args.called or args.name.replace("-", " ").title())
    if wrong := sorted(set(platforms) - set(PLATFORMS)):
        raise RefusedError(f"an added agent has no {', '.join(wrong)}; it may have "
                           f"{', '.join(PLATFORMS)}")
    agent = home.agent(args.name) if known else None
    if agent and address != agent.address:
        raise RefusedError(f"{agent.name} is at {agent.address}: people's passkeys belong to that "
                           "address, so it is not changed")
    release = Release(home)
    share.settle(home, first_restart(home, release))
    if agent is None:
        check_free(home, args.name)
        check_room(home, platforms, anyway=args.anyway)
        if not server(home.project, "nora"):
            raise RefusedError("the first agent does not run; start it first")
    if not share.shared(home):
        print(share.plan(home), end="", flush=True)
        if others := share.others_as_superuser(home):
            print(f"Also logged in as PostgreSQL's superuser: {', '.join(others)}. That can read "
                  "every agent, and stays as it is.", flush=True)
        agree("Go on", given=args.yes)
        share.share(home, release, first_restart(home, release))
        print("The first agent is well again, on logins of its own.", flush=True)
    elif agent is None and Postgres(home).room() < PER_AGENT:
        print("PostgreSQL allows too few connections for one more agent. It starts anew once, for "
              "every agent here: nobody is answered for about half a minute.", flush=True)
        agree("Go on", given=args.yes)
        share.more_connections(home)
    if agent is None:
        # On this machine alone, nothing stands between a browser and the port.
        port = urlsplit(address).port or 80 if address.startswith("http:") else 0
        agent = Agent(home=home, name=args.name, address=address,
                      port=port or free_port(home, 3402),
                      metrics_port=free_port(home, 9200),
                      subnet=model.free_subnet(one.subnet for one in home.agents()))
    agent.platforms = [one for one in PLATFORMS if one in {*agent.platforms, *platforms}]
    agent.wanted = "up"
    agent.save()
    before = agent.step
    build(agent, release, called)
    try_the_others(agent)
    agent.reached("up")
    by_hand = neighbours.tell_all(home, release.image)
    print(f"{agent.name} runs." + (f" Lead {agent.address} to http://127.0.0.1:{agent.port} on "
                                   "this machine." if agent.secure else ""), flush=True)
    for left in by_hand:
        print(f"Restart {left} yourself, so that it tells of {agent.name}.")
    if files.toml(agent.folder / "config.toml")["judge"]["model"] == files.JUDGE:
        print(f"What {agent.name} learns is checked by a second model, and its settings name "
              f"{files.JUDGE}, which only your own provider may have. Until [judge] model in "
              f"{agent.folder / 'config.toml'} is one that answers, {agent.name} learns nothing "
              f"that has to be checked. `nora instance up {agent.name}` takes the change up.",
              flush=True)
    if before == "up":
        print(f"`nora --instance {agent.name} setup` prints its set-up link while nobody looks "
              "after it.")
        return 0
    print("Whoever opens this link first looks after the new agent:", flush=True)
    return run_inside(home, agent.name, ["setup"])


def build(agent: Agent, release: Release, called: str) -> None:
    """Everything that is this agent's alone. Each step makes only what is not there."""
    print("Making its files and secrets", flush=True)
    kept = files.make_secrets(agent, release.image)
    files.make_folders(agent, release.image)
    files.write_settings(agent, files.make_master_key(agent, release.image), called)
    print("Making its databases, its part of the queue and its bucket", flush=True)
    postgres = Postgres(agent.home)
    postgres.make(agent, files.login_passwords(kept, agent))
    Objects(agent.home).make_for(agent, kept["NORA_FILES_PASSWORD"])
    model.make_networks(agent)
    if agent.step == "begun":
        agent.reached("its parts of the servers")
    print("Migrating its database and starting it", flush=True)
    # Their rights are on tables, so after a migration; and again where a lost server is made anew.
    main = share.login_of(kept.get("NORA_MAIN_DATABASE_URL", ""))[0]
    if not main or not postgres.lets_in(main, agent.database):
        network = model.network(agent, "db")
        migrate(release.image, kept["NORA_OWNER_DATABASE_URL"], network=network,
                config=agent.folder / "config.toml", log=agent.home.control / "failed")
        postgres.will_make_logins(agent)
        logins = share.process_logins(
            agent.home, release.image, postgres.address(agent.database), network=network,
            config=agent.folder / "config.toml")
        postgres.mark_logins(agent)
        files.keep_secrets(agent, **logins)
    bring_up(agent, release)


def try_the_others(agent: Agent) -> None:
    """Ask PostgreSQL of every login and every database, in both directions, and knock at every
    other agent's part with this one's own logins. One that opens stops the command before
    anybody gets a link."""
    home, kept = agent.home, files.secrets_of(agent)
    postgres, objects, queue = Postgres(home), Objects(home), Queue(home)
    postgres.refuse_guests()
    others = [one for one in home.agents() if one.name != agent.name]
    databases = {"nora", "postgres", *(one.database for one in others)}
    logins = dict(share.login_of(address) for name, address in kept.items()
                  if name.endswith(("_DATABASE_URL", "_DSN")))
    opened = [f"{login} opens the database {database}" for login, password in logins.items()
              for database in sorted(databases) if postgres.opens(login, password, database)]
    first = files.toml(home.root / "config.toml").get("media", {}).get("rustfs", {})
    for bucket in [first.get("bucket", "nora-media"), *(one.bucket for one in others)]:
        if objects.there(bucket) and objects.opens(
                kept["NORA_FILES_USER"], kept["NORA_FILES_PASSWORD"], bucket):
            opened.append(f"its user opens the bucket {bucket}")
    for prefix in ["nq", *(one.queue for one in others)]:
        for role in ("consumer", "producer", "inspector"):
            if queue.opens(f"{agent.queue}-{role}", kept[f"NORA_REDIS_{role.upper()}_PASSWORD"],
                           f"{prefix}:probe"):
                opened.append(f"its {role} opens {prefix}: in the queue")
    if opened:
        raise StepError(f"{agent.name} is not closed off, so nobody gets a link: "
                        f"{'; '.join(opened)}")


def check_address(home: Installation, name: str, address: str) -> str:
    """An address of its own on a host name of its own: a browser gives a cookie to every port of
    one host."""
    parsed = urlsplit(address.rstrip("/"))
    here = parsed.scheme == "http" and parsed.hostname == "localhost"
    if (not (parsed.scheme == "https" or here) or not parsed.hostname or parsed.path
            or parsed.query or parsed.fragment or parsed.username or address != address.strip()):
        raise RefusedError("the address is https://<a host name>, and nothing after it")
    taken = {one.name: one.address for one in home.agents() if one.name != name}
    public = files.toml(home.root / "config.toml").get("api", {}).get("public", {})
    taken |= {"the first agent": public.get("portal_origin", "")}
    for other, theirs in taken.items():
        if theirs and urlsplit(theirs).hostname == parsed.hostname and (
                not here or urlsplit(theirs).port == parsed.port):
            raise RefusedError(f"{parsed.hostname} is the host name of {other}: each agent needs "
                               "one of its own")
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def check_free(home: Installation, name: str) -> None:
    """Refuse a name that anything on this host already has, whosoever it is."""
    whole = f"{home.project}-{name}"
    met = [f"{kind} {one}" for kind in ("container", "network", "volume")
           for one in named(kind) if one == whole or one.startswith((f"{whole}-", f"{whole}_"))]
    met += [f"a container of the Compose project {whole}" for _ in named(
        "container", f"label=com.docker.compose.project={whole}")][:1]
    if home.folder(name).exists():
        met.append(f"the folder {home.folder(name)}")
    if met:
        raise RefusedError(f"the name {name} meets what is here already: {', '.join(met[:5])}")


def check_room(home: Installation, platforms: list[str], *, anyway: bool) -> None:
    """The memory and the disk that are left, as the machine itself says."""
    database = Postgres(home).container
    said = docker("exec", database, "sh", "-c",
                  "grep MemAvailable /proc/meminfo; df -Pk /var/lib/postgresql | tail -1",
                  step="read the memory and the disk").splitlines()
    memory, disk = int(said[0].split()[1]) // 1024, int(said[1].split()[3]) // 1024
    needed = _AGENT_MB + _BRIDGE_MB * len(platforms)
    if memory < needed or disk < _DISK_MB:
        words = (f"{memory} MB of memory and {disk} MB of disk are free; one more agent takes "
                 f"about {needed} and {_DISK_MB}")
        if not anyway:
            raise RefusedError(f"{words}. --anyway goes on")
        print(f"{words}; going on as asked", flush=True)


def free_port(home: Installation, begin: int) -> int:
    taken = {port for one in home.agents() for port in (one.port, one.metrics_port)}
    for port in range(begin, begin + 200):
        with socket.socket() as tried:
            if port not in taken and tried.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RefusedError(f"no port from {begin} on is free")


def agree(question: str, *, given: bool) -> None:
    if given:
        return
    if not sys.stdin.isatty():
        raise RefusedError("nobody is here to say yes; --yes says it")
    if input(f"{question}? [yes/no] ").strip().lower() != "yes":
        raise RefusedError("nothing was changed")


def show(home: Installation, _args: argparse.Namespace) -> int:
    """Each agent by what runs."""
    first = files.toml(home.root / "config.toml").get("api", {}).get("public", {})
    main = server(home.project, "nora")
    rows = [("nora (the first)", first.get("portal_origin", "no web app"),
             "runs" if main else "NOT RUNNING", "")]
    rows += [(agent.name, agent.address, state(agent), runs(agent)) for agent in home.agents()]
    known = {agent.project for agent in home.agents()}
    strays = {one for one in docker(
        "ps", "-a", "--filter", f"label={LABEL}", "--format", f'{{{{.Label "{LABEL}"}}}}',
        step="list the agents' containers").split()
        if one.startswith(f"{home.project}-") and one not in known}
    rows += [(name.removeprefix(f"{home.project}-"), "?", "RUNS WITHOUT A RECORD here", "")
             for name in sorted(strays)]
    for row in rows:
        print("  ".join(word.ljust(width) for word, width in zip(row, (18, 34, 24, 0),
                                                                 strict=True)).rstrip())
    return 0


def up(home: Installation, args: argparse.Namespace) -> int:
    """One agent, or every one: the first, then each that is wanted. One that fails holds up no
    other."""
    release = Release(home)
    if args.name:
        agent = home.agent(args.name)
        if agent.step != "up":
            raise RefusedError(f"{agent.name} is not finished: `nora instance add {agent.name} "
                               f"--address {agent.address}` goes on")
        agent.wanted = "up"
        agent.save()
        share.keep_open(home, release)
        bring_up(agent, release)
        neighbours.tell_all(home, release.image)
        print(f"{agent.name} is well")
        return 0
    if home.manifest:
        raise RefusedError("on this host the release wrapper brings every agent up; name one")
    failed = []
    try:
        first_up(home, release)
        share.well(home)
        print("nora is well", flush=True)
    except (StepError, RefusedError, RuntimeError) as exc:
        failed.append(f"nora: {exc}")
    failed += bring_all(home, release, again=True)
    return tell_failed(failed)


def bring_all(home: Installation, release: Release, *, again: bool = False) -> list[str]:
    """Bring every wanted agent to the release, one after the other, and answer who failed. Without
    `again` one that this release already failed on is told and not tried."""
    failed = []
    for agent in home.agents():
        if agent.wanted != "up" or agent.step != "up":
            continue
        if not again and failed_before(agent, release):
            failed.append(f"{agent.name}: this release failed before; `nora instance up "
                          f"{agent.name}` tries it again")
            continue
        try:
            share.keep_open(home, release)
            bring_up(agent, release)
            print(f"{agent.name} is well", flush=True)
        except Exception as exc:  # noqa: BLE001 -- one agent's fault is told and holds up no other
            told = str(exc) if isinstance(exc, (StepError, RefusedError)) else type(exc).__name__
            failed.append(f"{agent.name}: {told}")
    return failed


def tell_failed(failed: list[str]) -> int:
    for one in failed:
        print(f"FAILED: {one}", file=sys.stderr)
    return 1 if failed else 0


def halt(home: Installation, args: argparse.Namespace) -> int:
    agent = home.agent(args.name)
    agent.wanted = "stopped"
    agent.save()
    stop(agent)
    neighbours.tell_all(home, Release(home).image)
    print(f"{agent.name} is stopped and keeps all it holds. `nora instance up {agent.name}` starts "
          f"it, `nora instance delete {agent.name}` deletes what it holds.")
    return 0


def delete(home: Installation, args: argparse.Namespace) -> int:
    """Delete everything a stopped agent holds, by its record alone."""
    agent = home.agent(args.name)
    if agent.step == "up" and state(agent) != "stopped":
        raise RefusedError(f"{agent.name} runs: `nora instance stop {agent.name}` first")
    postgres, objects, queue = Postgres(home), Objects(home), Queue(home)
    print(f"This deletes all that {agent.name} holds, for good. Nothing of it is backed up here:")
    for name, size in postgres.sizes(agent).items():
        print(f"  database {name}, {size}")
    if f"bucket {agent.bucket}" in agent.made:
        print(f"  bucket {agent.bucket} with {objects.count(agent.bucket)} files")
    if f"queue {agent.queue}" in agent.made:
        print(f"  {queue.count(agent)} keys in Redis")
    print(f"  the folder {agent.folder} with its settings, its sessions at chat platforms and its "
          "master key")
    if args.confirm != agent.name:
        if not sys.stdin.isatty():
            raise RefusedError(f"--confirm {agent.name} says yes")
        if input("Type its name to delete it: ").strip() != agent.name:
            raise RefusedError("nothing was deleted")
    stop(agent)
    postgres.drop(agent)
    queue.forget(agent)
    objects.forget(agent)
    for name in named("volume", f"label={LABEL}={agent.project}"):
        docker("volume", "rm", name, step="delete a volume")
    image = Release(home).image
    remove_folder(agent, image)
    neighbours.tell_all(home, image)
    left = "" if home.agents() else " No added agent is left; `nora instance alone` puts the " \
        "first one back as it was."
    print(f"{agent.name} is deleted.{left}")
    return 0


def remove_folder(agent: Agent, image: str) -> None:
    """Most of it belongs to the user Nora's containers run as."""
    docker("run", "--rm", "--network", "none", "--user", "0:0", "-v", f"{agent.folder}:/agent",
           "--entrypoint", "rm", image, "-rf", "/agent/data", "/agent/state",
           step="delete the folder")
    shutil.rmtree(agent.folder)


def alone(home: Installation, args: argparse.Namespace) -> int:
    """Put the first agent back as it was before another was added."""
    if home.agents():
        raise RefusedError("an added agent is still here: delete it first")
    print("PostgreSQL, Redis and every process of the first agent start anew: nobody is answered "
          "for about two minutes.", flush=True)
    agree("Go on", given=args.yes)
    release = Release(home)
    share.undo(home, first_restart(home, release))
    print("The first agent is as it was.")
    return 0


def run_inside(home: Installation, name: str | None, words: list[str]) -> int:
    """Run one of Nora's own commands where the agent runs, with this terminal."""
    project = home.agent(name).project if name else home.project
    container = server(project, "nora")
    if container is None:
        raise RefusedError(f"{name or 'the first agent'} does not run")
    screen = ("-it",) if sys.stdin.isatty() and sys.stdout.isatty() else ("-i",)
    return subprocess.run(["docker", "exec", *screen, container, _NORA, *words],  # noqa: S603,S607
                          check=False).returncode


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog="nora", description=__doc__,
        epilog="Every other command, such as `nora setup`, runs in the agent's container.")
    made.add_argument("--instance", help="the agent meant; without it the first one")
    made.add_argument("--root", type=Path, help="the installation's folder, where it is not here")
    made.add_argument("--project", help="the first agent's Compose project; nora")
    made.add_argument("--compose", type=Path, help="its Compose file; docker-compose.yml")
    acts = made.add_subparsers(dest="group").add_parser(
        "instance", help="the agents of this host").add_subparsers(dest="act", required=True)
    new = acts.add_parser("add", help="add an agent, or go on where adding it stopped")
    new.add_argument("name")
    new.add_argument("--address", required=True, help="where people will open it: https://…")
    new.add_argument("--called", help="what people call it; its name by default")
    new.add_argument("--with", dest="with_", metavar="PLATFORMS",
                     help="bridges it gets, such as discord,signal; also later")
    new.add_argument("--yes", action="store_true", help="agree to what interrupts the first agent")
    new.add_argument("--anyway", action="store_true", help="with less memory or disk than advised")
    new.set_defaults(act=add)
    acts.add_parser("list", help="every agent, by what runs").set_defaults(act=show)
    one = acts.add_parser("up", help="bring an agent, or without a name every one, to the release")
    one.add_argument("name", nargs="?")
    one.set_defaults(act=up)
    down = acts.add_parser("stop", help="stop an agent; it keeps what it holds")
    down.add_argument("name")
    down.set_defaults(act=halt)
    gone = acts.add_parser("delete", help="delete all that a stopped agent holds")
    gone.add_argument("name")
    gone.add_argument("--confirm", metavar="NAME", help="its name again, instead of typing it")
    gone.set_defaults(act=delete)
    back = acts.add_parser("alone", help="put the first agent back as it was before any other")
    back.add_argument("--yes", action="store_true")
    back.set_defaults(act=alone)
    return made


def main(words: list[str] | None = None) -> int:
    given = list(sys.argv[1:] if words is None else words)
    known, rest = parser().parse_known_args(given) if "instance" in given else (
        _global_words(given))
    try:
        home = installation(known.root, known.project, known.compose)
        if not hasattr(known, "act"):
            return run_inside(home, known.instance, rest)
        if rest:
            raise RefusedError(f"unknown: {' '.join(rest)}")
        if known.act is show:
            return int(show(home, known))
        with held(home):
            return int(known.act(home, known))
    except (RefusedError, StepError, ValueError) as exc:
        print(f"nora: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nnora: stopped; the same command goes on where this one was", file=sys.stderr)
        return 130


def _global_words(given: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """The options that stand before one of Nora's own commands, and that command as it is."""
    helps = not given or given[0] in ("-h", "--help")
    before = argparse.ArgumentParser(prog="nora", add_help=helps, description=__doc__)
    for name, kind in (("--instance", str), ("--root", Path), ("--project", str),
                       ("--compose", Path)):
        before.add_argument(name, type=kind)
    before.add_argument("command", nargs=argparse.REMAINDER)
    found = before.parse_args(given)
    if not found.command:
        parser().print_help()
        raise SystemExit(2)
    return found, found.command
